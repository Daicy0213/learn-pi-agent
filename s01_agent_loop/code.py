"""S01 · 直接向 Chat Completions 发送历史和声明，执行 read 后带着结果再次请求。"""

import json
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

import openai
from openai import OpenAI
from openai.types.chat import ChatCompletion

from mini_pi.config import MAX_TURNS, Settings, settings
from mini_pi.options import parse_args
from mini_pi.workspace import new_workspace
from s01_agent_loop.read import checked_path, read_page

PROMPT = "请用 read 读取 shipping.py，说明订单金额恰好为 100 元时的实际运费及原因。"

# 模型收到的声明里没有文件句柄、工作目录或可执行代码。
READ = {
    "name": "read",
    "description": "按行读取 UTF-8 文件，最多 2000 行或 50 KiB。按页尾 offset 继续。",
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "顶层文件名，后缀为 .py、.md 或 .txt"},
            "offset": {"type": "integer", "minimum": 1, "description": "起始行号，默认 1"},
            "limit": {"type": "integer", "minimum": 0, "description": "最多行数，默认到末尾"},
        },
        "required": ["path"],
        "additionalProperties": False,
    },
}


def execute_read(folder: Path, name: str, arguments: object) -> str:
    """检查工具名和参数，返回 folder 内的一页正文。非法参数和文件错误转为 ValueError。"""
    if name != "read":
        raise ValueError(f"未知工具 {name}，本章只提供 read。")
    if not isinstance(arguments, dict):
        raise ValueError("read 的参数必须是 JSON 对象。")
    if arguments.keys() - {"path", "offset", "limit"}:
        raise ValueError("read 只接受 path、offset 和 limit。")
    path = arguments.get("path")
    if not isinstance(path, str):
        raise ValueError("path 是必填字符串。")
    # JSON 的 true 会被解码成 bool，而 Python 的 bool 是 int 的子类。
    for key, minimum in (("offset", 1), ("limit", 0)):
        if key in arguments:
            value = arguments[key]
            if type(value) is not int or value < minimum:
                raise ValueError(f"{key} 必须是不小于 {minimum} 的整数。")
    try:
        target = checked_path(folder, path)
        return read_page(target, arguments.get("offset", 1), arguments.get("limit"))
    except FileNotFoundError:
        raise ValueError("文件不存在，请检查文件名。") from None
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"读取失败：{type(exc).__name__}。") from None


def unpack(response: ChatCompletion) -> tuple[dict, list[tuple[str, str, dict]]]:
    """先检查完整的 Chat 回复，返回助手消息和调用列表。协议不完整时抛出 RuntimeError。"""
    if not response.choices:
        raise RuntimeError("模型没有返回候选回复。")
    choice = response.choices[0]
    reply = choice.message
    if choice.finish_reason not in {"stop", "tool_calls"}:
        raise RuntimeError(f"响应未正常结束：{choice.finish_reason}。")
    if not reply.tool_calls and (
        choice.finish_reason != "stop" or not (reply.content or "").strip()
    ):
        raise RuntimeError("模型没有给出完整回答。")

    assistant = {"role": "assistant", "content": reply.content}
    calls = []
    ids = set()
    # 整批解码完成才交给循环。S02 加入写工具后，这也避免协议错误造成半批写入。
    for call in reply.tool_calls or []:
        if call.type != "function" or not call.id or call.id in ids or not call.function.name:
            raise RuntimeError("工具类型、名称或调用 ID 无效。")
        ids.add(call.id)
        try:
            args = json.loads(call.function.arguments)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("工具参数不是有效的 JSON。") from exc
        if not isinstance(args, dict):
            raise RuntimeError("工具参数必须是 JSON 对象。")
        calls.append((call.id, call.function.name, args))
        assistant.setdefault("tool_calls", []).append(
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                },
            }
        )
    return assistant, calls


def result_preview(text: str, width: int = 80) -> str:
    """生成 text 的终端预览。正文过长时标明省略并保留读文件的续页提示。"""
    if len(text) <= width:
        return repr(text)
    preview = f"{text[:width]!r} …（终端预览，结果共 {len(text)} 字符）"
    footer = text[-128:].rpartition("\n\n")[2]
    if footer.startswith(("[已显示第 ", "[还剩 ")) and "offset=" in footer:
        preview += f" {footer!r}"
    return preview


