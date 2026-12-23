"""S15 · 组合已经学过的服务、工具、会话、扩展和终端，对外提供可嵌入的 Mini Pi。"""

import argparse
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext, redirect_stdout
from typing import BinaryIO

from mini_pi.ai import Text, ToolCall, ToolResult
from mini_pi.ai.streaming import StreamProvider, open_stream_provider
from mini_pi.core.replay import Scripted
from mini_pi.extensions import Extensions, load, review
from mini_pi.policies import configure, policies
from mini_pi.session.manager import SessionManager
from mini_pi.skills import App, assemble, model_config, options, run, workspace
from mini_pi.skills import install as install_skills
from s15_mini_pi.events import JsonLines
from s15_mini_pi.rpc import Rpc, prepare, run_prompt

PROMPT = (
    "先用 outline 定位 shipping.py 中的运费函数，再用 read 查看源码。"
    "需求为满 100 元免运费。用 write 新建 review.md 说明实际行为和修复建议，最后读回验证。"
    "如果只读或未授权，在回答中给出建议，不要重试写入。"
)


def cli_options(parser: argparse.ArgumentParser) -> None:
    """向 parser 注册运行模式、工具范围与上一章的运行时策略。"""
    configure(parser)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--mode",
        choices=("interactive", "print", "json", "rpc"),
        default="interactive",
        help="终端、最终文本、事件流或双向命令",
    )
    modes.add_argument(
        "-p", "--print", dest="mode", action="store_const", const="print", help="只打印最终回答"
    )
    parser.add_argument("--tools", help="只向模型提供选定工具，逗号分隔，如 read,outline")


def select_tools(pi: Extensions, selection: str | None) -> None:
    """在绑定前收窄 pi 的工具全集。未知或空名称、重复项均报错。"""
    if selection is None:
        return
    names = [name.strip() for name in selection.split(",")]
    if not all(names) or len(names) != len(set(names)):
        raise ValueError("工具名不能为空或重复。")
    if missing := set(names) - pi.available.keys():
        raise ValueError(f"未知工具 {', '.join(sorted(missing))}")
    pi.available = {name: pi.available[name] for name in names}


def compose(app: App) -> Extensions:
    """按依赖顺序装配资源、扩展、宿主工具限制和会话恢复，返回可检查的注册表。"""
    install_skills(app)
    pi = Extensions(app)
    review(pi)
    policies(pi)
    load(pi, app.args.extension)
    select_tools(pi, app.args.tools)
    pi.bind()
    return pi


@asynccontextmanager
async def create_mini_pi(
    args: argparse.Namespace,
    *,
    backend: StreamProvider | None = None,
    manager: SessionManager | None = None,
    wrap: Callable[[StreamProvider], StreamProvider] | None = None,
    on_bind: Callable[[Extensions], None] | None = None,
) -> AsyncIterator[App]:
    """由 args 构建应用。可注入借用的 backend、manager 与观测包装 wrap。

    on_bind 接收已绑定的扩展注册表。异常时释放应用与自建连接。"""
    args.interactive = getattr(args, "mode", "interactive") == "interactive"
    manager = manager or workspace(args)
    config = None if backend is not None else model_config(args, manager)
    if backend is None and config is None:
        backend = Scripted()  # 预览不会发请求，误调用应明确失败。
    connection = open_stream_provider(config) if config else nullcontext(backend)
    async with connection as provider:
        app = assemble(
            args,
            manager,
            wrap(provider) if wrap else provider,
            config,
            subscribe_console=args.interactive,
        )
        try:
            pi = compose(app)
            if on_bind:
                on_bind(pi)
            yield app
        finally:
            await app.close()


