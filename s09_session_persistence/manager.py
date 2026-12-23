"""S09 · 追加 JSONL、重建索引和应用上下文编辑。"""

import json
import warnings
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from mini_pi.session.context import AgentMessage

type Entry = dict


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _new_id(used: dict) -> str:
    while (key := uuid4().hex[:8]) in used:
        continue
    return key


def entry_messages(e: Entry) -> list[AgentMessage]:
    """把日志条目 e 投影为应用消息，元数据不产生消息。未知结构可能抛出 KeyError。"""
    match e["type"]:
        case "message":
            message = e["message"]
            if message.get("content") is None and message["role"] in {
                "user",
                "assistant",
                "toolResult",
                "system",
            }:
                message = {**message, "content": "" if message["role"] == "system" else []}
            return [message]
        case "custom_message":
            return [
                {
                    "role": "custom",
                    "content": e.get("content") or [],
                    "customType": e["customType"],
                    "display": e["display"],
                    "details": e.get("details"),
                    "timestamp": e["timestamp"],
                }
            ]
        case _:
            return []


@dataclass
class Projected:
    """source 保留日志位置，messages 是该条目在本次上下文中的零到多条消息。"""

    source: Entry
    messages: list[AgentMessage]


def project(path: list[Entry], render=entry_messages) -> list[Projected]:
    """按路径选取最新的编辑，逐条调用 render 保留来源。原始记录保持不变。"""
    edits = {e["targetId"]: e["replacement"] for e in path if e["type"] == "context_edit"}
    result = []
    for e in path:
        messages = render(e)
        if e["id"] in edits:
            change = edits[e["id"]]
            if change is None:
                messages = []
            else:
                for i, m in enumerate(messages):
                    if m["role"] in {"user", "assistant", "toolResult", "custom"}:
                        body = change["content"]
                        if m["role"] in {"assistant", "toolResult"} and isinstance(body, str):
                            body = [{"type": "text", "text": body}]
                        messages[i] = {**m, "content": body}
        result.append(Projected(e, messages))
    return result


def _migrate(header: Entry, entries: list[Entry]) -> None:
    if header.get("version", 1) == 1:
        used = {}
        previous = None
        for e in entries:
            key = _new_id(used)
            e.update(id=key, parentId=previous)
            used[key] = e
            previous = key
        for e in entries:
            if "firstKeptEntryIndex" in e:
                idx = e.pop("firstKeptEntryIndex")
                if not 1 <= idx <= len(entries):
                    raise ValueError("旧会话的压缩点无效。")
                e["firstKeptEntryId"] = entries[idx - 1]["id"]
    for e in entries:
        if e.get("message", {}).get("role") == "hookMessage":
            e["message"]["role"] = "custom"


