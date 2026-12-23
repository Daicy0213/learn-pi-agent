"""S09 · 在模型请求中断后重新打开 JSONL。"""

from pathlib import Path

from mini_pi.ai import Text, ToolCall, ToolResult
from mini_pi.ai.streaming import StreamProvider
from mini_pi.ai.types import SystemMessage
from mini_pi.core.console import Console
from mini_pi.core.events import Event
from mini_pi.core.executor import ToolExecutor
from mini_pi.core.replay import Scripted
from mini_pi.session.cli import run_lesson
from mini_pi.session.context import AgentMessage, Prompt, Transform, convert_to_llm, record
from mini_pi.tools import Tool, WorkspaceTools
from s08_context_engineering.code import ContextAgent
from s09_session_persistence.manager import SessionManager

PROMPT = "读取 shipping.py，记住这次讨论的代号叫白鹭，说明临界值的实际结果。"


def _recover(history: list[AgentMessage]) -> list[AgentMessage]:
    # 进程可能在工具产生副作用之后、回执落盘之前退出。只在请求副本中补齐，不重放工具。
    pending = {}
    result = []
    for m in [*history, {"role": "end"}]:
        role = m["role"]
        if role == "toolResult":
            pending.pop(m["toolCallId"], None)
        elif role != "system":
            for key, name in pending.items():
                missing = ToolResult(key, "没有对应回执，执行结果未知。请核对工作区。", True)
                result.append(record(missing, tool_name=name))
            pending.clear()
        if role == "assistant" and m.get("stopReason") not in {"aborted", "error"}:
            pending = {c["id"]: c["name"] for c in m["content"] if c["type"] == "toolCall"}
        if role != "end":
            result.append(m)
    return result


class AgentSession(ContextAgent):
    """用追加日志替换 S08 的内存记录，事件提交和请求变换保持不变。"""

    def __init__(
        self,
        provider: StreamProvider,
        tools: dict[str, Tool],
        manager: SessionManager,
        prompt: Prompt,
        *,
        executor: ToolExecutor | None = None,
        model: str = "offline",
        service: str = "scripted",
        api: str = "chat",
        transform: Transform | None = None,
    ) -> None:
        """按 manager 活动路径恢复到本地模型和工具。非法历史或工作目录会被拒绝。"""
        self.manager = manager
        super().__init__(
            provider,
            tools,
            prompt,
            executor=executor,
            model=model,
            service=service,
            api=api,
            transform=transform,
        )
        self.restore(manager)

    @property
    def history(self) -> list[AgentMessage]:
        """由当前日志生成应用历史快照，不把临时恢复回执写回磁盘。"""
        return self.manager.messages()

    def _append(self, message: AgentMessage) -> None:
        self.manager.append_message(message)

    def _request_history(self) -> list[AgentMessage]:
        return _recover(self.history)

    def restore(self, manager: SessionManager) -> None:
        """空闲时切换会话并重建模型历史。工作目录不一致或恢复失败时沿用原会话。"""
        self._require_idle()
        if manager.cwd != self.manager.cwd:
            raise ValueError("工具工作目录与会话不符。")
        messages = convert_to_llm(_recover(manager.messages()))
        super().reset()
        self.manager = manager
        self.state.messages = [m for m in messages if not isinstance(m, SystemMessage)]

    def reset(self) -> None:
        """在原工作区创建空会话，保留旧文件。运行时拒绝重置。"""
        self.restore(type(self.manager)(self.manager.cwd, self.manager.directory))

    async def _emit(self, event: Event) -> None:
        if event.type == "agent_start":
            model, _ = self.manager.settings()
            if model != (self.service, self.model):
                self.manager.append("model_change", provider=self.service, modelId=self.model)
            if not model:
                self.manager.append("thinking_level_change", thinkingLevel="off")
        await super()._emit(event)

    async def _run(self, *, resume: bool = False) -> str:
        try:
            return await super()._run(resume=resume)
        finally:
            # 就地同步 S05 的便捷视图，实际请求始终从管理器构造。
            self.state.messages[:] = [
                m
                for m in convert_to_llm(_recover(self.manager.messages()))
                if not isinstance(m, SystemMessage)
            ]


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
    prompt = Prompt({"preamble": "用中文回答。"}, [])
    interrupted = AgentSession(Scripted(), tools, manager, prompt, executor=executor)
    interrupted.subscribe(console)
    try:
        await interrupted.prompt(PROMPT)
    except RuntimeError as error:
        print("模拟首次请求中断", error)
    print("中断后的文件", manager.file)
    reopened = SessionManager.open(manager.file) if manager.file else manager
    print("恢复时的末条消息", reopened.messages()[-1]["role"])
    model = Scripted(
        [ToolCall("r", "read", {"path": "shipping.py"})], [Text("白鹭：恰好 100 时收 8 元。")]
    )
    resumed = AgentSession(model, tools, reopened, prompt, executor=executor)
    resumed.subscribe(console)
    await resumed.continue_()
    latest = SessionManager.open(manager.file) if manager.file else manager
    print("再次打开" if manager.file else "内存记录", [m["role"] for m in latest.messages()])


def main() -> None:
    """启动本章交互、单次请求、离线预览或实验。参数和运行错误以非零状态退出。"""
    run_lesson(9, PROMPT, demo, agent_type=AgentSession, manager_type=SessionManager)


if __name__ == "__main__":
    main()
