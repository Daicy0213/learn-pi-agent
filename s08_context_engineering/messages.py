"""S08 · 用可区分角色的记录保存应用历史，只有请求边界才投影到模型消息。"""

from dataclasses import asdict, dataclass, field
from time import time_ns
from typing import Literal, NotRequired, TypedDict

from mini_pi.ai import (
    AssistantMessage,
    Message,
    Text,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)
from mini_pi.ai.types import SystemMessage as PlainSystem
from mini_pi.ai.types import Usage, checked_message


class SystemRecord(TypedDict):
    """系统快照或补丁。空缺的字段沿用前值，分节值为 None 时删除。"""

    role: Literal["system"]
    content: str | list[dict]
    sections: NotRequired[dict[str, str | None]]
    toolsAdded: NotRequired[list[dict]]
    toolsRemoved: NotRequired[list[str | dict]]
    timestamp: NotRequired[int]


class DialogueRecord(TypedDict):
    """用户、助手与工具回执的可序列化形式，保留来源和计量信息。"""

    role: Literal["user", "assistant", "toolResult"]
    content: str | list[dict]
    timestamp: NotRequired[int]
    toolCallId: NotRequired[str]
    toolName: NotRequired[str]
    isError: NotRequired[bool]
    usage: NotRequired[dict]
    stopReason: NotRequired[str]
    errorMessage: NotRequired[str]
    provider: NotRequired[str]
    api: NotRequired[str]
    model: NotRequired[str]


class AppRecord(TypedDict):
    """应用特有记录。界面可见性和是否进入请求是两个独立字段。"""

    role: Literal["custom", "bashExecution", "branchSummary", "compactionSummary"]
    content: NotRequired[str | list[dict]]
    display: NotRequired[bool]
    customType: NotRequired[str]
    details: NotRequired[object]
    exitCode: NotRequired[int]
    cancelled: NotRequired[bool]
    truncated: NotRequired[bool]
    command: NotRequired[str]
    output: NotRequired[str]
    excludeFromContext: NotRequired[bool]
    summary: NotRequired[str]
    fromId: NotRequired[str]
    tokensBefore: NotRequired[int]
    timestamp: NotRequired[int | str]


type AgentMessage = SystemRecord | DialogueRecord | AppRecord


@dataclass(frozen=True)
class SystemMessage(PlainSystem):
    """扩展 S03 的纯文本消息。text 是本次正文，其余字段在本条消息的位置生效。"""

    sections: dict[str, str | None] = field(default_factory=dict)
    tools_added: tuple[ToolSpec, ...] = ()
    tools_removed: tuple[str, ...] = ()
    timestamp: int | None = None


def tool_name(reference: str | dict) -> str:
    """从 Pi 的工具引用或旧版课程的名称字符串取名。无名称时抛出 KeyError。"""
    return reference if isinstance(reference, str) else reference["name"]


def record(
    message: Message, *, provider: str = "", model: str = "", api: str = "", tool_name: str = ""
) -> AgentMessage:
    """编码内部消息并记录来源与用量，返回可写入会话的文本消息。"""
    now = time_ns() // 1_000_000
    if isinstance(message, SystemMessage):
        row: SystemRecord = {
            "role": "system",
            "content": message.text,
            "timestamp": message.timestamp if message.timestamp is not None else now,
        }
        if message.sections:
            row["sections"] = dict(message.sections)
        if message.tools_added:
            row["toolsAdded"] = [asdict(t) for t in message.tools_added]
        if message.tools_removed:
            row["toolsRemoved"] = [{"name": name} for name in message.tools_removed]
        return row
    if isinstance(message, (PlainSystem, UserMessage)):
        role = "system" if isinstance(message, PlainSystem) else "user"
        return {"role": role, "content": message.text, "timestamp": now}
    if isinstance(message, ToolResult):
        return {
            "role": "toolResult",
            "toolCallId": message.call_id,
            "toolName": tool_name,
            "content": [{"type": "text", "text": message.text}],
            "isError": message.is_error,
            "timestamp": now,
        }
    usage = asdict(message.usage or Usage())
    usage["totalTokens"] = (message.usage or Usage()).total
    blocks = [
        {"type": "text" if isinstance(b, Text) else "toolCall", **asdict(b)}
        for b in message.content
    ]
    return {
        "role": "assistant",
        "content": blocks,
        "api": api,
        "provider": provider,
        "model": model,
        "usage": usage,
        "stopReason": "toolUse" if message.tool_calls else "stop",
        "timestamp": now,
    }


