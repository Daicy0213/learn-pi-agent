"""S03 · 把循环改写为统一的消息接口，用不同协议适配器或本地回放驱动。"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

import anthropic
import openai

from mini_pi.config import MAX_TURNS, Settings, settings
from mini_pi.options import parse_args
from mini_pi.tools import Tool, build_tools, dispatch, result_preview
from mini_pi.workspace import new_workspace
from s03_llm_abstraction.chat import ChatCompletions
from s03_llm_abstraction.messages import Messages
from s03_llm_abstraction.model import (
    AssistantMessage,
    Message,
    ToolResult,
    ToolSpec,
    UserMessage,
)
from s03_llm_abstraction.replay import Replay

PROMPT = (
    "请用 read 读取 shipping.py，分析 99、100、101 元三个边界用例。"
    "用 write 把预期运费、实际运费与原因写入 report.md。最后用 read 核对报告。"
)


class Provider(Protocol):
    """提供方读取消息历史和工具声明，历史与工具执行权留在调用方。"""

    def complete(self, messages: list[Message], tools: list[ToolSpec]) -> AssistantMessage:
        """根据 messages 和 tools 返回完整助手消息，网络和协议错误向上传递。"""
        ...


def agent_loop(provider: Provider, messages: list[Message], tools: dict[str, Tool]) -> str:
    """用 provider 和 tools 更新 messages，返回回答，异常停止时抛出 RuntimeError。"""
    specs = [
        ToolSpec(name, tool.description, tool.parameters()) for name, tool in tools.items()
    ]
    for turn in range(1, MAX_TURNS + 1):
        reply = provider.complete(messages, specs)
        messages.append(reply)
        if not reply.tool_calls:
            print(f"第 {turn} 轮 · 回答")
            return reply.text

        for call in reply.tool_calls:
            try:
                text = dispatch(tools, call.name, call.arguments)
                result = ToolResult(call.id, text)
            except ValueError as exc:
                result = ToolResult(call.id, str(exc), is_error=True)
            messages.append(result)
            status = "失败" if result.is_error else "完成"
            preview = result_preview(result.text)
            print(f"第 {turn} 轮 · {call.name} [{call.id}] {status} → {preview}")

    raise RuntimeError("达到轮数上限，尚未得到最终回答。")


@contextmanager
def open_provider(config: Settings) -> Iterator[Provider]:
    """用 config 构建一个会话的提供方。请求失败时隐藏原始报文并抛出 RuntimeError。"""
    options = dict(base_url=config.base_url, timeout=45, max_retries=0)
    deepseek = config.provider == "deepseek"
    try:
        if config.protocol == "chat":
            with openai.OpenAI(api_key=config.api_key, **options) as client:
                yield ChatCompletions(client, config.model, disable_thinking=deepseek)
        else:
            auth = {"auth_token" if deepseek else "api_key": config.api_key}
            with anthropic.Anthropic(**auth, **options) as client:
                yield Messages(client, config.model, disable_thinking=deepseek)
    except (openai.APIStatusError, anthropic.APIStatusError) as exc:
        raise RuntimeError(f"{config.provider} 请求失败（HTTP {exc.status_code}）。") from None
    except (openai.APIError, anthropic.APIError):
        raise RuntimeError(f"{config.provider} 请求失败，请检查配置、网络和超时。") from None


@dataclass
class TraceProvider:
    """包装 inner 提供方，只展示消息结构，不输出请求头或完整报文。"""

    inner: Provider

    def complete(self, messages: list[Message], tools: list[ToolSpec]) -> AssistantMessage:
        """打印历史、工具数量与返回块类型，原样传递内部提供方的回复和异常。"""
        print(f"请求 · {len(messages)} 条消息 · {len(tools)} 项工具声明")
        reply = self.inner.complete(messages, tools)
        print("响应 · " + ", ".join(type(block).__name__ for block in reply.content))
        return reply


def trace_loop(provider: Provider, messages: list[Message], tools: dict[str, Tool]) -> str:
    """给 provider 加跟踪后用本章循环处理 messages 和 tools，返回文本，异常向上传递。"""
    return agent_loop(TraceProvider(provider), messages, tools)


def main(*, replay: bool = False) -> None:
    """选择提供方后运行一次或交互。replay 兼容原有离线入口，失败以非零状态退出。"""
    from mini_pi.cli import interact

    args = parse_args(PROMPT, demo=True, allow_read_only=True)
    try:
        if replay or args.demo:
            folder = new_workspace()
            tools = build_tools(folder, read_only=args.read_only)
            print(f"工作目录 {folder}（独立副本） · 工具 {', '.join(tools)}")
            local = Replay("shipping.py", "subtotal > 100")
            print(trace_loop(local, [UserMessage("检查条件")], tools))
            return

        config = settings(args.provider, args.model, args.protocol)
        folder = new_workspace(args.workspace)
        tools = build_tools(folder, read_only=args.read_only)
        scope = "独立副本" if args.workspace is None else "直接操作原文件"
        print(f"工作目录 {folder}（{scope}） · 工具 {', '.join(tools)}")
        print(f"模型 {config.model} · {config.provider}/{config.protocol}")
        if args.example:
            print(f"章节任务 · {PROMPT}")
        with open_provider(config) as provider:
            if args.prompt is None:
                interact(trace_loop, provider, tools)
            else:
                print(trace_loop(provider, [UserMessage(args.prompt)], tools))
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (ValueError, RuntimeError, OSError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    main()
