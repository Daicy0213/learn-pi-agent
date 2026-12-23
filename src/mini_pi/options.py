"""从各章相同的命令行选项中区分自由任务、内置示例和离线实验。"""

import argparse
from collections.abc import Callable
from pathlib import Path

from mini_pi.config import ENDPOINTS


def parse_args(
    example: str,
    *,
    streaming: bool = False,
    demo: bool = False,
    allow_read_only: bool = False,
    engine: bool = False,
    configure: Callable[[argparse.ArgumentParser], None] | None = None,
) -> argparse.Namespace:
    """解析章节参数。configure 可注册额外选项，非法组合由 argparse 报错退出。"""
    example_flag = object()
    parser = argparse.ArgumentParser(description="无参数进入交互模式。章节示例：" + example)
    parser.add_argument("question", nargs="?", help="单次提问，兼容原有位置参数")
    parser.add_argument(
        "--prompt", const=example_flag, nargs="?", help="单次运行，省略文本时使用章节示例"
    )
    parser.add_argument(
        "--workspace", type=Path, help="指定工作目录。默认用当前目录，内置示例用独立副本"
    )
    parser.add_argument("--provider", choices=ENDPOINTS, help="模型服务")
    parser.add_argument("--protocol", choices=("chat", "messages"), help="API 协议")
    parser.add_argument("--model", help="模型名称")
    if streaming:
        parser.add_argument("--events", action="store_true", help="打印事件和轮次")
    if demo or streaming:
        parser.add_argument("--demo", action="store_true", help="运行离线机制实验")
    if engine:
        parser.add_argument("--serial", action="store_true", help="强制串行执行工具")
    if engine or allow_read_only:
        parser.add_argument("--read-only", action="store_true", help="禁止写入")
    if configure:
        configure(parser)
    args = parser.parse_args()
    args.example = args.prompt is example_flag
    if args.example:
        args.prompt = example
    if args.question is not None:
        if args.prompt is not None:
            parser.error("位置参数与 --prompt 只能使用一个。")
        args.prompt = args.question
    if args.prompt is not None and not args.prompt.strip():
        parser.error("问题不能为空。")
    if (
        (demo or streaming)
        and args.demo
        and (args.prompt is not None or args.workspace is not None)
    ):
        parser.error("--demo 使用独立实验副本，请勿同时指定任务或工作区。")
    # None 只留给真正的示例副本。恢复旧文件时由文件头决定工作区。
    if not args.workspace and not getattr(args, "session", None):
        if getattr(args, "recent", False) or not (args.example or getattr(args, "demo", False)):
            args.workspace = Path.cwd()
    return args
