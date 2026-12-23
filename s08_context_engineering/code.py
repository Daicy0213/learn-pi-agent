"""S08 · 从 Agent 事件维护应用历史，在每次请求前才变换和编码。"""

from contextlib import aclosing
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from time import time_ns

from mini_pi.ai import AssistantMessage, Message, Text, ToolCall, ToolResult, ToolSpec
from mini_pi.ai.streaming import OutputStream, StreamProvider
from mini_pi.core.agent import Agent
from mini_pi.core.console import Console
from mini_pi.core.events import Event
from mini_pi.core.executor import ToolExecutor
from mini_pi.core.replay import Scripted
from mini_pi.session.cli import run_lesson
from mini_pi.tools import Tool, WorkspaceTools
from s08_context_engineering.messages import (
    AgentMessage,
    convert_message,
    convert_to_llm,
    record,
)
from s08_context_engineering.pipeline import Transform, prepare_request
from s08_context_engineering.resources import Prompt
from s08_context_engineering.system import resolve_transcript, system_patch, system_state
from s08_context_engineering.templates import discover_templates, expand_template

PROMPT = "请先读取 shipping.py，根据项目说明指出边界问题，并引用判断表达式。"


class ContextAgent(Agent):
    """沿用 S07 的循环。history 保存应用角色，state.messages 保留循环需要的会话视图。"""

    def __init__(
        self,
        provider: StreamProvider,
        tools: dict[str, Tool],
        prompt: Prompt,
        *,
        executor: ToolExecutor | None = None,
        transform: Transform | None = None,
        model: str = "offline",
        service: str = "scripted",
        api: str = "chat",
    ) -> None:
        """连接工具、系统指令、上下文变换及真实后端。配置错误由父类报告。"""
        self.backend = provider
        self.instructions = prompt
        self.transform = transform
        self.model, self.service, self.api = model, service, api
        self._committed: list[Message] = []
        self._history: list[AgentMessage] = []
        self._pending: dict[str, str] = {}
        self._completed: dict[str, ToolResult] = {}
        # 让循环在每次请求前经过本章的 stream，再转给实际模型。
        super().__init__(self, tools, executor=executor)

    @property
    def history(self) -> list[AgentMessage]:
        """返回已提交应用消息的独立快照，不包含流中的草稿。"""
        return deepcopy(self._history)

    def _append(self, message: AgentMessage) -> None:
        self._history.append(deepcopy(message))

    def add_context(self, message: AgentMessage) -> None:
        """空闲时加入辅助记录。对话和工具结果必须通过循环提交。"""
        self._require_idle()
        if message["role"] not in {"custom", "bashExecution"}:
            raise ValueError("只允许自定义消息或命令记录。")
        self._append(message)

    def reset(self) -> None:
        """清空本章的内存历史及运行视图，运行期间拒绝重置。"""
        super().reset()
        self._history.clear()

    async def _sync_system(self, turn: int) -> None:
        specs = [
            ToolSpec(name, t.description, t.parameters()) for name, t in self.tools.items()
        ]
        previous = system_state(self.history)
        current = self.instructions.state(specs)
        # 强制指令只作用于出站副本，不得永久覆盖会话里的基础正文。
        current["content"] = previous["content"] if previous else ""
        if self.instructions.forced is not None and previous:
            current["sections"] = previous.get("sections", {})
        if patch := system_patch(previous, current):
            patch["timestamp"] = time_ns() // 1_000_000
            message = convert_message(patch)
            await self._emit(Event("message_start", turn, message=message))
            await self._emit(Event("message_end", turn, message=message))

    def _commit(self, message: Message) -> None:
        name = self._pending.get(message.call_id, "") if isinstance(message, ToolResult) else ""
        self._append(
            record(
                message, provider=self.service, model=self.model, api=self.api, tool_name=name
            )
        )
        self._committed.append(message)
        if isinstance(message, AssistantMessage):
            self._pending = {c.id: c.name for c in message.tool_calls}
        if isinstance(message, ToolResult):
            self._pending.pop(message.call_id, None)
            self._completed.pop(message.call_id, None)

    async def _emit(self, event: Event) -> None:
        # 先提交完整消息再通知普通观察者。提交失败必须阻止后面的工具执行。
        if event.type == "agent_start":
            self._committed.clear()
        if event.type == "turn_start":
            await super()._emit(event)
            await self._sync_system(event.turn)
            return
        if event.type == "message_end" and event.message is not None:
            self._commit(event.message)
        elif event.type == "tool_execution_end" and isinstance(event.message, ToolResult):
            self._completed[event.message.call_id] = event.message
        elif event.type == "agent_end":
            try:
                for key in list(self._pending):
                    missing = ToolResult(key, "执行中断，结果未知。请核对工作区。", True)
                    self._commit(self._completed.get(key, missing))
            finally:
                self._pending.clear()
                self._completed.clear()
            event = replace(event, messages=tuple(self._committed))
            self._committed.clear()
        await super()._emit(event)

    def _request_history(self) -> list[AgentMessage]:
        return self.history

    async def stream(self, messages: list[Message], tools: list[ToolSpec]) -> OutputStream:
        """按应用历史构造本轮请求。循环视图只用于控制流程，变换与后端错误向上传递。"""
        visible = await prepare_request(
            self._request_history(), self.transform, force=self.instructions.forced
        )
        request = resolve_transcript(visible)
        async with aclosing(self.backend.stream(request.messages, request.tools)) as stream:
            async for item in stream:
                yield item