async def demo(args: argparse.Namespace) -> None:
    """在练习副本新建真实日志，关闭应用后按文件重新装配，验证路径、状态和工具证据。"""
    manager = workspace(args)
    folder = manager.cwd
    first = manager if args.no_session else SessionManager(folder, folder / "sessions")
    fixture = Scripted(
        [ToolCall("locate", "outline", {"path": "shipping.py"})],
        [ToolCall("evidence", "read", {"path": "shipping.py", "offset": 6})],
        [Text("已核对比较符。")],
    )
    async with create_mini_pi(args, backend=fixture, manager=first) as app:
        if not {"outline", "read"} <= app.agent.tools.keys():
            raise ValueError("本章回放需要 outline 和 read，请检查 --tools。")
        await app.handle("/focus", "边界值")
        await app.agent.prompt("定位并核对比较符。")
        print("会话记录", first.file or "仅内存")
    restored = SessionManager.open(first.file) if first.file else first
    follow_up = Scripted([Text("上次读取的是严格大于。")])
    async with create_mini_pi(args, backend=follow_up, manager=restored) as app:
        await app.handle("/focus", "")
        await app.agent.prompt("刚才的证据是什么？")
        history = follow_up.requests[0]
        evidence = [m.call_id for m in history if isinstance(m, ToolResult) and not m.is_error]
        if evidence != ["locate", "evidence"] or not any(
            getattr(m, "text", "") == "本次审查重点：边界值" for m in history
        ):
            raise RuntimeError("恢复时未找到预期的工具证据或审查重点。")
        print("恢复的回执 ID", evidence)
        print("两次装配共享同一日志", first.header["id"] == restored.header["id"])


def output_stream(args: argparse.Namespace) -> BinaryIO | None:
    """解析模式和管道输入，保留原始 stdout。参数冲突或空输入在打开模型前退出。"""
    if args.mode == "interactive":
        return None
    if args.show_context or args.events:
        raise SystemExit("预览和终端事件选项仅用于交互终端。")
    if args.mode == "rpc":
        if args.prompt is not None:
            raise SystemExit("RPC 只从 stdin 读取命令，请移除 --prompt 或位置参数。")
    elif args.prompt is None and not args.demo:
        if sys.stdin.isatty():
            raise SystemExit("请提供 --prompt 或通过管道输入问题。")
        args.prompt = sys.stdin.buffer.read().decode("utf-8").strip()
        if not args.prompt:
            raise SystemExit("管道输入不能为空。")
    return sys.stdout.buffer


async def serve(app: App, output: BinaryIO | None) -> None:
    """在已装配的 app 上选择一个前端。output 为原始标准输出，模型和协议错误向上传递。"""
    if output is None:
        await app.serve()
        return
    mode = app.args.mode
    if mode == "print":
        text = await prepare(app, app.args.prompt or "请检查 shipping.py。")
        if text is not None:
            answer = await app.agent.prompt(text)
            output.write((answer + "\n").encode("utf-8"))
            output.flush()
        return

    lines = JsonLines(app, output)
    remove = app.agent.subscribe(lines.observe)
    try:
        if mode == "rpc":
            await Rpc(app, lines).serve(sys.stdin.buffer)
        else:
            lines.send(app.agent.manager.header)
            text = await prepare(app, app.args.prompt or "请检查 shipping.py。")
            if text is not None:
                await run_prompt(app, text, lines)
    finally:
        remove()


def main() -> None:
    """启动 Mini Pi。默认保留交互、单次提问和恢复实验，机器模式独占标准输出。"""
    args = options(PROMPT, cli_options)
    output = output_stream(args)

    async def start() -> None:
        if args.demo and output is None:
            await demo(args)
            return
        backend = None
        if args.demo:
            backend = Scripted(
                [ToolCall("check", "read", {"path": "shipping.py", "offset": 6})],
                [Text("离线回放结束。")],
            )
        async with create_mini_pi(args, backend=backend) as app:
            await serve(app, output)

    # 只在独立 CLI 的生命周期内重定向，包括扩展加载、命令和退出时的普通 print。
    with redirect_stdout(sys.stderr) if output is not None else nullcontext():
        run(start)


if __name__ == "__main__":
    main()
