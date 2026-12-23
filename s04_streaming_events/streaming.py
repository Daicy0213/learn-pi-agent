"""S04 · 异步模型接口。流中先产生文本增量，最后恰好产生一条完整助手消息。"""

import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from typing import Protocol

import anthropic
import openai
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

from mini_pi.ai.providers import anthropic as messages_api
from mini_pi.ai.providers import openai_compatible as chat_api
from mini_pi.ai.types import (
    AssistantMessage,
    Message,
    SystemMessage,
    Text,
    ToolCall,
    ToolSpec,
    Usage,
    checked_message,
)
from mini_pi.config import Settings


@dataclass(frozen=True)
class ToolDelta:
    """参数的原始增量。index 关联同一内容块，fragment 可以是不完整的 JSON。"""

    index: int
    fragment: str


type OutputStream = AsyncGenerator[str | ToolDelta | AssistantMessage, None]


class ContextOverflow(RuntimeError):
    """服务明确报告上下文超限。调用方可以压缩后重试。"""


class ResponseTooLong(RuntimeError):
    """输出超限。partial 仅用于给可辨认的调用配对失败回执，不得用于执行。"""

    def __init__(self, reason: str, partial: AssistantMessage | None = None) -> None:
        """保存服务的错误说明与可选的截断消息，保留 RuntimeError 的文本接口。"""
        super().__init__(reason)
        self.partial = partial


class StreamProvider(Protocol):
    """可关闭的异步响应流。中断或格式错误时不得把临时片段当成完整消息。"""

    def stream(self, messages: list[Message], tools: list[ToolSpec]) -> OutputStream:
        """根据历史和声明产生增量与最终回复，网络或协议异常向上传递。"""
        ...


@dataclass
class _CallParts:
    id: str = ""
    name: str = ""
    arguments: str = ""

    def finish(self) -> ToolCall:
        try:
            arguments = json.loads(self.arguments)
        except ValueError as exc:
            raise RuntimeError("工具参数 JSON 不完整，未执行本批调用。") from exc
        return ToolCall(self.id, self.name, arguments)


async def chat_chunks(chunks: AsyncIterator, *, report_calls: bool = False) -> OutputStream:
    """合并 Chat 分片，按 report_calls 选发参数增量。协议错误抛出 RuntimeError。"""
    text = []
    calls: dict[int, _CallParts] = {}
    finish = None
    usage = None
    async for chunk in chunks:
        if stats := getattr(chunk, "usage", None):
            details = getattr(stats, "prompt_tokens_details", None)
            cached = (
                getattr(details, "cached_tokens", 0)
                or getattr(stats, "prompt_cache_hit_tokens", 0)
                or 0
            )
            usage = Usage(
                stats.prompt_tokens - cached,
                stats.completion_tokens,
                cached,
                0,
                stats.total_tokens,
            )
        if not chunk.choices:
            continue
        choice = chunk.choices[0]
        if finish is not None:
            raise RuntimeError("终止标志后仍有响应片段。")
        delta = choice.delta
        if delta.content:
            text.append(delta.content)
            yield delta.content
        for part in delta.tool_calls or []:
            if part.index is None or part.index < 0 or part.type not in (None, "function"):
                raise RuntimeError("工具调用分片缺少索引或类型不支持。")
            call = calls.setdefault(part.index, _CallParts())
            if part.id:
                if call.id and call.id != part.id:
                    raise RuntimeError("同一调用索引对应多个 ID。")
                call.id = part.id
            if part.function:
                call.name += part.function.name or ""
                call.arguments += part.function.arguments or ""
                if report_calls and part.function.arguments:
                    yield ToolDelta(part.index, part.function.arguments)
        finish = choice.finish_reason

    if finish == "length":
        partial = None
        if calls and sorted(calls) == list(range(len(calls))):
            truncated: list[Text | ToolCall] = [Text("".join(text))] if text else []
            for index in sorted(calls):
                part = calls[index]
                # JSON 残片不能猜补。只用可识别的 ID 和名称配对错误回执。
                try:
                    args = json.loads(part.arguments)
                except ValueError:
                    args = None
                truncated.append(
                    ToolCall(part.id, part.name, args if isinstance(args, dict) else {})
                )
            partial = checked_message(truncated, usage)
        raise ResponseTooLong("模型输出被截断，未执行本批调用。", partial)
    if finish not in {"stop", "tool_calls"} or (finish == "tool_calls" and not calls):
        raise RuntimeError(f"流未正常结束，未执行本批调用（{finish}）。")
    if sorted(calls) != list(range(len(calls))):
        raise RuntimeError("工具调用的索引不连续。")
    blocks: list[Text | ToolCall] = [Text("".join(text))] if text else []
    blocks.extend(calls[index].finish() for index in sorted(calls))
    yield checked_message(blocks, usage)


