"""在 S11 的终端上增加输入展开、可安装命令和可复用的会话构造步骤。"""

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

from mini_pi.ai import ToolSpec
from mini_pi.ai.streaming import StreamProvider, open_stream_provider
from mini_pi.config import ENDPOINTS, Settings, settings
from mini_pi.core.console import Console, interactive
from mini_pi.core.workspace_tools import setup
from mini_pi.options import parse_args
from mini_pi.session.agent_session import AgentSession
from mini_pi.session.cli import _options, _session, command
from mini_pi.session.compaction import Budget
from mini_pi.session.context import Prompt, convert_to_llm, resolve_transcript
from mini_pi.session.manager import SessionManager
from mini_pi.tools import build_tools
from mini_pi.workspace import new_workspace

type Command = Callable[[str], Awaitable[None]]
type Options = Callable[[argparse.ArgumentParser], None]


@dataclass
class App:
    """一次启动持有的终端、选项和会话。模型与工具由调用者注入。"""

    agent: AgentSession
    args: argparse.Namespace
    config: Settings | None
    console: Console
    sections: dict[str, str] = field(default_factory=dict)
    commands: dict[str, Command] = field(default_factory=dict)
    expand: Callable[[str], str] = str
    on_exit: Callable[[], None] | None = None

    reserved: set[str] = field(default_factory=set)
    process_input: Callable[[str], Awaitable[str | None]] | None = None
    on_shutdown: Callable[[], Awaitable[None]] | None = None

    def is_command(self, text: str) -> bool:
        """判断 text 是否指向现有命令，防止输入展开覆盖命令。"""
        name = text.partition(" ")[0]
        return name in self.commands or name in self.reserved

    async def prepare_input(self, text: str) -> str | None:
        """处理用户输入再展开技能与模板。已被消费时返回 None，转换异常向上传递。"""
        if self.is_command(text):
            return text
        if self.process_input:
            text = await self.process_input(text)
            if text is None:
                return None
        return self.expand(text)

    async def close(self) -> None:
        """先结束审批和进行中的任务，再通知资源持有者释放订阅。重复关闭无副作用。"""
        if self.on_exit:
            self.on_exit()
            self.on_exit = None
        if self.agent.state.running:
            self.agent.abort()
            await self.agent.wait_for_idle()
        if self.on_shutdown:
            shutdown, self.on_shutdown = self.on_shutdown, None
            await shutdown()

    def refresh(self) -> None:
        """按当前活动工具重建系统分节。读取失败时向上传递文件异常。"""
        args = self.args
        specs = self.specs()
        prompt = Prompt.build(
            self.agent.manager.cwd,
            args.agent_dir.expanduser(),
            specs,
            model=self.agent.model,
            custom=args.system_prompt,
            append=args.append_system_prompt,
            force=args.force_system_prompt,
            context_files=not args.no_context_files,
            trusted=args.trust_project,
        )
        if prompt.forced is None:
            prompt.sections.update(self.sections)
            # 课程的 bash 不支持任意文件读取，没有 read 时不能引导模型加载技能。
            if "read" not in self.agent.tools:
                prompt.sections.pop("skills", None)
        self.agent.instructions = prompt

    def specs(self) -> list[ToolSpec]:
        """返回活动工具的公开声明，不包含执行函数。"""
        return [ToolSpec(n, t.description, t.parameters()) for n, t in self.agent.tools.items()]

    async def handle(self, name: str, arg: str) -> bool:
        """处理注册命令或 S11 命令，未知时返回 False。运行中只允许明确支持的命令。"""
        if name in self.commands:
            await self.commands[name](arg)
            return True
        return await command(self.agent, 11, name, arg)

    async def serve(self) -> None:
        """执行预览、一次请求或交互。调用前应完成资源装配，模型异常向上传递。"""
        m = self.agent.manager
        print("工作目录", m.cwd, "· 工具", ", ".join(self.agent.tools))
        print("会话", m.file or "仅内存")
        for path in self.agent.instructions.sources:
            print("指令来源", path)
        if self.args.show_context:
            for message in resolve_transcript(
                convert_to_llm([self.agent.instructions.state(self.specs())])
            ).messages:
                print(message.text)
            return
        print("模型", self.agent.model, self.agent.service, self.agent.api)
        if self.args.prompt is not None:
            if self.args.example:
                print("章节任务", self.args.prompt)
            text = await self.prepare_input(self.args.prompt)
            if text is not None:
                await self.agent.prompt(text)
            return
        print("会话 /session /tree /label /fork /fork-at /clone /tokens /compact /summarize")
        print("资源 /skill:名称 参数", *self.commands)
        await interactive(
            self.agent,
            queues=True,
            handler=self.handle,
            expand=self.prepare_input,
            on_exit=self.on_exit,
        )