def content_text(value: str | list[dict], separator: str = "") -> str:
    """按 separator 拼接文本块。不支持的非文本块抛出 ValueError，避免恢复时静默丢掉图像。"""
    if isinstance(value, str):
        return value
    if any(b.get("type") != "text" for b in value):
        raise ValueError("此教程只支持文本内容块。")
    return separator.join(b["text"] for b in value)


def usage_of(m: AgentMessage) -> Usage | None:
    """从助手消息或摘要记录提取模型用量，缺失时返回 None。"""
    data = m.get("usage")
    return Usage(**{k: data.get(k, 0) for k in Usage.__annotations__}) if data else None


def convert_message(m: AgentMessage) -> Message | None:
    """转换一条应用消息。系统补丁保留原位，被排除的内容返回 None，未知角色抛出 ValueError。"""
    role = m["role"]
    if role == "system":
        body = content_text(m.get("content", ""), "\n")
        if not any(m.get(k) for k in ("sections", "toolsAdded", "toolsRemoved", "timestamp")):
            return PlainSystem(body)
        return SystemMessage(
            body,
            dict(m.get("sections", {})),
            tuple(
                ToolSpec(t["name"], t.get("description", ""), t.get("parameters", {}))
                for t in m.get("toolsAdded", [])
            ),
            tuple(tool_name(t) for t in m.get("toolsRemoved", [])),
            m.get("timestamp"),
        )
    if role in {"user", "custom"}:
        return UserMessage(content_text(m["content"]))
    if role == "toolResult":
        return ToolResult(m["toolCallId"], content_text(m["content"]), m.get("isError", False))
    if role == "assistant":
        if m.get("stopReason") in {"error", "aborted"}:
            return None
        blocks = []
        for block in m["content"]:
            if block["type"] == "text":
                blocks.append(Text(block["text"]))
            elif block["type"] == "toolCall":
                blocks.append(ToolCall(block["id"], block["name"], block["arguments"]))
            else:
                raise ValueError("当前提供方不能无损恢复该助手内容块。")
        return checked_message(blocks, usage_of(m))
    if role == "bashExecution":
        if m.get("excludeFromContext"):
            return None
        output = m.get("output") or "（无输出）"
        note = "（已取消）" if m.get("cancelled") else ""
        if m.get("exitCode"):
            note += f"（退出码 {m['exitCode']}）"
        if m.get("truncated"):
            note += "（输出已截断）"
        return UserMessage(f"运行命令 {m['command']}\n{output}{note}")
    if role in {"branchSummary", "compactionSummary"}:
        title = "另一分支的工作摘要" if role == "branchSummary" else "前文压缩摘要"
        return UserMessage(f"{title}，供继续任务参考。\n<summary>\n{m['summary']}\n</summary>")
    raise ValueError(f"未知应用消息类型 {role}")


def convert_to_llm(messages: list[AgentMessage]) -> list[Message]:
    """按原顺序转换为模型消息。拒绝孤立结果和未配对的调用。"""
    output = []
    pending = {}
    for raw in messages:
        m = convert_message(raw)
        if m is None:
            continue
        if isinstance(m, PlainSystem):
            output.append(m)
            continue
        if isinstance(m, ToolResult):
            if m.call_id not in pending:
                raise ValueError(f"孤立或重复的工具结果 {m.call_id}。")
            del pending[m.call_id]
        else:
            if pending:
                raise ValueError("上下文筛选拆散了工具调用和结果。")
            if isinstance(m, AssistantMessage):
                pending = {c.id: c.name for c in m.tool_calls}
        output.append(m)
    if pending:
        raise ValueError("上下文筛选拆散了工具调用和结果。")
    return output
