"""S04 · 循环、状态持有者和界面共享的事件类型。"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from mini_pi.ai import Message, ToolCall, ToolResult
from s04_streaming_events.streaming import ToolDelta

type EventType = Literal[
    "agent_start",
    "agent_end",
    "turn_start",
    "turn_end",
    "message_start",
    "message_update",
    "message_end",
    "tool_execution_start",
    "tool_execution_update",
    "tool_execution_end",
]


@dataclass(frozen=True)
class Event:
    """一条事件。type 与 turn 标明位置，message、call、delta 和 status 按事件类型提供。"""

    type: EventType
    turn: int = 0
    message: Message | None = None
    call: ToolCall | None = None
    delta: str = ""
    status: str = ""
    tool_delta: ToolDelta | None = None
    # turn_end 按调用顺序携带本轮回执，agent_end 只携带本次运行新增的消息。
    tool_results: tuple[ToolResult, ...] = ()
    messages: tuple[Message, ...] = ()


type Listener = Callable[[Event], Awaitable[None] | None]
type Emit = Callable[[Event], Awaitable[None]]


async def ignore(event: Event) -> None:
    """在没有订阅者时接受并忽略 event，返回 None。"""
