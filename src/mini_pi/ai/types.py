"""复用 S03 的统一消息类型。"""

from s03_llm_abstraction.model import (
    AssistantMessage,
    Message,
    SystemMessage,
    Text,
    ToolCall,
    ToolResult,
    ToolSpec,
    Usage,
    UserMessage,
    checked_message,
)

__all__ = [
    "SystemMessage",
    "Usage",
    "UserMessage",
    "Text",
    "ToolCall",
    "AssistantMessage",
    "ToolResult",
    "Message",
    "ToolSpec",
    "checked_message",
]