class SessionManager:
    """持有一个会话的日志、ID 索引和活动叶。每个文件只允许一个写入进程。"""

    def __init__(self, cwd: Path, directory: Path | None = None) -> None:
        """为工作区 cwd 分配会话标识。directory 为空时仅在内存中运行。"""
        self.cwd = cwd.resolve()
        self.directory = directory.resolve() if directory else None
        self.header = {
            "type": "session",
            "version": 3,
            "id": str(uuid4()),
            "timestamp": _now(),
            "cwd": str(self.cwd),
        }
        name = (
            self.header["timestamp"].replace(":", "-").replace(".", "-")
            + "_"
            + self.header["id"]
            + ".jsonl"
        )
        self.file = self.directory / name if self.directory else None
        self.entries: list[Entry] = []
        self.by_id: dict[str, Entry] = {}
        self.leaf_id: str | None = None
        self._size = 0
        self._separator = b""

    @classmethod
    def open(cls, file: Path) -> "SessionManager":
        """按物理顺序重建索引。跳过坏行，拒绝未知版本、重复 ID 和断链。旧版迁入新文件。"""
        file = file.resolve()
        rows = []
        last = b""
        with file.open("rb") as stream:
            for number, last in enumerate(stream, 1):
                try:
                    row = json.loads(last)
                    if not isinstance(row, dict) or not isinstance(row.get("type"), str):
                        raise ValueError
                    rows.append(row)
                except (ValueError, UnicodeError):
                    warnings.warn(f"跳过 JSONL 第 {number} 行。", stacklevel=2)
            size = stream.tell()
        if not rows or rows[0]["type"] != "session" or not rows[0].get("cwd"):
            raise ValueError("缺少会话文件头。")
        header, *entries = rows
        manager = cls(Path(header["cwd"]), file.parent)
        version = header.get("version", 1)
        if version in (1, 2):
            _migrate(header, entries)
            manager.header["parentSession"] = str(file)
        elif version == 3:
            manager.header = header
            manager.file = file
            manager._size = size
            manager._separator = b"" if last.endswith(b"\n") else b"\n"
        else:
            raise ValueError(f"不支持的会话格式 v{version}。")
        for e in entries:
            manager._index(e)
        if version < 3:
            manager._flush()
        return manager

    @classmethod
    def recent(cls, cwd: Path, directory: Path) -> "SessionManager":
        """打开同一工作区最后修改的会话。找不到时创建尚未落盘的会话。"""
        for file in sorted(
            directory.glob("*.jsonl"), key=lambda f: f.stat().st_mtime_ns, reverse=True
        ):
            try:
                with file.open("rb") as stream:
                    header = json.loads(stream.readline())
                if (
                    isinstance(header, dict)
                    and header.get("type") == "session"
                    and Path(header["cwd"]).resolve() == cwd.resolve()
                ):
                    return cls.open(file)
            except (ValueError, KeyError, TypeError, OSError) as error:
                warnings.warn(f"无法恢复 {file} · {error}", stacklevel=2)
        return cls(cwd, directory)

    def _index(self, e: Entry) -> None:
        key = e.get("id")
        if (
            not key
            or key in self.by_id
            or "parentId" not in e
            or (e["parentId"] is not None and e["parentId"] not in self.by_id)
        ):
            raise ValueError(f"重复、无效或父节点缺失的条目 {key}。")
        self.entries.append(e)
        self.by_id[key] = e
        self.leaf_id = key

    def _flush(self, new: Entry | None = None) -> None:
        if not self.file:
            return
        if self._size:
            if not new:
                return
            batch = [new]
            if self.file.stat().st_size != self._size:
                raise RuntimeError("其他进程改动了会话，请重新打开。")
        else:
            batch = [self.header, *self.entries, *([new] if new else [])]
            if not any(
                e.get("message", {}).get("role") in {"user", "assistant"} for e in batch
            ):
                return
            self.file.parent.mkdir(parents=True, exist_ok=True)
        data = (
            self._separator
            + "".join(
                json.dumps(e, ensure_ascii=False, allow_nan=False) + "\n" for e in batch
            ).encode()
        )
        with self.file.open("ab" if self._size else "xb") as stream:
            stream.write(data)
        self._size += len(data)
        self._separator = b""

    def append(self, kind: str, **fields) -> str:
        """追加含 fields 的类型化条目并返回 ID。持久化失败时不推进内存指针。"""
        entry = {
            **deepcopy(fields),
            "type": kind,
            "id": _new_id(self.by_id),
            "parentId": self.leaf_id,
            "timestamp": _now(),
        }
        self._flush(entry)
        self._index(entry)
        return entry["id"]

    def append_message(self, message: AgentMessage) -> str:
        """保存原始应用消息，返回对应条目 ID。写入异常向上传递。"""
        if message.get("role") in {"branchSummary", "compactionSummary"}:
            raise ValueError("摘要应保存为独立条目。")
        if message["role"] == "custom":
            return self.append(
                "custom_message",
                customType=message.get("customType", "context"),
                content=message["content"],
                display=message.get("display", False),
                details=message.get("details"),
            )
        return self.append("message", message=message)

    def edit(self, target: str, content: str | list | None) -> str:
        """追加替换记录，None 表示隐藏。非法目标或内容抛出 ValueError。"""
        e = self.by_id.get(target)
        if (
            not e
            or e not in self.branch_path()
            or (
                e["type"] != "custom_message"
                and e.get("message", {}).get("role") not in {"user", "assistant", "toolResult"}
            )
        ):
            raise ValueError("只能编辑当前路径上的对话或自定义消息。")
        if content is not None and not isinstance(content, (str, list)):
            raise ValueError("替换内容必须是字符串、内容块列表或 None。")
        if isinstance(content, str) and e.get("message", {}).get("role") in {
            "assistant",
            "toolResult",
        }:
            content = [{"type": "text", "text": content}]
        return self.append(
            "context_edit",
            targetId=target,
            replacement=None if content is None else {"content": content},
        )

    def path_to(self, leaf: str | None) -> list[Entry]:
        """返回根到指定节点的路径。None 表示根之前，未知节点抛出 ValueError。"""
        path = []
        while leaf is not None:
            if leaf not in self.by_id:
                raise ValueError(f"找不到节点 {leaf}。")
            entry = self.by_id[leaf]
            path.append(entry)
            leaf = entry["parentId"]
        return path[::-1]

    def branch_path(self) -> list[Entry]:
        """返回当前活动路径，排除所有兄弟分支。"""
        return self.path_to(self.leaf_id)

    def settings(self) -> tuple[tuple[str, str] | None, str]:
        """从完整活动路径恢复最近的提供方、模型和思考级别，包含压缩点以前的配置。"""
        model, thinking = None, "off"
        for e in self.branch_path():
            if e["type"] == "model_change":
                model = (e["provider"], e["modelId"])
            elif e["type"] == "thinking_level_change":
                thinking = e["thinkingLevel"]
            elif e.get("message", {}).get("role") == "assistant":
                m = e["message"]
                model = (m.get("provider", ""), m.get("model", ""))
        return model, thinking

    def messages(self) -> list[AgentMessage]:
        """按来源投影当前上下文，返回与日志隔离的消息副本。"""
        return deepcopy([m for row in self.projection() for m in row.messages])

    def projection(self) -> list[Projected]:
        """从活动路径构造带来源的消息行，未知的压缩格式不能当作普通历史处理。"""
        path = self.branch_path()
        if any(e["type"] in {"branch_summary", "compaction"} for e in path):
            raise ValueError("此路径包含摘要，请从 S11 或后续章节恢复。")
        return project(path)
