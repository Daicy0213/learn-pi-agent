"""S14 · 组合权限确认、可恢复的计划模式和独立的子任务工具。"""

import argparse
import asyncio
import re
from dataclasses import asdict, dataclass, field, replace

from mini_pi.ai import AssistantMessage, Text, ToolCall
from mini_pi.core.events import Event
from mini_pi.core.replay import Scripted
from mini_pi.extensions import Extensions, add_options, load, review
from mini_pi.skills import App, launch
from mini_pi.skills import install as install_skills
from s14_building_extensions.subagent import register as subagents

PROMPT = (
    "调用 subagent，使用单个 agent=scout 和 task=读取 shipping.py 检查 100 元时的运费。"
    "根据返回的证据给出两步验证计划。使用 1. 和 2. 编号，不修改文件。"
)


class PermissionGate:
    """终端只保留一项待审批请求。权限与这一次调用绑定，拒绝、超时和退出不会放行。"""

    def __init__(self, pi: Extensions) -> None:
        """向 pi 安装执行前钩子和两个在运行中可用的命令。"""
        args = pi.app.args
        self.interactive = (
            args.prompt is None and not args.demo and getattr(args, "interactive", True)
        )
        self.pending: asyncio.Future[bool] | None = None
        self.number = 0
        pi.on("tool_call", self.check)
        pi.register_command("approve", lambda token: self.decide(token, True), busy=True)
        pi.register_command("deny", lambda token: self.decide(token, False), busy=True)
        pi.app.on_exit = self.close

    async def check(self, call: ToolCall) -> str | None:
        """等待用户批准本次 write 或 edit，拒绝时返回原因，其他工具继续。"""
        if call.name not in {"write", "edit"}:
            return None
        if not self.interactive:
            return "权限扩展拒绝写入：无交互确认渠道。"
        if self.pending is not None:
            return "上一项审批尚未结束。"
        self.number += 1
        self.pending = asyncio.get_running_loop().create_future()
        print(f"请求 {self.number} · {call.name} {call.arguments!r}", flush=True)
        print(f"仅本次有效，输入 /approve {self.number} 或 /deny {self.number}", flush=True)
        try:
            async with asyncio.timeout(60):
                approved = await self.pending
            return None if approved else "用户未批准本次写入。"
        except TimeoutError:
            return "审批超时，已拒绝。"
        finally:
            self.pending = None

    def decide(self, token: str, approved: bool) -> None:
        """只接纳当前编号 token 的首次决定，过期或不匹配的决定抛出 ValueError。"""
        if not self.pending or self.pending.done() or token != str(self.number):
            raise ValueError("没有对应的待审批调用。")
        self.pending.set_result(approved)

    def close(self) -> None:
        """终端退出时拒绝未完成的审批及当前运行随后的写入。"""
        self.interactive = False
        if self.pending and not self.pending.done():
            self.pending.set_result(False)


@dataclass
class Progress:
    """计划的阶段、每步原文与已完成的一基序号，均可存入会话。"""

    mode: str = "normal"
    steps: list[str] = field(default_factory=list)
    done: list[int] = field(default_factory=list)
    tools_before: list[str] | None = None


