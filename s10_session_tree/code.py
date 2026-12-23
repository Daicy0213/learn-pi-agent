"""S10 · 同一问题的两条路径与路径副本。"""

from pathlib import Path

from mini_pi.ai import Text, ToolCall
from mini_pi.core.console import Console
from mini_pi.core.executor import ToolExecutor
from mini_pi.core.replay import Scripted
from mini_pi.session.cli import run_lesson
from mini_pi.session.context import Prompt
from mini_pi.tools import WorkspaceTools
from s09_session_persistence.code import AgentSession as PersistentAgent
from s10_session_tree.tree import SessionManager

PROMPT = "读取 shipping.py，先描述边界错误，暂时不要给出修复方案。"


class AgentSession(PersistentAgent):
    """把移动活动叶与重建运行视图绑定为一次空闲期操作。"""

    async def navigate(self, key: str) -> str | None:
        """导航到 key，选中用户消息时返回草稿。无效 ID 或运行中抛出异常。"""
        self._require_idle()
        target, draft = self.manager.target(key)
        previous = self.manager.leaf_id
        if target != previous:
            self.manager.branch(target)
            try:
                self.restore(self.manager)
            except Exception:
                self.manager.branch(previous)
                raise
        return draft


async def demo(
    cwd: Path,
    tools: WorkspaceTools,
    executor: ToolExecutor,
    console: Console,
    *,
    persistent: bool = True,
) -> None:
    """在 cwd 用给定工具、执行器和终端回放响应。persistent 控制日志落盘，运行异常向上传递。"""
    manager = SessionManager(cwd, cwd.parent / ("demo-" + cwd.name) if persistent else None)
    model = Scripted(
        [ToolCall("r", "read", {"path": "shipping.py"})],
        [Text("边界遗漏。")],
        [Text("方案 A：改为大于等于。")],
        [Text("方案 B：先补边界测试。")],
    )
    agent = AgentSession(model, tools, manager, Prompt({}, []), executor=executor)
    agent.subscribe(console)
    await agent.prompt(PROMPT)
    shared = manager.leaf_id
    await agent.prompt("给最小补丁")
    old = manager.leaf_id
    user_id = manager.by_id[old]["parentId"]
    print("取回原问题", await agent.navigate(user_id))
    print("回到共同节点", manager.leaf_id == shared)
    await agent.prompt("只设计测试")
    print("活动路径包含方案 A", old in [e["id"] for e in manager.branch_path()])
    saved = SessionManager.open(manager.file) if manager.file else manager
    print("原文件保留方案 A" if manager.file else "内存保留方案 A", old in saved.by_id)
    fork, draft = manager.fork(user_id)
    clone = manager.clone()
    print("Fork", fork.leaf_id, "待修改", draft)
    print("Clone", clone.leaf_id, "与当前叶相同", clone.leaf_id == manager.leaf_id)


def main() -> None:
    """启动本章交互、单次请求、离线预览或实验。参数和运行错误以非零状态退出。"""
    run_lesson(10, PROMPT, demo, agent_type=AgentSession, manager_type=SessionManager)


if __name__ == "__main__":
    main()
