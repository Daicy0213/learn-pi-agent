"""S13 · 以同一套注册接口连接工具、命令、请求变换和会话状态。"""

import argparse
import ast
import inspect
import logging
import re
import runpy
from collections import defaultdict
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path

from mini_pi.ai import Text, ToolCall, ToolResult
from mini_pi.core.events import Event
from mini_pi.core.executor import Block, Outcome
from mini_pi.core.replay import Scripted
from mini_pi.session.context import AgentMessage, system_state
from mini_pi.skills import App, launch
from mini_pi.skills import install as install_skills
from mini_pi.text_files import checked_path
from mini_pi.tools import Tool
from s13_extension_system.events import EventBus, subscribe
from s13_extension_system.session import ExtensionSession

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
    "session_shutdown",
    "session_before_tree",
    "session_tree",
    "input",
    "before_agent_start",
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
        self.events = EventBus()
        self.handlers = defaultdict(list)
        self._unsubscribe = None
        self._override: str | None = None
        self.bound = False

    def on(self, name: str, handler: Callable) -> Callable[[], None]:
        """注册后返回退订函数。无效的名称、回调或异步恢复逻辑会报错。"""
        if name not in HOOKS or not callable(handler):
            raise ValueError(f"无效的事件或处理函数 {name}")
        if name == "session_start" and inspect.iscoroutinefunction(handler):
            raise ValueError("本教程的 session_start 需要同步处理。")
        return subscribe(self.handlers[name], handler)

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

    async def input(self, text: str) -> str | None:
        """在技能和模板展开前依次处理输入。handled 消费输入，非法动作会报错。"""
        for handler in tuple(self.handlers["input"]):
            result = await _resolve(handler(text))
            if result is not None and not isinstance(result, dict):
                raise ValueError("input 的处理结果需要包含 action 字段。")
            if result is None or result.get("action") == "continue":
                continue
            if result.get("action") == "handled":
                return None
            if result.get("action") != "transform" or not isinstance(result.get("text"), str):
                raise ValueError("input 需要 continue、handled 或带 text 的 transform。")
            text = result["text"]
        return text

    async def before_agent_start(self, text: str) -> list[AgentMessage]:
        """收集本次提问的自定义消息与临时指令。错误的消息结构会阻止启动。"""
        notes = []
        self._override = None
        for handler in tuple(self.handlers["before_agent_start"]):
            result = await _resolve(handler(text))
            if result is None:
                continue
            if not isinstance(result, dict):
                raise ValueError("before_agent_start 的处理结果需要是字典。")
            if "message" in result:
                note = deepcopy(result["message"])
                if (
                    not isinstance(note, dict)
                    or not isinstance(note.get("customType"), str)
                    or not isinstance(note.get("content"), (str, list))
                ):
                    raise ValueError("附加消息需要 customType 和 content。")
                notes.append({**note, "role": "custom"})
            if "systemPrompt" in result:
                if not isinstance(result["systemPrompt"], str):
                    raise ValueError("systemPrompt 应为字符串。")
                self._override = result["systemPrompt"]
        return notes

    async def context(self, messages: list[AgentMessage]) -> list[AgentMessage]:
        """两阶段处理请求副本。普通回调不能注入系统消息，结构变化时回放一次系统状态。"""
        current = deepcopy(messages)
        for handler in tuple(self.handlers["context"]):
            visible = [m for m in current if m["role"] != "system"]
            original = visible.copy()
            changed = await _resolve(handler(visible))
            returned = visible if changed is None else changed
            if any(m["role"] == "system" for m in returned):
                raise ValueError("context 不能写系统消息。")
            # 对象内容原地变化时，current 已能看到修改。只有结构变化才需要重建头部。
            if len(original) == len(returned) and all(
                a is b for a, b in zip(original, returned, strict=True)
            ):
                continue
            head = system_state(current)
            current = [head, *returned] if head else list(returned)

        for handler in tuple(self.handlers["context_with_system"]):
            leading = bool(current and current[0]["role"] == "system")
            changed = await _resolve(handler(current))
            if changed is not None:
                current = changed
            if leading and (not current or current[0]["role"] != "system"):
                logging.getLogger(__name__).warning("context_with_system 移除了初始系统消息。")
        if self._override is not None:
            head = system_state(current) or {}
            current = [
                {
                    "role": "system",
                    "content": self._override,
                    "toolsAdded": head.get("toolsAdded", []),
                },
                *(m for m in current if m["role"] != "system"),
            ]
        return current

    async def _notify(self, name: str, value: object) -> None:
        for handler in tuple(self.handlers[name]):
            try:
                await _resolve(handler(value))
            except Exception:
                logging.getLogger(__name__).exception("扩展通知异常 · %s", name)

    async def observe(self, event: Event) -> None:
        """转发循环通知。隔离观察者异常，运行结束后清理临时覆盖。"""
        try:
            await self._notify(event.type, event)
        finally:
            if event.type == "agent_end":
                self._override = None

    async def shutdown(self) -> None:
        """通知扩展，解除 Agent 监听并等待已发送的频道通知完成。"""
        if self._unsubscribe is None:
            return
        self._unsubscribe()
        self._unsubscribe = None
        try:
            await self._notify("session_shutdown", self.app.agent.manager)
        finally:
            await self.events.close()
            self.handlers.clear()

    async def before_tree(self, key: str) -> bool:
        """依次向处理器提交目标 key。首个取消即阻止切换，检查异常向上传递。"""
        for handler in tuple(self.handlers["session_before_tree"]):
            result = await _resolve(handler(key))
            if result and result.get("cancel"):
                return False
        return True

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

        async def guard(call: ToolCall) -> str | Block | None:
            if before and (reason := await _resolve(before(call))):
                return reason
            if self.app.args.read_only and call.name not in self.readable:
                return "只读模式禁止该工具。"
            for handler in tuple(self.handlers["tool_call"]):
                # 后续操作必须与已校验的实参相同。
                reason = await _resolve(handler(deepcopy(call)))
                if isinstance(reason, dict):
                    if not isinstance(reason.get("block"), bool):
                        raise ValueError("tool_call 的 block 必须是布尔值。")
                    if not reason["block"]:
                        continue
                    return str(reason.get("reason") or "扩展拒绝了调用。")
                if reason:
                    return reason if isinstance(reason, Block) else str(reason)
            return None

        async def amend(call: ToolCall, result: ToolResult) -> ToolResult | Outcome:
            # S07 的宿主可能同时建议停止回访。扩展只改回执，保留宿主的停止决定。
            previous = await _resolve(after(call, result)) if after else result
            result = previous.result if isinstance(previous, Outcome) else previous
            if not isinstance(result, ToolResult) or result.call_id != call.id:
                raise ValueError("宿主返回了不匹配的回执。")
            for handler in tuple(self.handlers["tool_result"]):
                changed = await _resolve(handler(deepcopy(call), result))
                if changed is not None:
                    if not isinstance(changed, ToolResult) or changed.call_id != call.id:
                        raise ValueError("扩展返回了不匹配的回执。")
                    result = changed
            return (
                Outcome(result, previous.terminate) if isinstance(previous, Outcome) else result
            )

        executor.before, executor.after = guard, amend
        agent.transform = self.context
        self._unsubscribe = agent.subscribe(self.observe)
        self.app.on_shutdown = self.shutdown
        self.app.process_input = self.input
        agent.prepare_prompt = self.before_agent_start
        agent.before_tree = self.before_tree
        agent.after_tree = lambda change: self._notify("session_tree", change)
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
            pi.events.emit("review:outline", {"id": call.id, "path": call.arguments["path"]})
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
    # 只有选择了本章装配入口才使用带扩展生命周期的会话。
    parser.set_defaults(session_type=ExtensionSession)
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
    if app.args.demo:
        pi.events.on("review:outline", lambda data: print("频道通知", data))
        pi.on("session_shutdown", lambda _: print("会话结束，解除订阅"))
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
