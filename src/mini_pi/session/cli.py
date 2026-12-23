"""第三阶段的共享入口，按章节逐步开放上下文、日志、导航和压缩命令。"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING

from mini_pi.ai import ToolSpec
from mini_pi.ai.streaming import open_stream_provider
from mini_pi.cli import parse_args
from mini_pi.config import ENDPOINTS, settings
from mini_pi.core.console import Console, interactive
from mini_pi.core.executor import ToolExecutor
from mini_pi.core.workspace_tools import setup
from mini_pi.session.context import Prompt, convert_to_llm, resolve_transcript
from s08_context_engineering.templates import discover_templates, expand_template

if TYPE_CHECKING:
    from mini_pi.session.agent_session import AgentSession
    from mini_pi.session.manager import SessionManager
from mini_pi.tools import WorkspaceTools, build_tools
from mini_pi.workspace import ROOT, new_workspace

type Demo = Callable[[Path, WorkspaceTools, ToolExecutor, Console], Awaitable[None]]
WORK = ROOT / ".work"


def _options(parser: argparse.ArgumentParser, stage: int) -> None:
    parser.add_argument("--agent-dir", type=Path, default=WORK / "agent", help="全局指令目录")
    parser.add_argument(
        "--no-context-files", action="store_true", help="不加载项目及全局上下文文件"
    )
    parser.add_argument(
        "--trust-project", action="store_true", help="允许项目 .pi/ 中的系统指令覆盖全局文件"
    )
    parser.add_argument("--system-prompt", help="替换基础系统指令")
    parser.add_argument("--append-system-prompt", help="附加系统指令")
    parser.add_argument("--force-system-prompt", help="完全替换系统文本")
    parser.add_argument(
        "--show-context", action="store_true", help="离线预览系统指令与工具名称后退出"
    )
    parser.add_argument(
        "--prompt-template",
        type=Path,
        action="append",
        default=[],
        help="显式加载 Markdown 模板文件或目录，可重复",
    )
    parser.add_argument("--no-prompt-templates", action="store_true", help="禁用默认模板目录")
    if stage >= 9:
        parser.add_argument(
            "--session-dir", type=Path, default=WORK / "sessions", help="会话目录"
        )
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--session", type=Path, help="打开可信的 JSONL 文件，恢复其工作区")
        group.add_argument(
            "--continue",
            dest="recent",
            action="store_true",
            help="恢复当前或指定工作区的最近会话",
        )
        group.add_argument("--no-session", action="store_true", help="仅在内存中记录")
    if stage >= 11:
        parser.add_argument(
            "--context-window", type=int, default=128000, help="本地估算使用的模型窗口"
        )
        parser.add_argument("--reserve-tokens", type=int, default=16384, help="预留输出空间")
        parser.add_argument(
            "--keep-recent-tokens", type=int, default=20000, help="切分时近期原文的目标大小"
        )
        parser.add_argument("--no-auto-compact", action="store_true", help="仅手动压缩")


def _session(args: argparse.Namespace, manager_type=None) -> SessionManager:
    if manager_type is None:
        from mini_pi.session.manager import SessionManager as manager_type
    if args.session:
        manager = manager_type.open(args.session.expanduser())
        if args.workspace and new_workspace(args.workspace) != manager.cwd:
            raise ValueError("会话中的工作区与 --workspace 不一致。")
        new_workspace(manager.cwd)
    else:
        directory = args.session_dir.expanduser()
        cwd = new_workspace(args.workspace)
        if not args.recent:
            return manager_type(cwd, None if args.no_session else directory)
        manager = manager_type.recent(cwd, directory)
    # 兼容在早期章节重开后续版本写出的日志。只有含摘要的文件才需要相应解码器。
    if any(e["type"] in {"branch_summary", "compaction"} for e in manager.entries):
        from s11_context_compaction.projection import SessionManager as ReplayManager

        if not isinstance(manager, ReplayManager):
            return ReplayManager.open(manager.file)
    return manager


def _tree(manager: SessionManager) -> None:
    active = {e["id"] for e in manager.branch_path()}
    for e in manager.entries:
        message = e.get("message", {})
        kind = message.get("role", e["type"])
        key = e["id"]
        marker = "当前" if key == manager.leaf_id else "路径" if key in active else "旁支"
        preview = str(message["content"])[:36] if kind == "user" else ""
        print(
            f"{marker}  {key}  父 {e['parentId'] or '根'}  {kind}  "
            f"{manager.labels.get(key, '')}  {preview}"
        )


async def command(agent: AgentSession, stage: int, name: str, arg: str) -> bool:
    """在空闲时处理当前 stage 允许的命令及参数，未知命令返回 False，非法操作抛出异常。"""
    if agent.state.running:
        raise RuntimeError("请先等待当前任务结束。")
    m = agent.manager
    draft = None
    key, _, value = arg.strip().partition(" ")
    if name == "/session":
        print("会话", m.file or "内存", "· 当前", m.leaf_id, "· 条目", len(m.entries))
        print("路径设置", m.settings(), "· 工作区", m.cwd)
    elif stage >= 10 and name == "/tree" and not arg:
        _tree(m)
    elif stage >= 10 and name == "/tree":
        draft = await agent.navigate(key)
    elif stage >= 10 and name == "/fork":
        new, draft = m.fork(key)
        agent.restore(new)
    elif stage >= 10 and name == "/fork-at":
        agent.restore(m.fork_at(key))
    elif stage >= 10 and name == "/clone":
        agent.restore(m.clone())
    elif stage >= 10 and name == "/label":
        m.label(key, value)
        return True
    elif stage >= 11 and name == "/summarize":
        draft = await agent.navigate(key, summarize=True, focus=value)
    elif stage >= 11 and name == "/compact":
        result = await agent.compact(arg)
        print("压缩点", result or "没有可压缩的前文。")
    elif stage >= 11 and name == "/tokens":
        from s11_context_compaction.compaction import measure

        cost = measure(m.branch_path())
        print(f"用量 {cost.usage} + 估算 {cost.trailing} = {cost.tokens} · {agent.budget}")
    else:
        return False
    if name in {"/tree", "/fork", "/fork-at", "/clone", "/summarize"}:
        print(
            "会话",
            agent.manager.file or "内存",
            "· 当前",
            agent.manager.leaf_id,
            "· 工作区保持不变",
        )
        if draft is not None:
            print("待修改（未发送）", draft)
    return True


def run_lesson(
    stage: int, example: str, demo: Demo, *, agent_type=None, manager_type=None
) -> None:
    """根据阶段、示例文本和离线实验启动 CLI。参数、工作区和模型错误使进程非零退出。"""
    # 保留已有的三参数入口。只导入选中章节的实现，避免 S08 加载会话层。
    if agent_type is None:
        if stage == 8:
            from s08_context_engineering.code import ContextAgent as agent_type
        elif stage == 9:
            from s09_session_persistence.code import AgentSession as agent_type
            from s09_session_persistence.code import SessionManager as manager_type
        elif stage == 10:
            from s10_session_tree.code import AgentSession as agent_type
            from s10_session_tree.code import SessionManager as manager_type
        else:
            from s11_context_compaction.code import AgentSession as agent_type
            from s11_context_compaction.code import SessionManager as manager_type
    args = parse_args(
        example, streaming=True, engine=True, configure=lambda p: _options(p, stage)
    )

    async def main() -> None:
        if args.demo and (
            args.show_context
            or args.prompt_template
            or getattr(args, "session", None)
            or getattr(args, "recent", False)
        ):
            raise ValueError("离线实验使用独立样例，不能同时恢复会话或预览指令。")
        if args.show_context and args.prompt:
            raise ValueError("--show-context 仅做预览，不能与 --prompt 一起使用。")
        manager = _session(args, manager_type) if stage >= 9 and not args.demo else None
        cwd = manager.cwd if manager else new_workspace(args.workspace)
        tools = build_tools(cwd)
        executor = setup(tools, args)
        console = Console(args.events)
        scope = (
            "直接操作原文件" if args.workspace or getattr(args, "session", None) else "独立副本"
        )
        print(f"工作目录 {cwd}（{scope}） · 工具 {', '.join(tools)}")
        if args.demo:
            options = {"persistent": False} if getattr(args, "no_session", False) else {}
            await demo(cwd, tools, executor, console, **options)
            return
        if manager:
            print("会话", manager.file or "仅内存", "· 首次对话时创建文件")
        budget = None
        if stage >= 11:
            from s11_context_compaction.compaction import Budget

            budget = Budget(
                args.context_window,
                args.reserve_tokens,
                args.keep_recent_tokens,
                not args.no_auto_compact,
            )
        if (
            manager
            and (stored := manager.settings()[0])
            and stored[0] in ENDPOINTS
            and stored[1]
            and not args.provider
            and not args.model
        ):
            args.provider, args.model = stored
        config = (
            None if args.show_context else settings(args.provider, args.model, args.protocol)
        )
        specs = [ToolSpec(name, t.description, t.parameters()) for name, t in tools.items()]
        prompt = Prompt.build(
            cwd,
            args.agent_dir.expanduser(),
            specs,
            model=config.model if config else args.model or "LLM",
            custom=args.system_prompt,
            append=args.append_system_prompt,
            force=args.force_system_prompt,
            context_files=not args.no_context_files,
            trusted=args.trust_project,
        )
        templates = discover_templates(
            cwd,
            args.agent_dir,
            trusted=args.trust_project,
            paths=args.prompt_template,
            defaults=not args.no_prompt_templates,
        )

        commands = {"/prompts"}
        if stage >= 9:
            commands.add("/session")
        if stage >= 10:
            commands.update({"/tree", "/label", "/fork", "/fork-at", "/clone"})
        if stage >= 11:
            commands.update({"/compact", "/summarize", "/tokens"})

        def expand(text: str) -> str:
            if text.partition(" ")[0] in commands:
                return text
            return expand_template(templates, text)

        for source in prompt.sources:
            print("指令来源", source)
        if not config:
            for template in templates.values():
                print("模板", "/" + template.name, template.path)
            for m in resolve_transcript(convert_to_llm([prompt.state(specs)])).messages:
                print(m.text)
            return
        print(f"模型 {config.model} · {config.provider}/{config.protocol}", flush=True)
        if args.example:
            print("章节任务", example)
        async with open_stream_provider(config) as backend:
            options = {"manager": manager} if manager else {}
            if budget is not None:
                options["budget"] = budget
            agent = agent_type(
                backend,
                tools,
                prompt=prompt,
                executor=executor,
                service=config.provider,
                model=config.model,
                api=config.protocol,
                **options,
            )
            agent.subscribe(console)
            if args.prompt is not None:
                await agent.prompt(expand(args.prompt))
                return
            if manager:
                print("会话命令 /session")
            if stage >= 10:
                print(
                    "历史命令 /tree [ID]  /label ID [标签]  /fork 用户ID  /fork-at ID  /clone"
                )
            if budget:
                print("压缩命令 /tokens  /compact [重点]  /summarize ID [重点]")

            async def handle(name: str, arg: str) -> bool:
                if name == "/prompts":
                    for template in templates.values():
                        print(
                            "/" + template.name,
                            template.hint,
                            template.description,
                            template.path,
                        )
                    return True
                return bool(manager) and await command(agent, stage, name, arg)

            print("模板 /prompts", *("/" + name for name in templates))
            await interactive(agent, queues=True, handler=handle, expand=expand)

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as error:
        raise SystemExit(str(error)) from None
