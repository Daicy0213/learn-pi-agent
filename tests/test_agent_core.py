"""检查 S05–S06 的运行互斥、取消与恢复、状态通知和两种排队时机。"""

import asyncio

import pytest

from mini_pi.ai import Text, ToolCall, ToolResult, UserMessage
from mini_pi.core.agent import Agent
from mini_pi.core.console import interactive
from mini_pi.core.events import Event
from mini_pi.core.replay import Scripted
from mini_pi.tools import Tool


def test_state_and_subscription_lifetime() -> None:
    """监听器看见更新后的状态。异步收尾完成前不可重入，退订和重置相互独立。"""

    async def scenario():
        observed = []
        agent = Agent(Scripted([Text("A"), Text("B")], [Text("C")]), {})
        ending, release = asyncio.Event(), asyncio.Event()

        async def listener(event):
            if event.type == "message_update":
                observed.append((agent.state.partial, len(agent.state.messages)))
            if event.type == "agent_end":
                ending.set()
                await release.wait()

        remove = agent.subscribe(listener)
        task = asyncio.create_task(agent.prompt("问题"))
        await ending.wait()
        idle = asyncio.create_task(agent.wait_for_idle())
        await asyncio.sleep(0)
        assert not idle.done() and agent.state.running
        with pytest.raises(RuntimeError):
            await agent.prompt("冲突")
        with pytest.raises(RuntimeError):
            agent.reset()
        assert not agent.abort()
        release.set()
        assert await task == "AB"
        await idle
        assert not agent.state.running and agent.state.status == "ok"
        remove()
        remove()
        assert await agent.prompt("追问") == "C"
        assert observed == [("A", 1), ("AB", 1)] and len(agent.state.messages) == 4
        agent.reset()
        assert not agent.state.messages and agent.state.status == "idle"

    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_cancel_draft_then_continue() -> None:
    """断在第二轮回复途中，应保留第一轮的工具证据并清除草稿。"""
    provider = Scripted([ToolCall("id", "read", {})], [Text("草稿")], [Text("回答")])
    agent = Agent(provider, {"read": Tool("", {}, lambda: "资料")})
    events = []

    def listener(event: Event):
        events.append(event)
        if event.type == "message_update":
            agent.abort()

    async def scenario():
        remove = agent.subscribe(listener)
        with pytest.raises(asyncio.CancelledError):
            await agent.prompt("读取")
        assert events[-1].status == agent.state.status == "aborted"
        assert not agent.state.partial and not agent.state.pending and not agent.state.running
        assert agent.state.messages[-1] == ToolResult("id", "资料")
        assert not agent.abort()
        remove()
        assert await agent.continue_() == "回答"
        assert provider.requests[1] == provider.requests[2]
        with pytest.raises(RuntimeError):
            await agent.continue_()

    asyncio.run(scenario())


def test_input_validation() -> None:
    """空历史不能继续，空输入、空闲插话及非法轮次预算不能进入运行。"""
    with pytest.raises(ValueError):
        Agent(Scripted(), {}, max_turns=0)
    agent = Agent(Scripted(), {})
    with pytest.raises(RuntimeError):
        asyncio.run(agent.continue_())
    with pytest.raises(ValueError):
        asyncio.run(agent.prompt(" "))
    for send in (agent.steer, agent.follow_up):
        with pytest.raises(RuntimeError):
            send("消息")
    assert not agent.state.messages


def test_queue_priority_across_tool_turns() -> None:
    """优先插话。每次只取一条，同类保持 FIFO，最后一个工具完成后还要请求回答。"""
    call = ToolCall("x", "read", {})
    provider = Scripted(
        [call], [Text("分析")], [call], [Text("回答")], [Text("补充")], [Text("结束")]
    )
    agent = Agent(provider, {"read": Tool("", {}, lambda: "a")})
    pending = []

    def inject(event: Event):
        if event.type == "tool_execution_start" and event.turn == 1:
            pending.append(agent.state.pending.copy())
            agent.follow_up("追问 1")
            agent.steer("插话 1")
            agent.follow_up("追问 2")
            agent.steer("插话 2")

    agent.subscribe(inject)
    assert asyncio.run(agent.prompt("任务")) == "结束"
    assert pending == [{"x"}]
    assert [req[-1] for req in provider.requests] == [
        UserMessage("任务"),
        UserMessage("插话 1"),
        UserMessage("插话 2"),
        ToolResult("x", "a"),
        UserMessage("追问 1"),
        UserMessage("追问 2"),
    ]
    assert provider.requests[1][-2] == ToolResult("x", "a")
    assert not agent.inbox.steering and not agent.inbox.follow_ups


