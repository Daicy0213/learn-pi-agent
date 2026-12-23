"""S15 · 组合已经学过的服务、工具、会话、扩展和终端，对外提供可嵌入的 Mini Pi。"""

import argparse
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext

from mini_pi.ai import Text, ToolCall, ToolResult
from mini_pi.ai.streaming import StreamProvider, open_stream_provider
from mini_pi.core.replay import Scripted
from mini_pi.extensions import Extensions, load, review
from mini_pi.policies import configure, policies
from mini_pi.session.manager import SessionManager
from mini_pi.skills import App, assemble, model_config, options, run, workspace
from mini_pi.skills import install as install_skills

PROMPT = (
    "先用 outline 定位 shipping.py 中的运费函数，再用 read 查看源码。"
    "需求为满 100 元免运费。用 write 新建 review.md 说明实际行为和修复建议，最后读回验证。"
    "如果只读或未授权，在回答中给出建议，不要重试写入。"
)


def cli_options(parser: argparse.ArgumentParser) -> None:
    """增加进程级工具白名单。与上一章的运行时策略一起生效。"""
    configure(parser)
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
    if "read" not in pi.available:
        pi.app.sections.pop("skills", None)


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
) -> AsyncIterator[App]:
    """由 args 构建应用。可注入借用的 backend、manager 与观测包装 wrap。异常时释放自建连接。"""
    manager = manager or workspace(args)
    config = None if backend is not None else model_config(args, manager)
    if backend is None and config is None:
        backend = Scripted()  # 预览不会发请求，误调用应明确失败。
    connection = open_stream_provider(config) if config else nullcontext(backend)
    async with connection as provider:
        app = assemble(args, manager, wrap(provider) if wrap else provider, config)
        compose(app)
        try:
            yield app
        finally:
            if app.on_exit:
                app.on_exit()
            if app.agent.state.running:
                app.agent.abort()
                await app.agent.wait_for_idle()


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


def main() -> None:
    """启动 mini-pi。默认交互，也可选择内置任务、预览或离线跨会话实验。"""
    args = options(PROMPT, cli_options)

    async def start() -> None:
        if args.demo:
            await demo(args)
            return
        async with create_mini_pi(args) as app:
            await app.serve()

    run(start)


if __name__ == "__main__":
    main()
