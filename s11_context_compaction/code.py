"""S11 · 切分工具轮次、生成增量摘要并总结离开的分支。"""

import warnings
from contextlib import aclosing
from pathlib import Path
from time import time_ns

from mini_pi.ai import Message, Text, ToolCall, ToolSpec
from mini_pi.ai.streaming import ContextOverflow, OutputStream, ResponseTooLong, StreamProvider
from mini_pi.core.console import Console
from mini_pi.core.events import Event
from mini_pi.core.executor import ToolExecutor
from mini_pi.core.replay import Scripted
from mini_pi.session.cli import run_lesson
from mini_pi.session.context import Prompt
from mini_pi.tools import Tool, WorkspaceTools
from s10_session_tree.code import AgentSession as TreeAgent
from s11_context_compaction.compaction import Budget, branch_summary, compact, measure, prepare
from s11_context_compaction.projection import SessionManager

PROMPT = "读取 shipping.py，说明 99、100、101 元三个边界的实际结果，保留表达式和验证依据。"


class AgentSession(TreeAgent):
    """在树状会话的请求前后检查预算，提供显式压缩、摘要导航及一次溢出恢复。"""

    def __init__(
        self,
        provider: StreamProvider,
        tools: dict[str, Tool],
        manager: SessionManager,
        prompt: Prompt,
        *,
        budget: Budget | None = None,
        **options,
    ) -> None:
        """初始化会话，budget 为空时关闭压缩。其余参数与恢复错误交给 S09。"""
        self.budget = budget
        self._retried = False
        self._summarizing = False
        super().__init__(provider, tools, manager, prompt, **options)

    def _require_idle(self) -> None:
        super()._require_idle()
        if self._summarizing:
            raise RuntimeError("请等待摘要完成。")

    async def _emit(self, event: Event) -> None:
        if event.type == "agent_start":
            self._retried = False
        elif event.type == "turn_end" and event.status == "ok" and not event.tool_results:
            await self._auto()
        await super()._emit(event)

    async def _auto(self) -> None:
        if self.budget and self.budget.should_compact(
            measure(self.manager.branch_path()).tokens
        ):
            try:
                await compact(self.manager, self.backend, self.budget)
            except (RuntimeError, ValueError) as exc:
                warnings.warn(f"自动压缩失败，保留原始消息。{exc}", stacklevel=2)

    async def stream(self, messages: list[Message], tools: list[ToolSpec]) -> OutputStream:
        """接收循环的消息与工具，依据日志重建请求。上下文溢出最多压缩重试一次，其他错误透传。"""
        await self._auto()
        while True:
            try:
                async with aclosing(super().stream(messages, tools)) as stream:
                    async for item in stream:
                        yield item
                return
            except (ContextOverflow, ResponseTooLong) as error:
                if isinstance(error, ResponseTooLong) and error.partial is not None:
                    # S04 已能为被截断的调用生成失败回执。不能在这里重放工具请求。
                    raise
                if not self.budget or not self.budget.enabled or self._retried:
                    raise
                self._retried = True
                attempt = self.manager.append_message(
                    {
                        "role": "assistant",
                        "content": [],
                        "provider": self.service,
                        "model": self.model,
                        "api": self.api,
                        "timestamp": time_ns() // 1_000_000,
                        "stopReason": "error",
                        "errorMessage": str(error),
                    }
                )
                self.manager.edit(attempt, None)
                if not await compact(self.manager, self.backend, self.budget):
                    raise
                self.state.partial = ""
                self.state.streaming_message = None
                warnings.warn("上一条回复未完成，已压缩上下文并重试一次。", stacklevel=2)

    async def navigate(
        self, key: str, *, summarize: bool = False, focus: str = ""
    ) -> str | None:
        """导航到 key，可按 focus 总结离开的分支。失败时不切换，成功后返回待编辑文本。"""
        if not summarize:
            return await super().navigate(key)
        self._require_idle()
        target, draft = self.manager.target(key)
        if key == self.manager.leaf_id and target == key:
            return None
        if not self.budget:
            raise ValueError("本章未启用分支摘要。")
        self._summarizing = True
        try:
            await branch_summary(self.manager, target, self.backend, self.budget, focus)
        finally:
            self._summarizing = False
        self.restore(self.manager)
        return draft

    async def compact(self, focus: str = "") -> str | None:
        """手动按 focus 压缩当前路径并刷新历史。返回新 ID 或 None。运行中或未启用时拒绝。"""
        self._require_idle()
        if not self.budget:
            raise ValueError("本章未启用上下文压缩。")
        self._summarizing = True
        try:
            key = await compact(self.manager, self.backend, self.budget, focus)
        finally:
            self._summarizing = False
        if key:
            self.restore(self.manager)
        return key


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
    budget = Budget(keep=1, enabled=False)
    model = Scripted(
        [Text("约束已记录。")],
        [ToolCall("r", "read", {"path": "shipping.py"})],
        [Text("结果依次为 8、8、0 元。")],
        [Text("目标：核对临界值，不修改代码。")],
        [Text("本轮前缀：已读文件，使用严格大于。")],
        [Text("下一步：补一条等于 100 的测试。")],
        [Text("进度：已识别遗漏，决定先补测试。")],
        [Text("本轮请求：给出下一步。")],
        [Text("分支结论：先验证边界。")],
    )
    agent = AgentSession(
        model,
        tools,
        manager,
        Prompt({"preamble": "核实后回答。"}, []),
        executor=executor,
        budget=budget,
    )
    agent.subscribe(console)
    await agent.prompt("只分析，不改代码。")
    shared = manager.leaf_id
    await agent.prompt(PROMPT)
    plan = prepare(manager.branch_path(), budget)
    print("切分前估计", plan.tokens, "历史与本轮前缀", len(plan.history), len(plan.prefix))
    first = await agent.compact()
    print("首个压缩点", manager.by_id[first]["details"])
    await agent.prompt("下一步呢？")
    await agent.compact()
    print("增量请求包含旧摘要", "<previous-summary>" in model.requests[-2][-1].text)
    print(
        "原始条目",
        len(manager.entries),
        "投影消息",
        len(manager.messages()),
        "用量",
        measure(manager.branch_path()),
    )
    await agent.navigate(shared, summarize=True)
    print("切换后", [m["role"] for m in manager.messages()])


def main() -> None:
    """启动本章交互、单次请求、离线预览或实验。参数和运行错误以非零状态退出。"""
    run_lesson(11, PROMPT, demo, agent_type=AgentSession, manager_type=SessionManager)


if __name__ == "__main__":
    main()