def chat_loop(
    client: OpenAI,
    config: Settings,
    messages: list[dict],
    declarations: list[dict],
    execute: Callable[[str, dict], str],
) -> str:
    """用 client 和 config 请求模型，按声明和 execute 更新历史。返回回答或抛出异常。"""
    tools = [{"type": "function", "function": item} for item in declarations]
    for turn in range(1, MAX_TURNS + 1):
        response = client.chat.completions.create(
            model=config.model,
            messages=messages,
            tools=tools,
            extra_body={"thinking": {"type": "disabled"}}
            if config.provider == "deepseek"
            else None,
        )
        assistant, calls = unpack(response)
        messages.append(assistant)
        if not calls:
            print(f"第 {turn} 轮 · 回答")
            return assistant["content"]

        for call_id, name, args in calls:
            try:
                content = execute(name, args)
            except ValueError as exc:
                content = f"错误：{exc}"
            messages.append({"role": "tool", "tool_call_id": call_id, "content": content})
            print(f"第 {turn} 轮 · {name} [{call_id}] → {result_preview(content)}")
    raise RuntimeError("达到轮数上限，尚未得到最终回答。")


def run_chat(
    config: Settings,
    prompt: str | None,
    declarations: list[dict],
    execute: Callable[[str, dict], str],
) -> None:
    """用指定配置与工具执行 prompt，省略时进入交互。请求失败时不保留残缺历史。"""
    history = []
    if prompt is None:
        print("输入问题开始，输入 exit、quit 或 /exit 结束。")
    try:
        with OpenAI(
            api_key=config.api_key, base_url=config.base_url, timeout=45, max_retries=0
        ) as client:
            while True:
                try:
                    question = prompt if prompt is not None else input("> ").strip()
                except EOFError:
                    return
                if prompt is None and question.lower() in {"exit", "quit", "/exit"}:
                    return
                if not question:
                    continue
                messages = [*history, {"role": "user", "content": question}]
                try:
                    answer = chat_loop(client, config, messages, declarations, execute)
                except (RuntimeError, ValueError) as exc:
                    if prompt is not None:
                        raise
                    print(f"本次任务停止：{exc} 已写入的文件仍保留。", file=sys.stderr)
                    continue
                history = messages
                print(answer)
                if prompt is not None:
                    return
    except openai.APIStatusError as exc:
        raise RuntimeError(f"{config.provider} 请求失败（HTTP {exc.status_code}）。") from None
    except openai.APIError:
        raise RuntimeError("模型请求失败，请检查配置、网络和超时。") from None


def agent_loop(provider, messages, tools) -> str:
    """兼容旧的统一消息入口。仅向 provider 开放 read，历史与异常约定见 S03。"""
    from mini_pi.loop import agent_loop as typed_loop

    return typed_loop(provider, messages, {"read": tools["read"]})


def main() -> None:
    """启动只读循环或离线实验。配置错误和运行错误以非零状态退出。"""
    args = parse_args(PROMPT, demo=True)
    try:
        folder = new_workspace(args.workspace)
        print(f"工作目录 {folder} · 只读 · 工具 read")
        execute = partial(execute_read, folder)
        if args.demo:
            from s01_agent_loop.demo import replay

            replay(PROMPT, [READ], execute, [("read", {"path": "shipping.py"})])
            return
        config = settings(args.provider, args.model, args.protocol)
        print(f"模型 {config.model} · {config.provider}/{config.protocol}")
        if args.example:
            print(f"章节任务 · {PROMPT}")
        if config.protocol == "chat":
            run_chat(config, args.prompt, [READ], execute)
        else:
            # 选用 Messages 时才需要 S03 的适配器。
            from mini_pi.cli import run_with_provider
            from mini_pi.tools import build_tools

            run_with_provider(
                config, args.prompt, build_tools(folder, read_only=True), agent_loop
            )
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, RuntimeError, OSError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
