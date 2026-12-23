"""检查每个章节的实际运行路径、事件边界与队列调度，无需模型凭据。"""

import asyncio
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace as Obj

import pytest

from mini_pi.ai import AssistantMessage, Text, ToolCall, ToolResult, UserMessage
from mini_pi.tools import Tool
from s04_streaming_events import code as s04
from s04_streaming_events.replay import Scripted
from s04_streaming_events.streaming import MessagesStream, ToolDelta, chat_chunks
from s05_stateful_agent import code as s05
from s06_steering_followup import code as s06
from s07_tool_execution import code as s07
from s07_tool_execution.executor import Block, Outcome, ToolExecutor
from s08_context_engineering import code as s08
from s09_session_persistence import code as s09
from s10_session_tree import code as s10
from s11_context_compaction import code as s11
from s12_skills import code as s12
from s13_extension_system import code as s13
from s14_building_extensions import code as s14
from s15_mini_pi import code as s15
from s16_architecture import code as s16


@pytest.mark.parametrize(
    "lesson", [s04, s05, s06, s07, s08, s09, s10, s11, s12, s13, s14, s15, s16]
)
def test_demo_only_imports_current_and_earlier_lessons(lesson, tmp_path: Path) -> None:
    """在新解释器从临时目录运行章节，检测共享模块是否暗中加载后续实现。"""
    script = """
import sys
from mini_pi import workspace
from pathlib import Path
from importlib import import_module
workspace.ROOT = Path.cwd()
module = import_module(sys.argv[1])
sys.argv = ["code.py", "--demo", "--events"]
module.main()
stage = int(module.__name__[1:3])
later = [name for name in sys.modules if name.startswith("s") and name[1:3].isdigit()
         and name[3:4] == "_" and int(name[1:3]) > stage]
assert not later, later
"""
    result = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", script, lesson.__name__],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf8",
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "agent_end" in result.stdout


async def _items(*items):
    for item in items:
        yield item


def _part(index, name, raw):
    return Obj(
        index=index, id=str(index), type="function", function=Obj(name=name, arguments=raw)
    )


@pytest.mark.parametrize("protocol", ["chat", "messages"])
def test_truncation_fails_entire_batch_without_execution(protocol: str) -> None:
    """两种协议都不得执行截断批次中的完整调用。模型必须收到成对的失败结果。"""
    writes = []
    snapshots = []
    events = []

    @asynccontextmanager
    async def response(**kwargs):
        delta = Obj(type="input_json_delta", partial_json='{"x":')
        blocks = [Obj(type="tool_use", id=str(i), name="write", input={}) for i in range(2)]
        stop = Obj(type="message_stop", message=Obj(content=blocks, stop_reason="max_tokens"))
        yield _items(Obj(type="content_block_delta", index=1, delta=delta), stop)

    class Model:
        """首轮截断，下一轮用完整文本结束。"""

        async def stream(self, messages, tools):
            """记录模型输入，模拟两个 SDK 的超限事件并交给真实适配器。"""
            snapshots.append(list(messages))
            if len(snapshots) == 2:
                yield AssistantMessage((Text("重试"),))
                return
            if protocol == "chat":
                calls = [_part(0, "write", "{}"), _part(1, "write", '{"x":')]
                delta = Obj(content=None, tool_calls=calls)
                fragment = Obj(choices=[Obj(delta=delta, finish_reason="length")])
                stream = chat_chunks(_items(fragment), report_calls=True)
            else:
                client = Obj(messages=Obj(stream=response))
                stream = MessagesStream(client, "test", report_calls=True).stream(
                    messages, tools
                )
            async for item in stream:
                yield item

    agent = s05.Agent(Model(), {"write": Tool("", {}, lambda: writes.append(1))})
    agent.subscribe(events.append)
    assert asyncio.run(agent.prompt("写入")) == "重试"
    assert not writes
    assert [e.tool_delta for e in events if e.tool_delta][-1] == ToolDelta(1, '{"x":')
    first = next(e for e in events if e.type == "turn_end")
    assert [r.call_id for r in first.tool_results] == ["0", "1"]
    assert all(r.is_error for r in first.tool_results)
    assert tuple(snapshots[1][-2:]) == first.tool_results
    assert events[-1].messages == tuple(agent.state.messages)


def test_s05_draft_and_run_scoped_events() -> None:
    """已订阅的观察者能看到草稿，下一次运行的结束事件只含本次新增消息。"""
    agent = s05.Agent(Scripted([Text("一"), Text("二")], [Text("三")]), {})
    assert not hasattr(agent, "inbox")
    drafts, runs = [], []

    def observe(event):
        if event.type == "message_update":
            drafts.append((agent.state.streaming_message.text, len(agent.state.messages)))
        elif event.type == "agent_end":
            runs.append(event.messages)

    async def scenario():
        agent.subscribe(observe)
        await agent.prompt("甲")
        await agent.prompt("乙")

    asyncio.run(scenario())
    assert drafts == [("一", 1), ("一二", 1), ("三", 3)]
    assert agent.state.streaming_message is None
    assert [len(run) for run in runs] == [2, 2]
    assert runs[1][0] == UserMessage("乙")


