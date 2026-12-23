"""S06 · 在同一轮提交插话与追问，检查两条指令实际进入模型请求的时机。"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

from mini_pi.ai import AssistantMessage, Message, Text, ToolCall, UserMessage
from mini_pi.ai.streaming import StreamProvider
from mini_pi.config import MAX_TURNS
from mini_pi.core.console import Console, run_chapter
from mini_pi.core.events import Emit, Event, ignore
from mini_pi.core.replay import Scripted
from mini_pi.tools import Tool
from s04_streaming_events.code import run_turn, serial
from s05_stateful_agent.code import Agent as StatefulAgent
from s05_stateful_agent.code import user_message
from s06_steering_followup.queues import Inbox, Mode

PROMPT = "用 read 查看 shipping.py，先解释判定逻辑，再给出三条边界测试建议，暂不改文件。"


type Decision = Literal["end", "continue"] | None
type FinishTurn = Callable[[Event], Awaitable[Decision]]


async def run_loop(
    provider: StreamProvider,
    messages: list[Message],
    tools: dict[str, Tool],
    emit: Emit = ignore,
    *,
    resume: bool = False,
    inbox: Inbox | None = None,
    max_turns: int = MAX_TURNS,
    execute=serial,
    finish_turn: FinishTurn | None = None,
) -> str:
    """在轮次边界读取 inbox，返回最后的回答。无输入、超限、工具或模型中断时向上传递错误。

    复用 S04 的单轮执行。恢复时只为新出队的输入发布事件，不重复发布原问题。
    """
    if not messages:
        raise ValueError("请先提供用户消息或完整工具结果。")
    inbox = inbox if inbox is not None else Inbox()
    last = messages[-1]
    answered = isinstance(last, AssistantMessage)
    if answered and not (resume and (inbox.steering or inbox.follow_ups)):
        raise ValueError("助手已经回答，请先提交新问题。")
    inputs = [(last, "prompt")] if isinstance(last, UserMessage) and not resume else []
    start = len(messages) - len(inputs)
    turn = 0
    status = "error"

    decision: Decision = None

    async def notify(event: Event) -> None:
        nonlocal decision
        if event.type == "turn_end" and finish_turn is not None:
            decision = await finish_turn(event)
        await emit(event)

    def accept(*, idle: bool) -> None:
        # 只在有预算时消费。先保留输入，再让可取消的监听器看到它。
        if turn >= max_turns:
            raise RuntimeError("达到轮数上限，可用 /continue 继续。")
        for message, kind in inbox.drain(idle=idle):
            messages.append(message)
            inputs.append((message, kind))

    try:
        await emit(Event("agent_start"))
        accept(idle=answered)
        while True:
            # 内层解决当前任务。完成整批工具后才允许插话。
            while True:
                turn += 1
                reply, more = await run_turn(
                    provider, messages, tools, turn, inputs, notify, execute
                )
                inputs.clear()
                await asyncio.sleep(0)
                if decision == "end":
                    status = "ok"
                    return reply.text
                if not more and not inbox.steering:
                    break
                accept(idle=False)

            # 追问只能在自然停止点启动下一项任务。
            # 显式继续只要求一次新请求，已有的插话、工具反馈或追问均可满足。
            if not inbox.follow_ups and decision != "continue":
                status = "ok"
                return reply.text
            accept(idle=True)
    except asyncio.CancelledError:
        status = "aborted"
        raise
    finally:
        await emit(Event("agent_end", turn, status=status, messages=tuple(messages[start:])))


class Agent(StatefulAgent):
    """复用 S05 的活动任务与状态，在任务内为两种意图分别排队。"""

    def __init__(
        self,
        provider: StreamProvider,
        tools: dict[str, Tool],
        *,
        max_turns: int = MAX_TURNS,
        steering_mode: Mode = "one-at-a-time",
        follow_up_mode: Mode = "one-at-a-time",
    ) -> None:
        """为模型和工具设置轮数及两种投递策略。非法预算或模式抛出 ValueError。"""
        super().__init__(provider, tools, max_turns=max_turns)
        self.inbox = Inbox(steering_mode=steering_mode, follow_up_mode=follow_up_mode)
        self.execute = serial
        self.finish_turn: FinishTurn | None = None

    async def _drive(self, resume: bool) -> str:
        return await run_loop(
            self.provider,
            self.state.messages,
            self.tools,
            self._emit,
            resume=resume,
            inbox=self.inbox,
            max_turns=self.max_turns,
            execute=self.execute,
            finish_turn=self.finish_turn,
        )

    def _can_continue(self) -> bool:
        return super()._can_continue() or bool(self.inbox.steering or self.inbox.follow_ups)

    def reset(self) -> None:
        """空闲时清空历史和队列，保留投递模式。运行中抛出 RuntimeError。"""
        super().reset()
        self.inbox.clear()

    def steer(self, text: str) -> None:
        """把 text 放入插话队列，下一轮前处理。仅运行中接受，空文本抛出 ValueError。"""
        self._enqueue(text, steering=True)

    def follow_up(self, text: str) -> None:
        """把 text 放入追问队列，任务自然停止时处理。仅运行中接受，空文本抛出 ValueError。"""
        self._enqueue(text, steering=False)

    def _enqueue(self, text: str, *, steering: bool) -> None:
        if not self.state.running or self.state.status != "running":
            raise RuntimeError("当前没有运行中的任务，请直接输入问题。")
        queue = self.inbox.steering if steering else self.inbox.follow_ups
        queue.append(user_message(text))


async def demo(tools: dict[str, Tool], console: Console, **modes: Mode) -> None:
    """用真实 tools、固定回复和 console 演示队列优先级，异常向上传递。"""
    provider = Scripted(
        [ToolCall("r1", "read", {"path": "shipping.py"})],
        [Text("已按新要求完成分析。")],
        [Text("补充问题已处理。")],
    )
    agent = Agent(provider, tools, **modes)
    agent.subscribe(console)

    def on_read(event: Event) -> None:
        if event.type == "tool_execution_start":
            agent.follow_up("最后列出回归测试")
            agent.steer("只分析，不修改")

    agent.subscribe(on_read)
    await agent.prompt("检查实现")
    for index, request in enumerate(provider.requests, 1):
        inputs = [m.text for m in request if isinstance(m, UserMessage)]
        print(f"请求 {index} 看见的用户消息：{inputs}")


def main() -> None:
    """启动本章双层循环，支持两种投递模式。参数错误时非零退出。"""
    run_chapter(PROMPT, demo, queues=True, agent_type=Agent)


if __name__ == "__main__":
    main()