async def demo(
    cwd: Path, tools: WorkspaceTools, executor: ToolExecutor, console: Console
) -> None:
    """在独立的 cwd 使用真实工具、执行器与终端回放模型响应，读写或运行异常向上传递。"""
    (cwd / "AGENTS.md").write_text("结论必须引用原始判断表达式。", encoding="utf-8")
    specs = [ToolSpec(k, t.description, t.parameters()) for k, t in tools.items()]
    instructions = Prompt.build(cwd, cwd / ".agent", specs)
    print("项目指令来源", instructions.sources)

    snapshots = []

    def select(messages: list[AgentMessage]) -> list[AgentMessage]:
        # 只隐藏离线实验中的临时备注，保留完整工具对。
        selected = [m for m in messages if m.get("content") != "临时备注：明天开会"]
        snapshots.append(selected)
        return selected

    model = Scripted(
        [ToolCall("r", "read", {"path": "shipping.py"})],
        [Text("subtotal > 100 漏掉了恰好 100 的订单。")],
    )
    agent = ContextAgent(model, tools, instructions, transform=select, executor=executor)
    agent.subscribe(console)

    def observe(event: Event) -> None:
        if event.type == "tool_execution_end":
            # 在下一次请求准备时，这项变更将产生一条系统补丁。
            instructions.sections["addendum"] = "只引用已核实的比较表达式。"
        if event.type in {"message_update", "message_end"}:
            print("事件", event.type, "· 历史角色", [m["role"] for m in agent.history])

    agent.subscribe(observe)
    agent.add_context({"role": "custom", "content": "临时备注：明天开会", "display": False})
    templates = discover_templates(
        cwd, cwd, defaults=False, paths=[Path(__file__).resolve().parent / "examples"]
    )
    question = expand_template(templates, '/review shipping.py "免运费条件"')
    print("模板展开", question.strip())
    await agent.prompt(question)
    print("历史中的备注", agent.history[0]["content"])
    print("转换后", [type(m).__name__ for m in convert_to_llm(snapshots[-1])])
    print("第二轮系统更新", "只引用已核实" in model.requests[-1][0].text)
    print("最终请求", [type(m).__name__ for m in model.requests[-1]])
    print(
        "请求含临时备注", any("临时备注" in getattr(m, "text", "") for m in model.requests[-1])
    )


def main() -> None:
    """启动本章交互、单次请求、离线预览或实验。参数和运行错误以非零状态退出。"""
    run_lesson(8, PROMPT, demo, agent_type=ContextAgent)


if __name__ == "__main__":
    main()
