"""S13 · 以同一套注册接口连接工具、命令、请求变换和会话状态。"""

import argparse
import ast
import inspect
import re
import runpy
from collections import defaultdict
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path

from mini_pi.ai import Text, ToolCall, ToolResult
from mini_pi.core.events import Event
from mini_pi.core.replay import Scripted
from mini_pi.session.context import AgentMessage
from mini_pi.skills import App, launch
from mini_pi.skills import install as install_skills
from mini_pi.text_files import checked_path
from mini_pi.tools import Tool

PROMPT = "请用 outline 获取 shipping.py 中的顶层定义，再用 read 核实运费函数的比较条件。"
BUILTINS = {
    "status",
    "abort",
    "reset",
    "continue",
    "steer",
    "follow",
    "exit",
    "session",
    "tree",
    "label",
    "fork",
    "fork-at",
    "clone",
    "compact",
    "summarize",
    "tokens",
}
HOOKS = {
    "session_start",
    "agent_start",
    "agent_end",
    "turn_start",
    "turn_end",
    "message_start",
    "message_end",
    "message_update",
    "tool_call",
    "tool_result",
    "tool_execution_start",
    "tool_execution_update",
    "tool_execution_end",
    "context",
    "context_with_system",
}


async def _resolve(value):
    return await value if inspect.isawaitable(value) else value


class Extensions:
    """单会话的扩展注册表。先注册，再绑定到 S07 执行器和 S11 会话。"""

    def __init__(self, app: App) -> None:
        """保存 app 和注册时的完整工具集合。只读标记约束本章工具分发。"""
        self.app = app
        self.available = dict(app.agent.tools)
        self.readable = {"read", "search", "bash"}
        self.handlers = defaultdict(list)
        self.bound = False

    def on(self, name: str, handler: Callable) -> None:
        """按顺序注册 name 的回调。会话恢复是同步操作，其他事件允许异步回调。"""
        if name not in HOOKS or not callable(handler):
            raise ValueError(f"无效的事件或处理函数 {name}")
        if name == "session_start" and inspect.iscoroutinefunction(handler):
            raise ValueError("本教程的 session_start 需要同步处理。")
        self.handlers[name].append(handler)

    def register_tool(self, name: str, tool: Tool, *, read_only: bool = False) -> None:
        """注册本地 tool。read_only 由可信作者声明，名称冲突或过晚注册会报错。"""
        if self.bound or name in self.available or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise ValueError(f"无法注册工具 {name}")
        self.available[name] = tool
        if read_only:
            self.readable.add(name)

    def register_command(self, name: str, handler: Callable, *, busy: bool = False) -> None:
        """注册本地斜线命令，handler 接收参数字符串。默认在运行时拒绝，重名报错。"""
        key = "/" + name
        if (
            name in BUILTINS
            or key in self.app.commands
            or not re.fullmatch("[a-z][a-z0-9-]*", name)
        ):
            raise ValueError(f"命令冲突或格式错误 {key}")

        async def command(arg: str) -> None:
            if self.app.agent.state.running and not busy:
                raise ValueError("请等到空闲再使用此命令。")
            await _resolve(handler(arg.strip()))

        self.app.commands[key] = command

    def save(self, key: str, value: object) -> None:
        """将可序列化的 value 写为 custom 条目，不投影成模型消息。写入失败向上传递。"""
        self.app.agent.manager.append("custom", customType=key, data=value)

    def state(self, key: str, default=None):
        """只查活动分支，返回 key 最近一次写入的副本或 default。"""
        for entry in reversed(self.app.agent.manager.branch_path()):
            if entry["type"] == "custom" and entry["customType"] == key:
                return deepcopy(entry["data"])
        return deepcopy(default)

    def activate(self, names: list[str]) -> None:
        """按 names 切换活动工具并刷新模型指令。只允许在空闲期选择已注册项。"""
        if self.app.agent.state.running or set(names) - self.available.keys():
            raise ValueError("运行中或存在未注册的工具。")
        self.app.agent.tools = {n: self.available[n] for n in names}
        self.app.refresh()

    async def context(self, messages: list[AgentMessage]) -> list[AgentMessage]:
        """先转换对话，再转换含系统状态的请求副本。失败时阻止这次发送。"""
        system = [m for m in messages if m["role"] == "system"]
        visible = [m for m in messages if m["role"] != "system"]
        for handler in tuple(self.handlers["context"]):
            changed = await _resolve(handler(visible))
            if changed is not None:
                visible = changed
            if any(m["role"] == "system" for m in visible):
                raise ValueError("context 不能写系统消息。")
        # S08 的系统状态按出现顺序合并，保留补丁次序即可。
        current = [*system, *visible]
        for handler in tuple(self.handlers["context_with_system"]):
            changed = await _resolve(handler(current))
            if changed is not None:
                current = changed
        return current

    async def observe(self, event: Event) -> None:
        """转发循环通知。观察者的返回值不改变操作，异常沿用 Agent 的日志策略。"""
        for handler in tuple(self.handlers[event.type]):
            await _resolve(handler(event))

    def restore(self) -> None:
        """切换路径或重置后按统一顺序恢复扩展，错误向上传递。"""
        self.activate(list(self.available))
        for handler in tuple(self.handlers["session_start"]):
            handler(self.app.agent.manager)

    def bind(self) -> None:
        """绑定一次。先检查原有宿主策略，再逐项等待扩展，拒绝立即生效。"""
        if self.bound:
            raise ValueError("不能重复绑定同一组扩展。")
        agent = self.app.agent
        executor = agent.executor
        before, after = executor.before, executor.after

        async def guard(call: ToolCall) -> str | None:
            if before and (reason := await _resolve(before(call))):
                return reason
            if self.app.args.read_only and call.name not in self.readable:
                return "只读模式禁止该工具。"
            for handler in tuple(self.handlers["tool_call"]):
                # 后续操作必须与已校验的实参相同。
                reason = await _resolve(handler(deepcopy(call)))
                if reason:
                    return str(reason)
            return None

        async def amend(call: ToolCall, result: ToolResult) -> ToolResult:
            if after:
                result = await _resolve(after(call, result))
            for handler in tuple(self.handlers["tool_result"]):
                changed = await _resolve(handler(deepcopy(call), result))
                if changed is not None:
                    if not isinstance(changed, ToolResult) or changed.call_id != call.id:
                        raise ValueError("扩展返回了不匹配的回执。")
                    result = changed
            return result

        executor.before, executor.after = guard, amend
        agent.transform = self.context
        agent.subscribe(self.observe)
        agent.on_restore = self.restore
        self.bound = True
        self.restore()