def options(example: str, extra: Options | None = None) -> argparse.Namespace:
    """保留 S11 的参数和示例目录约定，追加技能与 extra 选项，非法组合直接退出。"""

    def add(parser: argparse.ArgumentParser) -> None:
        _options(parser, 11)
        parser.add_argument(
            "--skill", type=Path, action="append", default=[], help="可信技能目录或文件，可重复"
        )
        parser.add_argument(
            "--no-skills", action="store_true", help="跳过默认目录和样例，保留显式 --skill"
        )
        if extra:
            extra(parser)

    args = parse_args(example, streaming=True, engine=True, configure=add)
    if args.demo and (
        args.show_context or args.session or args.recent or args.skill or args.prompt_template
    ):
        raise SystemExit("离线实验使用固定的技能资源和独立会话。")
    if args.show_context and args.prompt is not None:
        raise SystemExit("--show-context 与 --prompt 不能同时使用。")
    return args


def workspace(args: argparse.Namespace) -> SessionManager:
    """选择新建或恢复的日志。离线实验只使用独立副本，跳过真实用户指令。"""
    if args.demo:
        cwd = new_workspace()
        args.agent_dir, args.no_context_files, args.trust_project = cwd / ".agent", True, False
        return SessionManager(cwd)
    return _session(args)


def model_config(args: argparse.Namespace, manager: SessionManager) -> Settings | None:
    """优先用显式配置，否则恢复会话的模型。预览与实验无需密钥。"""
    if args.demo or args.show_context:
        return None
    stored, _ = manager.settings()
    if stored and stored[0] in ENDPOINTS and stored[1] and not args.provider and not args.model:
        return settings(*stored, protocol=args.protocol)
    return settings(args.provider, args.model, args.protocol)


def assemble(
    args: argparse.Namespace,
    manager: SessionManager,
    backend: StreamProvider,
    config: Settings | None,
    *,
    subscribe_console: bool = True,
) -> App:
    """装配会话与执行器。subscribe_console 控制终端订阅，配置错误向上传递。"""
    tools = build_tools(manager.cwd)
    executor = setup(tools, args)
    budget = Budget(
        args.context_window,
        args.reserve_tokens,
        args.keep_recent_tokens,
        not args.no_auto_compact,
    )
    session_type = getattr(args, "session_type", AgentSession)
    agent = session_type(
        backend,
        tools,
        manager,
        Prompt({}, []),
        executor=executor,
        budget=budget,
        model=config.model if config else args.model or "LLM",
        service=config.provider if config else "offline",
        api=config.protocol if config else "chat",
    )
    console = Console(args.events)
    if subscribe_console:
        agent.subscribe(console)
    return App(agent, args, config, console)


def run(main: Callable[[], Awaitable[None]]) -> None:
    """在终端运行异步 main，取消和已知错误以非零状态退出。"""
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as exc:
        raise SystemExit(str(exc)) from None


def launch(
    example: str,
    install: Callable[[App], object],
    replay: Callable[[], StreamProvider],
    demo: Callable[[App], Awaitable[None]],
    extra: Options | None = None,
) -> None:
    """装配本章资源，按命令行选择 demo 或真实任务。预览不会访问服务。"""
    args = options(example, extra)

    async def main() -> None:
        manager = workspace(args)
        config = model_config(args, manager)
        async with open_stream_provider(config) if config else nullcontext(replay()) as backend:
            app = assemble(args, manager, backend, config)
            try:
                install(app)
                app.refresh()
                if args.demo:
                    await demo(app)
                else:
                    await app.serve()
            finally:
                await app.close()

    run(main)