@pytest.mark.parametrize("steering", [True, False])
def test_budget_does_not_consume_messages(steering: bool) -> None:
    """达到上限后 steering 或追问必须保留，显式继续时只消费一次。"""
    provider = Scripted([Text("初答")], [Text("补答")])
    agent = Agent(provider, {}, max_turns=1)

    def inject(event: Event):
        if event.type == "turn_end":
            send = agent.steer if steering else agent.follow_up
            send("代办")

    async def scenario():
        remove = agent.subscribe(inject)
        with pytest.raises(RuntimeError, match="上限"):
            await agent.prompt("任务")
        remove()
        assert agent.state.status == "error"
        assert len(agent.state.messages) == 2
        assert await agent.continue_() == "补答"
        assert provider.requests[1][-1] == UserMessage("代办")
        assert agent.state.turn == 1

    asyncio.run(scenario())


def test_steering_during_abort_kept_on_resume() -> None:
    """取消前收到的插话与追问在继续时仍有效。"""
    provider = Scripted([Text("未完成")], [Text("完成")], [Text("再回答")])
    agent = Agent(provider, {})

    def stop(event):
        if event.type == "message_update":
            agent.steer("缩短")
            agent.follow_up("再补充")
            agent.abort()

    async def scenario():
        remove = agent.subscribe(stop)
        with pytest.raises(asyncio.CancelledError):
            await agent.prompt("开始")
        remove()
        await agent.continue_()

    asyncio.run(scenario())
    assert provider.requests[1] == [UserMessage("开始"), UserMessage("缩短")]
    assert provider.requests[2][-1] == UserMessage("再补充")


def test_console_commands(monkeypatch, capsys) -> None:
    """模拟交互中的命令和普通输入，确认退出前等到已排队的所有任务完成。"""
    provider = Scripted([Text("回答")], [Text("修订")], [Text("追问")], [Text("第二个追问")])
    agent = Agent(provider, {})
    started, release = asyncio.Event(), asyncio.Event()
    lines = iter(
        ["/reset", "开始", "/status", "/follow 追加", "一般输入", "/steer 修改", "exit"]
    )

    async def hold(event):
        if event.type == "turn_start" and event.turn == 1:
            started.set()
            await release.wait()

    async def user_input():
        text = next(lines)
        if text == "/status":
            await started.wait()
        if text == "exit":
            release.set()
        return text

    monkeypatch.setattr("mini_pi.core.console._input", user_input)
    agent.subscribe(hold)
    asyncio.run(asyncio.wait_for(interactive(agent, queues=True), 5))
    assert [r[-1].text for r in provider.requests] == ["开始", "修改", "追加", "一般输入"]
    assert "[空闲]" in capsys.readouterr().out and not agent.state.running


def test_input_lifecycle_on_resume() -> None:
    """恢复时只通知新取出的消息。插话和追问标记为真正收到它们的轮次。"""
    agent = Agent(Scripted([Text("草稿")], [Text("答复")], [Text("补充")]), {})
    inputs = []

    def observe(event: Event):
        if isinstance(event.message, UserMessage):
            inputs.append((event.turn, event.type, event.status))
        if event.delta == "草稿":
            agent.follow_up("然后再答")
            agent.steer("先改方向")
            agent.abort()

    async def scenario():
        agent.subscribe(observe)
        with pytest.raises(asyncio.CancelledError):
            await agent.prompt("问题")
        assert await agent.continue_() == "补充"

    asyncio.run(scenario())
    assert inputs == [
        (turn, phase, kind)
        for turn, kind in [(1, "prompt"), (1, "steer"), (2, "follow_up")]
        for phase in ("message_start", "message_end")
    ]