@pytest.mark.parametrize(
    "steering,follow", [("all", "one-at-a-time"), ("one-at-a-time", "all")]
)
def test_independent_delivery_modes(steering: str, follow: str) -> None:
    """分别合并两个队列中的一个，确保优先级、每轮事件和 FIFO 都不变。"""
    provider = Scripted(*[[Text("收到")]] * 4)
    agent = s06.Agent(provider, {}, steering_mode=steering, follow_up_mode=follow)
    delivered = []

    def on_event(event):
        if event.type == "turn_end" and event.turn == 1:
            agent.follow_up("追1")
            agent.steer("插1")
            agent.follow_up("追2")
            agent.steer("插2")
        if event.type == "message_end" and isinstance(event.message, UserMessage):
            delivered.append((event.turn, event.message.text))

    agent.subscribe(on_event)
    asyncio.run(agent.prompt("原"))
    assert delivered == [
        (1, "原"),
        (2, "插1"),
        (2 if steering == "all" else 3, "插2"),
        (4 if follow == "all" else 3, "追1"),
        (4, "追2"),
    ]


@pytest.mark.parametrize("kind", ["steer", "follow_up", "context", "end"])
def test_finish_turn_precedes_queue_poll(kind: str) -> None:
    """结束决策保留待办，继续决策与自然请求合并，且发生在 turn_end 通知前。"""
    provider = Scripted([Text("一")], [Text("二")])
    agent = s06.Agent(provider, {})
    order = []

    async def finish(event):
        order.append(("finish", event.turn))
        if event.turn == 1:
            if kind == "end":
                agent.steer("下次")
                return "end"
            if kind != "context":
                getattr(agent, kind)("新输入")
            return "continue"

    agent.finish_turn = finish
    agent.subscribe(lambda e: order.append(("event", e.turn)) if e.type == "turn_end" else None)
    asyncio.run(agent.prompt("问题"))
    assert order[:2] == [("finish", 1), ("event", 1)]
    if kind == "end":
        assert len(provider.requests) == 1 and len(agent.inbox.steering) == 1
    else:
        assert len(provider.requests) == 2
        assert isinstance(
            provider.requests[1][-1], AssistantMessage if kind == "context" else UserMessage
        )


@pytest.mark.parametrize("mixed", [True, False])
def test_termination_requires_every_outcome(mixed: bool) -> None:
    """拒绝和成功的停止建议都参与整批判断。建议不写入模型历史。"""
    calls = [ToolCall(key, "run", {}) for key in "ab"]
    provider = Scripted(calls, [Text("继续")])
    ran = []

    def before(call):
        if call.id == "a":
            return Block("拒绝", terminate=True)

    def after(call, result):
        ran.append(call.id)
        return Outcome(result, terminate=not mixed)

    executor = ToolExecutor(True, before, after)
    agent = s07.Agent(
        provider, {"run": Tool("", {}, lambda: "ok", parallel_safe=True)}, executor=executor
    )
    asyncio.run(agent.prompt("开始"))
    assert ran == ["b"] and len(provider.requests) == 1 + mixed
    assert agent.state.messages[2:4] == [ToolResult("a", "拒绝", True), ToolResult("b", "ok")]


@pytest.mark.parametrize("parallel", [True, False])
def test_cancel_during_commit_does_not_duplicate_receipt(parallel: bool) -> None:
    """取消恰好落在首条回执的监听器里时，按序保留所有已完成的调用且不重复。"""
    ran = []
    provider = Scripted([ToolCall(key, "save", {}) for key in "ab"])
    tool = Tool("", {}, lambda: ran.append(True) or "ok", parallel_safe=parallel)
    agent = s07.Agent(provider, {"save": tool}, executor=ToolExecutor(parallel=parallel))

    async def cancel(event):
        if event.type == "message_end" and isinstance(event.message, ToolResult):
            agent.abort()
            await asyncio.sleep(0)

    agent.subscribe(cancel)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(agent.prompt("写入"))
    assert ran == [True] * (2 if parallel else 1)
    assert agent.state.messages[-1].is_error != parallel
    assert [m.call_id for m in agent.state.messages if isinstance(m, ToolResult)] == ["a", "b"]


def test_prepare_arguments_before_policy_and_preserve_history() -> None:
    """规范化先于检查，检查拿到副本，原始助手调用保持不变。"""
    seen = []

    class LegacyRead(Tool):
        """用旧版文件名参数演示工具自己的参数迁移。"""

        def prepare_arguments(self, arguments):
            """把旧字段 file 映射到 path，返回同一份本地参数副本。"""
            arguments["path"] = arguments.pop("file")
            return arguments

    def check(call):
        seen.append(call.arguments["path"])
        call.arguments["path"] = "other"

    call = ToolCall("read-1", "read", {"file": "a.txt"})
    tool = LegacyRead("", {"path": ""}, lambda path: path)
    agent = s07.Agent(
        Scripted([call], [Text("ok")]), {"read": tool}, executor=ToolExecutor(before=check)
    )
    asyncio.run(agent.prompt("读取"))
    assert seen == ["a.txt"] and call.arguments == {"file": "a.txt"}
    assert agent.state.messages[2] == ToolResult("read-1", "a.txt")
