"""Agent 与模型提供方共享的消息协议，不依赖任何模型 SDK。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SystemMessage:
    """S08 中合并完分节和补丁的系统指令，text 由适配器放在协议指定的位置。"""

    text: str


@dataclass(frozen=True)
class Usage:
    """本次响应的非缓存输入、输出、缓存读写及服务报告的总 Token 数。"""

    input: int = 0
    output: int = 0
    cacheRead: int = 0
    cacheWrite: int = 0
    totalTokens: int = 0

    @property
    def total(self) -> int:
        """优先返回服务的总量，缺失时按互不重叠的分项求和。"""
        return self.totalTokens or self.input + self.output + self.cacheRead + self.cacheWrite


@dataclass(frozen=True)
class UserMessage:
    """用户提交的一段文本 text。"""

    text: str


@dataclass(frozen=True)
class Text:
    """助手回复中的文本块，text 保存原文。"""

    text: str


@dataclass(frozen=True)
class ToolCall:
    """一次调用的唯一标识 id、工具名 name 和已解码的参数对象 arguments。"""

    id: str
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class AssistantMessage:
    """助手在一轮中生成的内容块 content，可以同时包含文本和多个工具调用。"""

    content: tuple[Text | ToolCall, ...]
    usage: Usage | None = None

    @property
    def tool_calls(self) -> list[ToolCall]:
        """按助手给出的顺序返回全部调用，纯文本回复返回空列表。"""
        return [block for block in self.content if isinstance(block, ToolCall)]

    @property
    def text(self) -> str:
        """按顺序拼接文本块，纯工具请求返回空字符串。"""
        return "".join(block.text for block in self.content if isinstance(block, Text))


@dataclass(frozen=True)
class ToolResult:
    """通过 call_id 关联调用，text 是执行结果，is_error 标识工具是否失败。"""

    call_id: str
    text: str
    is_error: bool = False


type Message = SystemMessage | UserMessage | AssistantMessage | ToolResult


@dataclass(frozen=True)
class ToolSpec:
    """仅含名称、用途与参数 JSON Schema 的工具声明，不携带本地执行函数。"""

    name: str
    description: str
    parameters: dict


def checked_message(
    blocks: list[Text | ToolCall], usage: Usage | None = None
) -> AssistantMessage:
    """从完整响应块构造助手消息。空响应、无效调用或重复 ID 抛出 RuntimeError。"""
    message = AssistantMessage(tuple(blocks), usage)
    if not message.text.strip() and not message.tool_calls:
        raise RuntimeError("模型没有给出完整回答。")
    ids = set()
    for call in message.tool_calls:
        if not call.id or call.id in ids or not call.name:
            raise RuntimeError("工具调用名称或 ID 无效。")
        if not isinstance(call.arguments, dict):
            raise RuntimeError("工具参数必须是 JSON 对象。")
        ids.add(call.id)
    return message