@dataclass
class ChatStream:
    """通过异步 client 请求 model。disable_thinking 仅用于需要显式关闭思考的服务。"""

    client: AsyncOpenAI
    model: str
    disable_thinking: bool = False
    report_calls: bool = False

    async def stream(self, messages: list[Message], tools: list[ToolSpec]) -> OutputStream:
        """发送历史与工具声明，逐步产生回复，SDK 和分片解析异常向上传递。"""
        async with _request_errors():
            response = await self.client.chat.completions.create(
                model=self.model,
                messages=[chat_api.encode(message) for message in messages],
                tools=[{"type": "function", "function": asdict(t)} for t in tools] or None,
                stream=True,
                **(
                    {"stream_options": {"include_usage": True}}
                    if messages and isinstance(messages[0], SystemMessage)
                    else {}
                ),
                extra_body={"thinking": {"type": "disabled"}}
                if self.disable_thinking
                else None,
            )
            async with response:
                async for item in chat_chunks(response, report_calls=self.report_calls):
                    yield item


@dataclass
class MessagesStream:
    """用异步 client 和 model 读取 Messages 事件，按服务配置 disable_thinking。"""

    client: AsyncAnthropic
    model: str
    disable_thinking: bool = False
    report_calls: bool = False

    async def stream(self, messages: list[Message], tools: list[ToolSpec]) -> OutputStream:
        """对历史和声明发起请求，产出文本和整条回复。断流或参数不完整抛出 RuntimeError。"""
        final = None
        system = {}
        if messages and isinstance(messages[0], SystemMessage):
            system = {"system": messages[0].text}
            messages = messages[1:]
        # SDK 会给出部分 JSON 快照。仍需对完整的原始参数做一次严格校验。
        parts: dict[int, str] = {}
        async with (
            _request_errors(),
            self.client.messages.stream(
                model=self.model,
                max_tokens=4096,
                messages=messages_api.encode(messages),
                **system,
                tools=[
                    {"name": t.name, "description": t.description, "input_schema": t.parameters}
                    for t in tools
                ],
                extra_body={"thinking": {"type": "disabled"}}
                if self.disable_thinking
                else None,
            ) as response,
        ):
            async for event in response:
                if event.type == "content_block_delta":
                    if event.delta.type == "text_delta":
                        yield event.delta.text
                    elif event.delta.type == "input_json_delta":
                        if self.report_calls:
                            yield ToolDelta(event.index, event.delta.partial_json)
                        parts[event.index] = (
                            parts.get(event.index, "") + event.delta.partial_json
                        )
                elif event.type == "message_stop":
                    final = event.message
        if final is None:
            raise RuntimeError("未收到 message_stop，丢弃部分回复。")
        if final.stop_reason == "max_tokens":
            truncated = [
                ToolCall(
                    block.id, block.name, block.input if isinstance(block.input, dict) else {}
                )
                for block in final.content
                if block.type == "tool_use"
            ]
            partial = checked_message(truncated) if truncated else None
            raise ResponseTooLong("模型输出被截断，未执行本批调用。", partial)
        for index, raw in parts.items():
            if not 0 <= index < len(final.content) or final.content[index].type != "tool_use":
                raise RuntimeError("参数分片与工具调用不匹配。")
            try:
                arguments = json.loads(raw or "{}")
            except ValueError as exc:
                raise RuntimeError("工具参数 JSON 不完整。") from exc
            if arguments != final.content[index].input:
                raise RuntimeError("工具参数与最终消息不匹配。")
        reply = messages_api.decode(final)
        if stats := getattr(final, "usage", None):
            usage = Usage(
                stats.input_tokens,
                stats.output_tokens,
                getattr(stats, "cache_read_input_tokens", 0) or 0,
                getattr(stats, "cache_creation_input_tokens", 0) or 0,
            )
            reply = replace(reply, usage=usage)
        yield reply


@asynccontextmanager
async def open_stream_provider(config: Settings) -> AsyncIterator[StreamProvider]:
    """为 config 的服务创建异步适配器，退出时关闭连接。SDK 连接错误向上传递。"""
    deepseek = config.provider == "deepseek"
    options = dict(base_url=config.base_url, timeout=45, max_retries=0)
    if config.protocol == "chat":
        async with AsyncOpenAI(api_key=config.api_key, **options) as client:
            yield ChatStream(client, config.model, deepseek, report_calls=True)
    else:
        auth = {"auth_token" if deepseek else "api_key": config.api_key}
        async with AsyncAnthropic(**auth, **options) as client:
            yield MessagesStream(client, config.model, deepseek, report_calls=True)


@asynccontextmanager
async def _request_errors() -> AsyncIterator[None]:
    """在单次请求边界把 SDK 错误转成不含原始报文的 RuntimeError。"""
    try:
        yield
    except (openai.APIStatusError, anthropic.APIStatusError) as exc:
        if exc.status_code in (400, 413, 422) and any(
            key in str(exc).lower()
            for key in (
                "context_length_exceeded",
                "maximum context length",
                "prompt is too long",
                "context window",
                "context length exceeded",
            )
        ):
            raise ContextOverflow("模型上下文超出限制。") from None
        raise RuntimeError(f"模型请求失败（HTTP {exc.status_code}）。") from None
    except (openai.APIError, anthropic.APIError):
        raise RuntimeError("模型请求失败，请检查网络、超时和模型配置。") from None
    except RuntimeError:
        # 保留适配器主动报告的协议错误，例如消息缺少结束标志。
        raise
    except Exception as exc:
        # 响应开始后，连接中断可能直接来自底层传输库，不再由 SDK 包装。
        raise RuntimeError(f"读取响应流失败（{type(exc).__name__}）。") from exc
