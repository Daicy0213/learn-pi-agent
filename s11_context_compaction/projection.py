"""S11 · 从最新压缩点和保留边界恢复投影，原始条目及父指针不动。"""

from s08_context_engineering.messages import AgentMessage
from s09_session_persistence.manager import Entry, Projected, entry_messages
from s09_session_persistence.manager import project as apply_edits
from s10_session_tree.tree import SessionManager as Tree


def summary_messages(e: Entry) -> list[AgentMessage]:
    """把摘要条目还原为系统快照和摘要。普通条目沿用 S09 的解释规则。"""
    match e["type"]:
        case "branch_summary" if e.get("summary"):
            return [
                {
                    "role": "branchSummary",
                    "summary": e["summary"],
                    "fromId": e["fromId"],
                    "timestamp": e["timestamp"],
                }
            ]
        case "compaction":
            prefix = [e["systemMessage"]] if e.get("systemMessage") else []
            return [
                *prefix,
                {
                    "role": "compactionSummary",
                    "summary": e["summary"],
                    "tokensBefore": e["tokensBefore"],
                    "timestamp": e["timestamp"],
                },
            ]
        case _:
            return entry_messages(e)


def project(path: list[Entry], *, checkpoint: bool = True) -> list[Projected]:
    """投影根到叶的路径。默认从最近压缩点重建，分支摘要可禁用裁剪以检查离开路径。"""
    if checkpoint:
        last = next(
            (i for i in reversed(range(len(path))) if path[i]["type"] == "compaction"), None
        )
        if last is not None:
            marker = path[last]
            start = next(
                (i for i, e in enumerate(path[:last]) if e["id"] == marker["firstKeptEntryId"]),
                last,
            )
            tail = [e for e in path[start:last] if e.get("message", {}).get("role") != "system"]
            path = [marker, *tail, *path[last + 1 :]]

    def render(e: Entry) -> list[AgentMessage]:
        if checkpoint and e["type"] == "compaction" and e is not path[0]:
            return []
        return summary_messages(e)

    return apply_edits(path, render)


class SessionManager(Tree):
    """按当前叶恢复可压缩的会话。继承 S09 的写入和 S10 的导航与复制。"""

    def projection(self) -> list[Projected]:
        """返回当前路径上最近一次压缩后的带来源投影。"""
        return project(self.branch_path())
