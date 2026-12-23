"""S05 · 把单次循环封装为可观察、可取消并能继续的有状态 Agent。"""

import asyncio
import inspect
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from mini_pi.ai import AssistantMessage, Message, Text, ToolCall, ToolResult, UserMessage
from mini_pi.ai.streaming import StreamProvider
from mini_pi.config import MAX_TURNS
from mini_pi.core.console import Console, run_chapter
from mini_pi.core.events import Event, Listener
from mini_pi.core.replay import Scripted
from mini_pi.tools import Tool
from s04_streaming_events.code import run_loop

PROMPT = "请读取 shipping.py，说明如何设计边界测试。分点说明每个输入的作用。"


@dataclass
class AgentState:
    """messages 保存历史，running、turn、partial、pending 描述现场，status 记录最近运行结果。"""

    messages: list[Message] = field(default_factory=list)
    running: bool = False
    turn: int = 0
    partial: str = ""
    streaming_message: AssistantMessage | None = None
    pending: set[str] = field(default_factory=set)
    status: str = "idle"


class Agent:
    """管理同一会话的模型、工具、事件订阅和运行互斥。所有方法在同一事件循环使用。"""

    def __init__(
        self,
        provider: StreamProvider,
        tools: dict[str, Tool],
        *,
        max_turns: int = MAX_TURNS,
    ) -> None:
        """保存模型、工具。轮数上限 max_turns 非正时抛出 ValueError。"""
        if max_turns < 1:
            raise ValueError("max_turns 必须为正。")
        self.provider = provider
        self.tools = tools
        self.max_turns = max_turns
        self.state = AgentState()
        self._listeners: list[Listener] = []
        self._task: asyncio.Task[str] | None = None
        self._idle = asyncio.Event()
        self._idle.set()

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """按注册顺序订阅事件，返回可重复调用的退订函数。监听器异常仅记录日志。"""
        self._listeners.append(listener)

        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    async def _emit(self, event: Event) -> None:
        state = self.state
        state.turn = event.turn
        if isinstance(event.message, AssistantMessage) and event.type in {
            "message_start",
            "message_update",
        }:
            state.streaming_message = event.message
        if event.type == "message_update":
            state.partial += event.delta
        elif event.type == "message_end":
            state.partial = ""
            state.streaming_message = None
        elif event.type == "tool_execution_start" and event.call:
            state.pending.add(event.call.id)
        elif event.type == "tool_execution_end" and event.call:
            state.pending.discard(event.call.id)
        elif event.type == "agent_end":
            state.status = event.status
            state.partial = ""
            state.streaming_message = None
            state.pending.clear()
        for listener in tuple(self._listeners):
            try:
                action = listener(event)
                if inspect.isawaitable(action):
                    await action
            except Exception:
                logging.getLogger(__name__).exception("事件监听器出错")

    def _require_idle(self) -> None:
        if self.state.running:
            raise RuntimeError("已有任务在运行，请等待或取消。")

    async def prompt(self, text: str) -> str:
        """提交一个非空新任务，返回最后回答。运行中拒绝重入，取消及模型异常传递给调用者。"""
        self._require_idle()
        self.state.messages.append(user_message(text))
        return await self._run()

    async def continue_(self) -> str:
        """从待处理的消息继续并返回回答。空历史、无待办或运行中抛出 RuntimeError。"""
        self._require_idle()
        messages = self.state.messages
        if not messages:
            raise RuntimeError("没有可以继续的历史。")
        if not self._can_continue():
            raise RuntimeError("任务已经完成，请输入新问题。")
        return await self._run(resume=True)

    def _can_continue(self) -> bool:
        return isinstance(self.state.messages[-1], (UserMessage, ToolResult))

    async def _drive(self, resume: bool) -> str:
        return await run_loop(
            self.provider,
            self.state.messages,
            self.tools,
            self._emit,
            resume=resume,
            max_turns=self.max_turns,
        )

    async def _run(self, *, resume: bool = False) -> str:
        self._idle.clear()
        self.state.turn = 0
        self.state.running = True
        self.state.status = "running"
        self._task = asyncio.create_task(self._drive(resume))
        try:
            return await self._task
        except asyncio.CancelledError:
            self.state.status = "aborted"
            raise
        except Exception:
            self.state.status = "error"
            raise
        finally:
            self._task = None
            self.state.running = False
            self.state.partial = ""
            self.state.streaming_message = None
            self.state.pending.clear()
            self._idle.set()

    def abort(self) -> bool:
        """请求取消当前运行。首次成功发出请求返回 True，空闲或已请求取消时返回 False。"""
        task = self._task
        if not task or task.done() or task.cancelling() or self.state.status != "running":
            return False
        return task.cancel()

    async def wait_for_idle(self) -> None:
        """等待当前运行和监听器收尾。请在监听器之外调用，返回 None。"""
        await self._idle.wait()

    def reset(self) -> None:
        """清空历史，保留提供方、工具、工作区及监听器。运行中抛出 RuntimeError。"""
        self._require_idle()
        self.state = AgentState()


def user_message(text: str) -> UserMessage:
    """将非空 text 包装为用户消息，只有空白时抛出 ValueError。"""
    if not text.strip():
        raise ValueError("消息不能为空。")
    return UserMessage(text.strip())


async def demo(tools: dict[str, Tool], console: Console) -> None:
    """用 tools 发起可恢复读取，console 展示事件。仅处理预期的取消。"""
    provider = Scripted(
        [ToolCall("r1", "read", {"path": "shipping.py"})],
        [Text("未提交的草稿……")],
        [Text("继续完成。上一轮的文件内容仍在历史中。")],
    )
    agent = Agent(provider, tools)
    agent.subscribe(console)

    def cancel_draft(event: Event) -> None:
        if event.type == "message_update":
            agent.abort()

    unsubscribe = agent.subscribe(cancel_draft)
    try:
        await agent.prompt("读取文件，再说明边界条件")
    except asyncio.CancelledError:
        print(f"取消后历史末尾是 {type(agent.state.messages[-1]).__name__}。")
    finally:
        unsubscribe()
    await agent.continue_()
    count = sum(isinstance(m, UserMessage) for m in agent.state.messages)
    print(f"提交了 {count} 个用户问题，模型收到 {len(provider.requests)} 次请求。")


def main() -> None:
    """用本章 Agent 处理命令行参数和终端输入，失败时非零退出。"""
    run_chapter(PROMPT, demo, agent_type=Agent)


if __name__ == "__main__":
    main()
