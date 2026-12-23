"""保留通用循环入口，按传入的能力选用章节实现。"""

from mini_pi.ai import Message
from mini_pi.ai.streaming import StreamProvider
from mini_pi.config import MAX_TURNS
from mini_pi.core.events import Emit, ignore
from mini_pi.core.executor import ToolExecutor
from mini_pi.core.queues import Inbox
from mini_pi.tools import Tool
from s04_streaming_events.code import run_loop as simple_loop
from s04_streaming_events.code import stream_reply
from s06_steering_followup.code import run_loop as queued_loop

__all__ = ["run_loop", "stream_reply"]


async def run_loop(
    provider: StreamProvider,
    messages: list[Message],
    tools: dict[str, Tool],
    emit: Emit = ignore,
    *,
    resume: bool = False,
    inbox: Inbox | None = None,
    executor: ToolExecutor | None = None,
    max_turns: int = MAX_TURNS,
) -> str:
    """按 inbox 和 executor 运行已有历史，返回回答。模型、预算及输入错误向上传递。"""
    if inbox is None and executor is None:
        return await simple_loop(
            provider, messages, tools, emit, resume=resume, max_turns=max_turns
        )
    return await queued_loop(
        provider,
        messages,
        tools,
        emit,
        resume=resume,
        inbox=inbox,
        max_turns=max_turns,
        execute=(executor or ToolExecutor()).submit,
    )