def review(pi: Extensions) -> None:
    """用 pi 注册 AST 大纲工具和可跨会话恢复的审查重点，不执行被审查文件。"""

    def outline(path: str) -> str:
        target = checked_path(pi.app.agent.manager.cwd, path)
        if target.suffix != ".py":
            raise ValueError("outline 只接受 Python 源码。")
        with target.open("rb") as source:
            data = source.read(65537)
        if len(data) > 65536:
            raise ValueError("大纲实验限 64 KiB 源码。")
        try:
            tree = ast.parse(data.decode("utf-8-sig"))
        except (SyntaxError, RecursionError) as exc:
            raise ValueError("无法解析 Python 源码。") from exc
        rows = [
            f"{node.lineno} {node.name}"
            for node in tree.body
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        ]
        return "\n".join(rows) or "没有顶层函数或类。"

    def focus(arg: str) -> None:
        if arg:
            pi.save("review.focus", "" if arg == "-" else arg)
        print("审查重点", pi.state("review.focus") or "未设置")

    def inject(messages: list[AgentMessage]) -> None:
        if text := pi.state("review.focus"):
            messages.insert(0, {"role": "custom", "content": f"本次审查重点：{text}"})

    def source(call: ToolCall, result: ToolResult) -> ToolResult | None:
        if call.name == "outline" and not result.is_error:
            return ToolResult(call.id, f"{call.arguments['path']}\n{result.text}")
        return None

    pi.register_tool(
        "outline",
        Tool("列出 Python 顶层函数和类的行号", {"path": "顶层 .py 文件名"}, outline),
        read_only=True,
    )
    pi.register_command("focus", focus)
    pi.on("context", inject)
    pi.on("tool_result", source)


def load(pi: Extensions, paths: list[Path]) -> None:
    """依次执行显式指定且可信的 Python 文件的 register(pi)。失败时停止启动。"""
    for path in paths:
        file = path.expanduser().resolve()
        if not file.is_file() or file.suffix != ".py":
            raise ValueError(f"无效的扩展路径 {file}")
        print("加载本地扩展", file)
        register = runpy.run_path(str(file)).get("register")
        if not callable(register) or inspect.iscoroutinefunction(register):
            raise ValueError("扩展需提供同步 register(pi) 函数。")
        register(pi)


def add_options(parser: argparse.ArgumentParser) -> None:
    """增加显式可信扩展文件参数，不自动执行当前项目中的 Python。"""
    parser.add_argument(
        "--extension",
        type=Path,
        action="append",
        default=[],
        help="运行可信的本地 Python 扩展，可重复。预览时也会加载。",
    )


def install(app: App) -> Extensions:
    """在 S12 的资源上装载示例与用户扩展并绑定，返回注册表。"""
    install_skills(app)
    pi = Extensions(app)
    review(pi)
    load(pi, app.args.extension)
    pi.bind()
    return pi


def replay() -> Scripted:
    """只预设工具请求与最后回答，大纲由工具真实解析。"""
    return Scripted(
        [ToolCall("ast", "outline", {"path": "shipping.py"})], [Text("已定位定义。")]
    )


async def demo(app: App) -> None:
    """对照原始日志与经过 context 改写的请求，检查结果钩子保留调用 ID。"""
    await app.handle("/focus", "检查临界值")
    await app.agent.prompt(PROMPT)
    request = app.agent.backend.requests[-1]
    print("请求含重点", request[1].text)
    print(
        "原始用户消息",
        [m["content"] for m in app.agent.manager.messages() if m["role"] == "user"],
    )
    print("工具回执", request[-1].call_id, request[-1].text)


def main() -> None:
    """启动扩展章节，错误由命令行入口报告。"""
    launch(PROMPT, install, replay, demo, add_options)


if __name__ == "__main__":
    main()
