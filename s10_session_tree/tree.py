"""S10 · 在已有父指针索引之上导航、标记和复制活动路径。"""

from copy import deepcopy
from pathlib import Path

from mini_pi.session.context import content_text
from s09_session_persistence.manager import Entry
from s09_session_persistence.manager import SessionManager as Log


class SessionManager(Log):
    """增加树操作。标签是对节点的注释，不改变原消息。"""

    def __init__(self, cwd: Path, directory: Path | None = None) -> None:
        """初始化工作区日志与标签索引，directory 为空时仅保留在内存中。"""
        super().__init__(cwd, directory)
        self.labels: dict[str, str] = {}

    def _index(self, e: Entry) -> None:
        super()._index(e)
        if e["type"] == "label":
            if e.get("label"):
                self.labels[e["targetId"]] = e["label"]
            else:
                self.labels.pop(e["targetId"], None)

    def branch(self, leaf: str | None) -> None:
        """仅移动内存指针，允许回到根之前。未知节点抛出 ValueError。"""
        self.path_to(leaf)
        self.leaf_id = leaf

    def target(self, key: str) -> tuple[str | None, str | None]:
        """解析导航目标。选中用户或自定义消息时返回其父节点与待修改文本。"""
        entry = self.path_to(key)[-1]
        if entry["type"] == "custom_message":
            return entry["parentId"], content_text(entry["content"])
        if entry.get("message", {}).get("role") == "user":
            return entry["parentId"], content_text(entry["message"]["content"])
        return key, None

    def label(self, key: str, label: str) -> str:
        """给已有节点追加标签，空字符串清除。未知目标抛出 ValueError。"""
        self.path_to(key)
        return self.append("label", targetId=key, label=label.strip() or None)

    def fork(self, user_id: str) -> tuple["SessionManager", str]:
        """复制到选中用户输入之前，返回新会话和原文。选择其他类型抛出 ValueError。"""
        if self.by_id.get(user_id, {}).get("message", {}).get("role") != "user":
            raise ValueError("fork 需要用户消息 ID。")
        parent, text = self.target(user_id)
        return self._copy(parent), text or ""

    def fork_at(self, key: str) -> "SessionManager":
        """复制包含指定节点的路径，未知 ID 抛出 ValueError。"""
        return self._copy(key)

    def clone(self) -> "SessionManager":
        """复制至当前叶节点，包含叶本身。原会话不变。"""
        return self._copy(self.leaf_id)

    def _copy(self, leaf: str | None) -> "SessionManager":
        result = type(self)(self.cwd, self.directory)
        if self.file:
            result.header["parentSession"] = str(self.file)
        # 标签也可能是路径中的父节点。剥离它们时重连边，并修正指向标签的压缩边界。
        pending = []
        replacements = {}
        for e in deepcopy(self.path_to(leaf)):
            if e["type"] == "label":
                pending.append(e["id"])
                continue
            for key in pending:
                replacements[key] = e["id"]
            pending.clear()
            if e["type"] == "compaction":
                key = e["firstKeptEntryId"]
                e["firstKeptEntryId"] = replacements.get(key, key)
            e["parentId"] = result.leaf_id
            result._index(e)
        result._flush()
        for key, value in self.labels.items():
            if key in result.by_id:
                result.label(key, value)
        return result
