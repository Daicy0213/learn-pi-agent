"""S08 · 回放系统状态，直到协议边界才决定是否折叠中途的系统消息。"""

from collections.abc import Iterable
from dataclasses import dataclass

from mini_pi.ai import Message, ToolSpec
from mini_pi.ai.types import SystemMessage as PlainSystem
from s08_context_engineering.messages import (
    AgentMessage,
    SystemMessage,
    SystemRecord,
    content_text,
    record,
    tool_name,
)


def system_state(messages: Iterable[AgentMessage]) -> SystemRecord | None:
    """顺序回放正文、具名分节与工具声明。无系统消息返回 None，错误引用会被拒绝。"""
    bodies = []
    sections, tools = {}, {}
    timestamp = None
    seen = False
    for m in messages:
        if m["role"] != "system":
            continue
        seen = True
        if timestamp is None:
            timestamp = m.get("timestamp")
        if body := content_text(m.get("content", ""), "\n"):
            bodies.append(body)
        for key, value in m.get("sections", {}).items():
            if value is None:
                sections.pop(key, None)
            else:
                sections[key] = value
        for ref in m.get("toolsRemoved", []):
            tools.pop(tool_name(ref), None)
        for tool in m.get("toolsAdded", []):
            tools[tool["name"]] = tool
    if not seen:
        return None
    result: SystemRecord = {
        "role": "system",
        "content": "\n\n".join(bodies),
        "toolsAdded": list(tools.values()),
    }
    if timestamp is not None:
        result["timestamp"] = timestamp
    if sections:
        result["sections"] = sections
    return result


def system_patch(previous: SystemRecord | None, current: SystemRecord) -> SystemRecord | None:
    """首轮返回完整状态，之后只返回变化的分节和工具，完全一致时返回 None。"""
    if previous is None:
        return current.copy()
    old, new = previous.get("sections", {}), current.get("sections", {})
    changes = {k: v for k, v in new.items() if old.get(k) != v}
    changes.update({k: None for k in old if k not in new})
    before = {t["name"]: t for t in previous.get("toolsAdded", [])}
    after = {t["name"]: t for t in current.get("toolsAdded", [])}
    added = [t for name, t in after.items() if before.get(name) != t]
    removed = [key for key in before if key not in after]
    if not (changes or added or removed or previous["content"] != current["content"]):
        return None
    # 正文是追加日志。可变的基础说明由 Prompt 放在 preamble 分节。
    before_text, target = (
        content_text(previous["content"], "\n"),
        content_text(current["content"], "\n"),
    )
    if target == before_text:
        extra = ""
    elif not before_text:
        extra = target
    elif target.startswith(before_text + "\n\n"):
        extra = target[len(before_text) + 2 :]
    else:
        raise ValueError("系统正文只能追加。请将需要替换的规则写入具名分节。")
    patch: SystemRecord = {"role": "system", "content": extra}
    if changes:
        patch["sections"] = changes
    if added:
        patch["toolsAdded"] = added
    if removed:
        patch["toolsRemoved"] = removed
    return patch


def normalize_context(
    messages: list[Message],
    *,
    prompt: str = "",
    tools: list[ToolSpec] | None = None,
) -> list[Message]:
    """将单独传入的初始指令和工具放到首条系统消息。已有记录保持原位。"""
    if not prompt and not tools:
        return list(messages)
    return [SystemMessage(prompt, tools_added=tuple(tools or ()), timestamp=0), *messages]


@dataclass
class Request:
    """一次交给提供方的消息与工具声明。声明只包含数据，不带执行函数。"""

    messages: list[Message]
    tools: list[ToolSpec]


def resolve_transcript(messages: list[Message], *, mid_system: bool = False) -> Request:
    """按协议能力保留或折叠中途补丁，并计算有效工具。声明格式错误时抛出异常。"""
    system = system_state(record(m) for m in messages if isinstance(m, PlainSystem))
    if system is None:
        return Request(list(messages), [])
    tools = [ToolSpec(**spec) for spec in system["toolsAdded"]]
    if mid_system:
        return Request(list(messages), tools)
    body = "\n\n".join(filter(None, [system["content"], *system.get("sections", {}).values()]))
    dialogue = [m for m in messages if not isinstance(m, PlainSystem)]
    if body:
        dialogue.insert(0, PlainSystem(body))
    return Request(dialogue, tools)