class Plan:
    """用注册表限制工具，用请求副本传递本轮指令，用活动分支恢复计划。"""

    def __init__(self, pi: Extensions) -> None:
        """向 pi 安装计划命令和生命周期回调。"""
        self.pi = pi
        self.progress = Progress()
        self.initial = True
        pi.on("session_start", self.restore)
        pi.on("before_agent_start", self.prepare)
        pi.on("context", self.context)
        pi.on("turn_end", self.track)
        pi.on("tool_call", self.guard)
        pi.on("agent_end", self.collect)
        pi.register_command("plan", self.switch)
        pi.register_command("todos", self.show)

    def restore(self, manager) -> None:
        """按 manager 的当前路径重建进度。--plan 仅在首次启动时覆盖恢复值。"""
        self.progress = Progress(**self.pi.state("plan", {}))
        if self.initial and self.pi.app.args.plan:
            if self.progress.tools_before is None:
                self.progress.tools_before = list(self.pi.app.agent.tools)
            self.progress.mode = "plan"
            if not self.pi.app.args.show_context:
                self.pi.save("plan", asdict(self.progress))
        self.initial = False
        self._activate()

    def _activate(self) -> None:
        # 恢复时只能收窄当前宿主授予的集合，不从旧会话重新授予能力。
        saved = self.progress.tools_before
        names = (
            list(self.pi.available)
            if saved is None
            else [n for n in saved if n in self.pi.available]
        )
        if self.progress.mode == "plan":
            names = [name for name in names if name in self.pi.readable]
        self.pi.activate(names)

    def switch(self, arg: str) -> None:
        """切换到 on、off 或 execute。没有编号步骤时不能进入执行阶段。"""
        if not arg:
            arg = "off" if self.progress.mode == "plan" else "on"
        if arg == "execute":
            if self.progress.mode != "plan" or not self.progress.steps:
                raise ValueError("请先在计划模式中生成编号步骤。")
            new = replace(self.progress, mode="execute", done=[])
        elif arg in {"on", "off"}:
            previous = (
                self.progress.tools_before
                if self.progress.mode == "plan"
                else list(self.pi.app.agent.tools)
            )
            new = Progress("plan" if arg == "on" else "normal", tools_before=previous)
        else:
            raise ValueError("可用 /plan on、/plan off 或 /plan execute")
        self.pi.save("plan", asdict(new))
        self.progress = new
        self._activate()
        self.show("")

    def guard(self, call: ToolCall) -> str | None:
        """计划期间再次检查工具名，防止其他扩展重新暴露写能力。"""
        if self.progress.mode == "plan" and call.name not in self.pi.readable:
            return "计划阶段只允许只读工具。"
        return None

    def prepare(self, text: str) -> dict | None:
        """为新任务 text 生成一条可审计的隐藏消息，普通模式不追加。"""
        p = self.progress
        if p.mode == "plan":
            kind = "plan-mode-context"
            note = "当前仅制定计划。只读调查，最后以 1. 开始逐行列出步骤，不要执行。"
        elif p.mode == "execute":
            kind = "plan-execution-context"
            note = "按已确认的计划执行。仅当有证据时标注 [DONE:n]，n 为完成的序号。\n"
            note += "\n".join(f"{i}. {s}" for i, s in enumerate(p.steps, 1) if i not in p.done)
        else:
            return None
        return {"message": {"customType": kind, "content": note, "display": False}}

    def context(self, messages: list[dict]) -> list[dict]:
        """仅保留本阶段最新提醒。历史记录不删除，包含相同文字的用户原文不受影响。"""
        active = {"plan": "plan-mode-context", "execute": "plan-execution-context"}
        keep = active.get(self.progress.mode)
        latest = next(
            (
                m
                for m in reversed(messages)
                if keep and m["role"] == "custom" and m.get("customType") == keep
            ),
            None,
        )
        return [
            m
            for m in messages
            if m is latest
            or m["role"] != "custom"
            or m.get("customType") not in active.values()
        ]

    def track(self, event: Event) -> None:
        """从成功轮次的助手消息提取完成标记，忽略重复或越界编号，写入异常向上传递。"""
        p = self.progress
        if (
            event.status != "ok"
            or p.mode != "execute"
            or not isinstance(event.message, AssistantMessage)
        ):
            return
        ids = {int(n) for n in re.findall(r"\[DONE:(\d{1,5})\]", event.message.text)}
        done = sorted(set(p.done) | {i for i in ids if 1 <= i <= len(p.steps)})
        if done != p.done:
            self._save(replace(p, done=done))

    def _save(self, new: Progress) -> None:
        self.pi.save("plan", asdict(new))
        self.progress = new
        self.show("")

    def collect(self, event: Event) -> None:
        """运行成功后从最后的助手回答生成计划，或结束全部步骤已完成的执行阶段。"""
        p = self.progress
        if event.status != "ok" or p.mode == "normal":
            return
        if p.mode == "execute":
            if p.steps and len(p.done) == len(p.steps):
                self._save(replace(p, mode="normal"))
            return
        answer = next(
            (m for m in reversed(event.messages) if isinstance(m, AssistantMessage)), None
        )
        if answer:
            steps = re.findall(r"^[ \t]*\d+[.)、][ \t]+(.+)$", answer.text, re.M)
            if steps:
                self._save(replace(p, steps=steps, done=[]))

    def show(self, arg: str) -> None:
        """打印当前阶段和待办列表。命令参数 arg 保留给统一的命令接口。"""
        p = self.progress
        print("阶段", p.mode, "· 完成", len(p.done), "/", len(p.steps))
        for i, step in enumerate(p.steps, 1):
            print("✓" if i in p.done else "○", i, step)


def configure(parser: argparse.ArgumentParser) -> None:
    """添加扩展、启动时计划模式和逐次写入确认开关。"""
    add_options(parser)
    parser.add_argument(
        "--permission-gate", action="store_true", help="逐次确认写入，无界面时拒绝"
    )
    parser.add_argument("--plan", action="store_true", help="在计划模式启动")


def policies(pi: Extensions) -> None:
    """安装计划、子任务和按需开启的确认策略。注册时尚未绑定执行器。"""
    subagents(pi)
    Plan(pi)
    if pi.app.args.permission_gate or pi.app.args.demo:
        PermissionGate(pi)


def install(app: App) -> Extensions:
    """组装上一章的资源和本章的策略，返回已绑定的扩展注册表。"""
    install_skills(app)
    pi = Extensions(app)
    review(pi)
    policies(pi)
    load(pi, app.args.extension)
    pi.bind()
    return pi


def replay() -> Scripted:
    """提供固定的委派、计划和写入尝试。子进程也使用离线模型。"""
    return Scripted(
        [ToolCall("child", "subagent", {"agent": "scout", "task": "检查 shipping.py"})],
        [Text("1. 核对比较条件\n2. 添加边界测试")],
        [ToolCall("note", "write", {"path": "note.md", "content": "待确认"})],
        [Text("写入被拒绝，未完成第二步。[DONE:1]")],
    )


async def demo(app: App) -> None:
    """先观察计划时的能力集合，再让同一会话在执行阶段遇到独立的权限检查。"""
    await app.handle("/plan", "on")
    print("计划工具", ", ".join(app.agent.tools))
    await app.agent.prompt(PROMPT)
    await app.handle("/plan", "execute")
    print("执行工具", ", ".join(app.agent.tools))
    await app.agent.prompt("按计划继续。")
    print("文件存在", (app.agent.manager.cwd / "note.md").exists())


def main() -> None:
    """启动策略实验或交互。错误由公共命令行入口报告。"""
    launch(PROMPT, install, replay, demo, configure)


if __name__ == "__main__":
    main()
