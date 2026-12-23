"""交互会话与单次运行共用的入口。这里只管理用户输入、历史和工作目录。"""

import sys
from collections.abc import Callable

from mini_pi.ai import Message, Provider, UserMessage
from mini_pi.ai.registry import open_provider
from mini_pi.config import MAX_TURNS, Settings, settings
from mini_pi.options import parse_args
from mini_pi.tools import Tool, build_tools
from mini_pi.workspace import new_workspace

type Loop = Callable[[Provider, list[Message], dict[str, Tool]], str]


def interact(loop: Loop, provider: Provider, tools: dict[str, Tool]) -> None:
    """用 provider 和 tools 逐次调用 loop，直到退出或 EOF。连接异常交由入口报告。"""
    history: list[Message] = []
    print("输入问题开始，输入 exit、quit 或 /exit 结束。")
    while True:
        try:
            prompt = input("> ").strip()
        except EOFError:
            return
        if prompt.lower() in {"exit", "quit", "/exit"}:
            return
        if not prompt:
            continue

        # 保留已完成的对话。若本次任务中断，不把未配对的工具调用带入下一次请求。
        messages = [*history, UserMessage(prompt)]
        try:
            answer = loop(provider, messages, tools)
        except (ValueError, RuntimeError) as exc:
            print(f"本次任务停止：{exc} 已写入的文件仍保留。", file=sys.stderr)
            continue
        history = messages
        print(answer)


def run_with_provider(
    config: Settings, prompt: str | None, tools: dict[str, Tool], loop: Loop
) -> None:
    """为前两章保留可选的 Messages 协议，按 prompt 选择单次或交互，异常向上传递。"""
    with open_provider(config) as provider:
        if prompt is None:
            interact(loop, provider, tools)
        else:
            print(loop(provider, [UserMessage(prompt)], tools))


def run_cli(loop: Loop, example: str, *, read_only: bool = False) -> None:
    """用 loop 执行任务。example 为单次示例，read_only 启用只读，失败时非零退出。"""
    args = parse_args(example)
    try:
        config = settings(args.provider, args.model, args.protocol)
        folder = new_workspace(args.workspace)
        tools = build_tools(folder, read_only=read_only)
        service = f"{config.provider}/{config.protocol}"
        print(f"模型 {config.model} · {service} · 单次最多 {MAX_TURNS} 轮")
        mode = "只读" if read_only else "可写"
        source = "直接操作原文件" if args.workspace else "独立副本"
        print(f"工作目录 {folder}（{source}，{mode}）")
        print(f"工具 {', '.join(tools)}", flush=True)
        if args.example:
            print(f"章节任务 · {example}", flush=True)
        run_with_provider(config, args.prompt, tools, loop)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, RuntimeError, OSError) as exc:
        raise SystemExit(str(exc)) from None
