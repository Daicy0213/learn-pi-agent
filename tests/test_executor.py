"""验证 S07 的批次调度、策略拒绝和取消。用事件控制先后，避免依赖计时。"""

import argparse
import asyncio
import threading
from pathlib import Path

import pytest

from mini_pi.ai import Text, ToolCall, ToolResult
from mini_pi.core.agent import Agent
from mini_pi.core.events import ignore
from mini_pi.core.executor import ToolExecutor
from mini_pi.core.replay import Scripted
from mini_pi.tools import Tool, build_tools
from s07_tool_execution.code import setup


def test_ordered_preflight_completion_and_commit() -> None:
    """强制 b 先完成。所有调用先预检，事件按完成顺序通知，下一轮按请求顺序读结果。"""
    actions = []
    ready = asyncio.Event()

    async def stream(key):
        actions.append("start " + key)
        if key == "a":
            await ready.wait()
        yield key
        yield "!"

    def before(call):
        actions.append("check " + call.id)

    def observe(event):
        if event.type == "tool_execution_end":
            actions.append("finish " + event.call.id)
            if event.call.id == "b":
                ready.set()

    tool = Tool("", {"key": ""}, str, parallel_safe=True, stream=stream)
    provider = Scripted([ToolCall(i, "get", {"key": i}) for i in "ab"], [Text("完成")])
    agent = Agent(provider, {"get": tool}, executor=ToolExecutor(parallel=True, before=before))
    agent.subscribe(observe)
    asyncio.run(asyncio.wait_for(agent.prompt("读"), 5))
    assert actions[:2] == ["check a", "check b"]
    assert actions[-2:] == ["finish b", "finish a"]
    assert provider.requests[1][-2:] == [ToolResult("a", "a!"), ToolResult("b", "b!")]


@pytest.mark.parametrize("serial", [True, False])
def test_mixed_batch_is_always_serial(tmp_path: Path, serial: bool) -> None:
    """混合批次不受 serial 设置影响。在 tmp_path 先写后读才能观察到新文件。"""
    tools = build_tools(tmp_path)
    executor = setup(tools, argparse.Namespace(read_only=False, serial=serial))
    calls = [
        ToolCall("w", "write", {"path": "new.txt", "content": "abc"}),
        ToolCall("r", "read", {"path": "new.txt"}),
    ]
    events = []

    async def emit(event):
        events.append((event.type, event.call.id, event.status))

    results = asyncio.run(executor.execute(calls, tools, 1, emit))
    assert results[1] == ToolResult("r", "abc")
    assert events == [
        (f"tool_execution_{stage}", key, "sequential")
        for key in "wr"
        for stage in ("start", "end")
    ]


def test_search_progress_and_policy(tmp_path: Path) -> None:
    """只读模式拒绝写入，仍可在 tmp_path 流式搜索并对最终结果做后处理。"""
    tools = build_tools(tmp_path)
    (tmp_path / "a.txt").write_text("ab\nb\nabc\n", encoding="utf-8")
    executor = setup(tools, argparse.Namespace(read_only=True, serial=False))
    events = []

    async def emit(event):
        events.append(event)

    calls = [
        ToolCall("s", "search", {"path": "a.txt", "query": "a"}),
        ToolCall("w", "write", {"path": "new.txt", "content": "abc"}),
        ToolCall("e", "edit", {"path": "a.txt", "old": "b", "new": "c"}),
    ]
    search, write, edit = asyncio.run(executor.execute(calls, tools, 1, emit))
    assert search == ToolResult("s", "1  ab\n3  abc")
    assert [e.delta for e in events if e.type == "tool_execution_update"] == [
        "1  ab\n",
        "3  abc\n",
    ]
    assert write.is_error and edit.is_error and "只读" in edit.text
    assert not (tmp_path / "new.txt").exists()


def test_hook_failures_are_local() -> None:
    """预检拒绝、参数错误、钩子异常或错误 ID 只影响对应的调用。"""
    ran = []

    def execute(key):
        ran.append(key)
        return key

    def before(call):
        if call.id == "1":
            raise LookupError("private")
        if call.id == "2":
            return "禁止"

    def after(call, result):
        if call.id == "3":
            return ToolResult("wrong", "")
        return result

    executor = ToolExecutor(parallel=True, before=before, after=after)
    tools = {"test": Tool("", {"key": ""}, execute, parallel_safe=True)}
    calls = [ToolCall("0", "test", {}), *[ToolCall(i, "test", {"key": i}) for i in "1234"]]
    results = asyncio.run(executor.execute(calls, tools, 1, ignore))
    assert sorted(ran) == ["3", "4"]
    assert all(r.is_error and "private" not in r.text for r in results[:-1])
    assert [r.call_id for r in results] == list("01234")
    assert results[-1] == ToolResult("4", "4")


@pytest.mark.parametrize("in_flight", [True, False])
def test_abort_resolves_every_call(in_flight: bool) -> None:
    """取消前尚未启动的写入不会执行。in_flight 为真时等待实际结果，再继续且不重放。"""
    attempts = []
    release = threading.Event()
    calls = [ToolCall(key, "save", {"key": key}) for key in "ab"]
    provider = Scripted(calls, [Text("检查完毕")])

    async def scenario():
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def save(key):
            attempts.append(key)
            loop.call_soon_threadsafe(started.set)
            if not release.wait(5):
                raise RuntimeError("等待释放超时")
            return "已写入"

        agent = Agent(provider, {"save": Tool("", {"key": ""}, save)})
        if not in_flight:
            agent.subscribe(
                lambda e: agent.abort() if e.type == "tool_execution_start" else None
            )
        task = asyncio.create_task(agent.prompt("保存"))
        if in_flight:
            await started.wait()
            assert agent.abort() and not agent.abort()
            await asyncio.sleep(0)
            assert agent.state.running
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not agent.state.pending
        a, b = agent.state.messages[-2:]
        assert a.call_id == "a" and b.call_id == "b" and b.is_error
        if in_flight:
            assert a == ToolResult("a", "已写入")
        else:
            assert a.is_error
        assert await agent.continue_() == "检查完毕"
        assert provider.requests[1][-2:] == [a, b]

    asyncio.run(asyncio.wait_for(scenario(), 8))
    assert attempts == (["a"] if in_flight else [])


@pytest.mark.parametrize("parallel", [True, False])
def test_tool_messages_follow_execution_policy(parallel: bool) -> None:
    """串行逐项交付，允许并发时等待整批。两种情况下都只提交一次且结果按调用顺序排列。"""
    calls = [ToolCall(key, "read", {}) for key in "ab"]
    agent = Agent(
        Scripted(calls, [Text("完成")]),
        {"read": Tool("", {}, lambda: "ok", parallel_safe=True)},
        executor=ToolExecutor(parallel=parallel),
    )
    events = []
    agent.subscribe(events.append)
    asyncio.run(agent.prompt("读取"))
    timeline = [
        (event.type, event.message.call_id)
        for event in events
        if isinstance(event.message, ToolResult)
    ]
    assert [(t, k) for t, k in timeline if t.startswith("message_")] == [
        (phase, key) for key in "ab" for phase in ("message_start", "message_end")
    ]
    if parallel:
        assert all(t == "tool_execution_end" for t, _ in timeline[:2])
    else:
        assert timeline[2] == ("message_end", "a") and timeline[3] == (
            "tool_execution_end",
            "b",
        )
    assert [m.call_id for m in agent.state.messages if isinstance(m, ToolResult)] == ["a", "b"]
