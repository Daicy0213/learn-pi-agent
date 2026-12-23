"""S04 起共用的终端界面。模型和工具只发事件，终端负责显示、接收控制命令和退出。"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import sys
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from mini_pi.ai import Message, UserMessage
from mini_pi.ai.streaming import StreamProvider, open_stream_provider
from mini_pi.cli import parse_args
from mini_pi.config import settings
from mini_pi.tools import Tool, WorkspaceTools, build_tools
from mini_pi.workspace import new_workspace
from s04_streaming_events.view import Console

if TYPE_CHECKING:
    from mini_pi.core.agent import Agent
    from mini_pi.core.executor import ToolExecutor

type Demo = Callable[..., Awaitable[None]]
type Setup = Callable[[WorkspaceTools, argparse.Namespace], ToolExecutor]


async def _input() -> str:
    try:
        return (await asyncio.to_thread(input, "> ")).strip()
    except EOFError:
        return "exit"


async def _simple(
    provider: StreamProvider,
    tools: dict[str, Tool],
    console: Console,
    prompt: str | None,
    run_loop,
) -> None:
    history: list[Message] = []
    if prompt is None:
        print("输入问题开始，输入 exit、quit 或 /exit 结束。")
    while True:
        text = prompt if prompt is not None else await _input()
        if prompt is None and text.lower() in {"exit", "quit", "/exit"}:
            return
        if not text:
            continue
        messages = [*history, UserMessage(text)]
        try:
            await run_loop(provider, messages, tools, console)
            history = messages
        except (RuntimeError, ValueError, OSError) as exc:
            if prompt is not None:
                raise
            print(f"本次任务停止：{exc} 文件修改会保留。", file=sys.stderr)
        if prompt is not None:
            return


async def interactive(
    agent: Agent,
    *,
    queues: bool,
    handler: Callable[[str, str], Awaitable[bool]] | None = None,
    expand: Callable[[str], str | Awaitable[str | None]] | None = None,
    on_exit: Callable[[], None] | None = None,
) -> None:
    """交互处理队列与命令。expand 展开输入，on_exit 解除等待中的确认，错误交给终端。"""
    print("命令 /status  /abort  /continue  /reset  exit")
    if queues:
        print("运行中可用 /steer 要求 和 /follow 问题。普通输入按追问排队。")
    task = None

    async def run(text: str, *, resume: bool) -> None:
        try:
            if resume:
                await agent.continue_()
            else:
                await agent.prompt(text)
        except asyncio.CancelledError:
            print("运行已取消。文件修改会保留。")
        except (RuntimeError, ValueError, OSError) as exc:
            print(f"本次任务停止：{exc}", file=sys.stderr)
        finally:
            print("[空闲]", flush=True)

    async def prepare(text: str) -> str | None:
        value = expand(text) if expand else text
        return await value if inspect.isawaitable(value) else value

    while True:
        text = await _input()
        if text.lower() in {"exit", "quit", "/exit"}:
            if on_exit:
                on_exit()
            if task:
                await task
            return
        if not text:
            continue
        try:
            command, _, argument = text.partition(" ")
            # 展开结果只作为任务文本。避免把模板正文中的斜杠当作控制命令。
            if expand and command not in {
                "/status",
                "/abort",
                "/reset",
                "/continue",
                "/steer",
                "/follow",
            }:
                expanded = await prepare(text)
                if expanded is None:
                    continue
                if expanded != text:
                    text, command = expanded, ""

            if command == "/status":
                state = agent.state
                print(
                    f"{state.status} · 第 {state.turn} 轮 · {len(state.messages)} 条历史"
                    f" · 待完成工具 {len(state.pending)}"
                    + (
                        f" · 插话 {len(agent.inbox.steering)}"
                        f" · 追问 {len(agent.inbox.follow_ups)}"
                        if queues
                        else ""
                    )
                )
            elif command == "/abort":
                print("正在取消。" if agent.abort() else "没有可取消的任务。")
            elif command == "/reset":
                agent.reset()
                print(
                    "已清空消息和队列，工作区不变。" if queues else "已清空消息，工作区不变。"
                )
            elif queues and command == "/steer":
                prepared = await prepare(argument)
                if prepared is None:
                    continue
                agent.steer(prepared)
                print("已收到插话。")
            elif queues and command == "/follow":
                prepared = await prepare(argument)
                if prepared is None:
                    continue
                agent.follow_up(prepared)
                print("追问已排队。")
            elif command.startswith("/") and command != "/continue":
                if handler is None or not await handler(command, argument):
                    print("未知命令。")
            elif agent.state.running:
                if queues and command != "/continue":
                    agent.follow_up(text)
                    print("追问已排队。")
                else:
                    print("任务正在运行，请等待或输入 /abort。")
            else:
                if task:
                    await task
                task = asyncio.create_task(run(text, resume=command == "/continue"))
                await asyncio.sleep(0)
        except (RuntimeError, ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)


def run_chapter(
    example: str,
    demo: Demo,
    *,
    stateful: bool = True,
    queues: bool = False,
    setup: Setup | None = None,
    loop=None,
    agent_type=None,
) -> None:
    """启动章节示例、交互或离线 demo。stateful、queues、setup 逐章启用能力。失败时非零退出。"""
    # 兼容旧的 run_chapter 调用。本章入口直接传入本章的 loop 或 Agent。
    if not stateful and loop is None:
        from s04_streaming_events.code import run_loop as loop
    if stateful and agent_type is None:
        if setup:
            from s07_tool_execution.code import Agent as agent_type
        elif queues:
            from s06_steering_followup.code import Agent as agent_type
        else:
            from s05_stateful_agent.code import Agent as agent_type
    configure = None
    if queues:
        from s06_steering_followup.queues import add_modes

        configure = add_modes
    args = parse_args(
        example,
        streaming=True,
        allow_read_only=True,
        engine=setup is not None,
        configure=configure,
    )
    modes = (
        {"steering_mode": args.steering_mode, "follow_up_mode": args.follow_up_mode}
        if queues
        else {}
    )

    async def main() -> None:
        folder = new_workspace(args.workspace)
        # S04–S06 沿用 S02 的注册策略。S07 保留写工具，让执行器展示拒绝回执。
        tools = build_tools(folder, read_only=args.read_only and setup is None)
        executor = setup(tools, args) if setup else None
        console = Console(args.events)
        scope = "直接操作原文件" if args.workspace else "独立副本"
        print(f"工作目录 {folder}（{scope}）")
        print(f"工具 {', '.join(tools)}", flush=True)
        if args.demo:
            if setup:
                await demo(tools, executor, console, **modes)
            else:
                await demo(tools, console, **modes)
            return
        config = settings(args.provider, args.model, args.protocol)
        print(f"模型 {config.model} · {config.provider}/{config.protocol}")
        if args.example:
            print(f"章节任务 · {example}")
        async with open_stream_provider(config) as provider:
            if not stateful:
                await _simple(provider, tools, console, args.prompt, loop)
                return
            agent = (
                agent_type(provider, tools, executor=executor, **modes)
                if setup
                else agent_type(provider, tools, **modes)
            )
            agent.subscribe(console)
            if args.prompt is None:
                await interactive(agent, queues=queues)
            else:
                await agent.prompt(args.prompt)

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (RuntimeError, ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
