"""S02 · 让工具声明和执行共享同一张注册表，所有模型请求都要经过本地校验。"""

import os
import shutil
import subprocess
import tempfile
from collections.abc import AsyncGenerator, Callable
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from mini_pi.chat import run_chat
from mini_pi.config import settings
from mini_pi.options import parse_args
from mini_pi.text_files import MAX_LINES, MAX_OUTPUT_BYTES, checked_path, read_page
from mini_pi.workspace import new_workspace

PROMPT = (
    "先 read 读取 shipping.py，再用 edit 修正满 100 元免运费的边界错误，"
    "只改比较符。最后重新 read 核对，并说明 99、100、101 元各收多少运费。"
)

COMMANDS = ("pwd", "ls", "wc -l <文件名>")
MAX_BYTES = 16_384  # 仅用于创建与编辑，保留已有练习的写入上限。


@dataclass(frozen=True)
class IntegerOption:
    """可选整数参数。description 给出用途，minimum 是最小允许值。"""

    description: str
    minimum: int = 1


@dataclass(frozen=True)
class Tool:
    """工具声明与实现。parallel_safe 允许并发，stream 交付片段，cancellable 支持取消查询。"""

    description: str
    fields: dict[str, str | IntegerOption]
    execute: Callable[..., str]
    # 以下三个字段供后续章节的异步执行器使用，不会出现在模型声明里。
    parallel_safe: bool = False
    stream: Callable[..., AsyncGenerator[str, None]] | None = None
    cancellable: bool = False

    def parameters(self) -> dict:
        """从 fields 生成 JSON Schema。字符串描述表示必填文本，IntegerOption 表示可选整数。"""
        properties = {}
        required = []
        for key, field in self.fields.items():
            if isinstance(field, str):
                required.append(key)
                properties[key] = {"type": "string", "description": field}
            else:
                properties[key] = {
                    "type": "integer",
                    "description": field.description,
                    "minimum": field.minimum,
                }
        return {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        }

    def validate(self, name: str, arguments: object) -> None:
        """依据字段检查 name 的 arguments，失败时抛出 ValueError。嵌套参数可覆写此方法。"""
        if not isinstance(arguments, dict) or arguments.keys() - self.fields.keys():
            raise ValueError(f"{name} 只接受参数：{', '.join(self.fields)}。")
        for key, field in self.fields.items():
            value = arguments.get(key)
            if isinstance(field, str):
                if not isinstance(value, str):
                    raise ValueError(f"{name} 的 {key} 是必填字符串。")
            elif key in arguments and (type(value) is not int or value < field.minimum):
                raise ValueError(f"{name} 的 {key} 必须是不小于 {field.minimum} 的整数。")


class WorkspaceTools(dict[str, Tool]):
    """带工作区路径的工具注册表，供新增的本地工具复用同一条路径检查规则。"""

    def __init__(self, folder: Path) -> None:
        """以 folder 为工作区创建空注册表。"""
        super().__init__()
        self.folder = folder

    def file(self, path: str) -> Path:
        """返回工作区内 path 的受检路径。非法文件名、链接或目录抛出 ValueError。"""
        return checked_path(self.folder, path)


def _read(
    folder: Path,
    path: str,
    offset: int = 1,
    limit: int | None = None,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> str:
    return read_page(checked_path(folder, path), offset, limit, cancelled=cancelled)


def _save(target: Path, content: str, *, create: bool) -> str:
    data = content.encode("utf-8")
    if len(data) > MAX_BYTES:
        raise ValueError("内容超过 16 KiB。")
    # 新建文件使用排他创建，避免第二次 write 覆盖第一次的结果。
    with target.open("xb" if create else "wb") as file:
        file.write(data)
    return f"已保存 {target.name}（{len(data)} 字节）"


def write(folder: Path, path: str, content: str) -> str:
    """在 folder 排他创建 path，返回保存信息。越界、超限或文件已存在时抛出异常。"""
    return _save(checked_path(folder, path), content, create=True)


def edit(folder: Path, path: str, old: str, new: str) -> str:
    """在 folder 的 path 中将唯一匹配的 old 换为 new。匹配失败时拒绝写入。"""
    # 唯一性必须针对整个文件判断。绝不在带分页提示的模型可见文本上做替换。
    target = checked_path(folder, path)
    with target.open("rb") as source:
        data = source.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("原文件超过 16 KiB 编辑上限，未修改。")
    text = data.decode("utf-8")
    start = text.find(old)
    # count() 会漏掉重叠的匹配，例如在 aaa 中查找 aa。
    if not old or start < 0 or text.find(old, start + 1) >= 0:
        raise ValueError("old 必须非空且恰好匹配一次。请先 read，再选择更准确的片段。")
    return _save(checked_path(folder, path), text.replace(old, new, 1), create=False)


def bash(folder: Path, command: str) -> str:
    """在 folder 执行允许的 command，返回输出尾部。命令越界、执行失败或超时抛出异常。"""
    target = None
    if command.startswith("wc -l "):
        # 只传入已检查的文件句柄，文件名和模型可见的分页提示都不会进入 Shell。
        target = checked_path(folder, command.removeprefix("wc -l "))
        command = "wc -l"
    elif command not in {"pwd", "ls"}:
        raise ValueError(f"仅支持以下命令：{', '.join(COMMANDS)}。")
    # Windows 的 bash.exe 可能是 WSL 启动器。优先使用 Git 自带的 Bash。
    if os.name == "nt":
        git = shutil.which("git")
        if not git:
            raise ValueError("请安装 Git for Windows 并将 git 加入 PATH。")
        bash = Path(git).parents[1] / "bin" / "bash.exe"
    else:
        bash = Path("/bin/bash")
    if not bash.is_file():
        raise ValueError("未找到 Bash，请检查安装。")

    env = {key: os.environ[key] for key in ("SystemRoot", "WINDIR") if key in os.environ}
    env["PATH"] = "/usr/bin:/bin"
    with ExitStack() as stack:
        stdin = stack.enter_context(target.open("rb")) if target else subprocess.DEVNULL
        output = stack.enter_context(tempfile.TemporaryFile())
        subprocess.run(
            [str(bash), "--noprofile", "--norc", "-c", command],
            cwd=folder,
            env=env,
            stdin=stdin,
            stdout=output,
            stderr=subprocess.STDOUT,
            timeout=5,
            check=True,
        )
        size = output.seek(0, os.SEEK_END)
        output.seek(max(0, size - MAX_OUTPUT_BYTES - 1))
        tail = output.read()
    return _bash_tail(tail)


def _bash_tail(tail: bytes) -> str:
    # Bash 的结论通常位于末尾。保留一字节前文来识别首行是否残缺。
    clipped = len(tail) > MAX_OUTPUT_BYTES
    if clipped:
        tail = tail[-MAX_OUTPUT_BYTES - 1 :]
        newline = tail.find(b"\n", 0, len(tail) - 1)
        tail = tail[newline + 1 :] if newline >= 0 else tail[1:]
    lines = tail.splitlines(keepends=True)
    if len(lines) > MAX_LINES:
        clipped = True
        tail = b"".join(lines[-MAX_LINES:])
    body = tail.decode("utf-8", errors="ignore").strip()
    return f"[输出已截断，仅显示末尾内容。]\n{body}" if clipped else body


def build_tools(folder: Path, *, read_only: bool = False) -> WorkspaceTools:
    """为目录 folder 创建工具注册表。read_only 为真时只提供 read。"""
    path = "顶层文件名，限文字、数字、下划线、连字符和 .py/.md/.txt 后缀"
    tools = WorkspaceTools(folder)
    tools["read"] = Tool(
        "按行读取 UTF-8 文件，最多 2000 行或 50 KiB。若结果有续读提示，按需用 offset 继续。",
        {
            "path": path,
            "offset": IntegerOption("起始行号，从 1 开始，默认 1"),
            "limit": IntegerOption("最多选取的行数，默认选到文件末尾", minimum=0),
        },
        partial(_read, folder),
        parallel_safe=True,
        cancellable=True,
    )
    if read_only:
        return tools
    tools.update(
        {
            "write": Tool(
                "新建 UTF-8 文件，限 16 KiB，已有文件请用 edit",
                {"path": path, "content": "完整文件内容"},
                partial(write, folder),
            ),
            "edit": Tool(
                "替换文件中唯一匹配的原文，原文件和结果均限 16 KiB",
                {"path": path, "old": "精确原文", "new": "替换文本"},
                partial(edit, folder),
            ),
            "bash": Tool(
                "执行一条只读命令",
                {"command": f"仅支持 {', '.join(COMMANDS)}，尖括号部分替换为实际文件名"},
                partial(bash, folder),
                parallel_safe=True,
            ),
        }
    )
    return tools


def validate_call(tools: dict[str, Tool], name: str, arguments: object) -> Tool:
    """按 name 从 tools 查找工具并检查 arguments，返回匹配项，校验失败抛出 ValueError。"""
    if name not in tools:
        raise ValueError(f"未知工具 {name}，可用工具：{', '.join(tools)}。")
    tool = tools[name]
    tool.validate(name, arguments)
    return tool


def dispatch(
    tools: dict[str, Tool],
    name: str,
    arguments: object,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> str:
    """校验并执行具名工具，返回文本。cancelled 只由宿主提供，预期失败转为 ValueError。"""
    tool = validate_call(tools, name, arguments)
    try:
        if tool.cancellable:
            return tool.execute(**arguments, cancelled=cancelled)
        return tool.execute(**arguments)
    except FileNotFoundError:
        raise ValueError("文件不存在，请检查文件名。") from None
    except FileExistsError:
        raise ValueError("文件已存在，请用 edit。") from None
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise ValueError(f"{name} 执行失败：{type(exc).__name__}。") from None


def agent_loop(provider, messages, tools) -> str:
    """兼容统一消息入口。用指定 provider 与工具更新历史，返回回答，异常向上传递。"""
    from mini_pi.loop import agent_loop as typed_loop

    return typed_loop(provider, messages, tools)


def main() -> None:
    """装配工具和 S01 的循环。配置、工作区和模型错误使进程非零退出。"""
    args = parse_args(PROMPT, demo=True, allow_read_only=True)
    try:
        folder = new_workspace(args.workspace)
        tools = build_tools(folder, read_only=args.read_only)
        scope = "独立副本" if args.workspace is None else "直接操作原文件"
        print(f"工作目录 {folder}（{scope}） · 工具 {', '.join(tools)}")
        declarations = [
            {"name": name, "description": tool.description, "parameters": tool.parameters()}
            for name, tool in tools.items()
        ]
        execute = partial(dispatch, tools)
        if args.demo:
            from s01_agent_loop.demo import replay

            calls = [
                ("read", {"path": "shipping.py"}),
                (
                    "edit",
                    {"path": "shipping.py", "old": "subtotal > 100", "new": "subtotal >= 100"},
                ),
                ("read", {"path": "shipping.py", "offset": 6}),
            ]
            replay(PROMPT, declarations, execute, calls)
            return
        config = settings(args.provider, args.model, args.protocol)
        print(f"模型 {config.model} · {config.provider}/{config.protocol}")
        if args.example:
            print(f"章节任务 · {PROMPT}")
        if config.protocol == "chat":
            run_chat(config, args.prompt, declarations, execute)
        else:
            from mini_pi.cli import run_with_provider

            run_with_provider(config, args.prompt, tools, agent_loop)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, RuntimeError, OSError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
