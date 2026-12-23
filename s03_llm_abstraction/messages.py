"""Anthropic Messages 协议适配器，处理文本块、工具调用和成组的工具结果。"""

from dataclasses import dataclass

from anthropic import Anthropic
from anthropic.types import Message as Response

from s03_llm_abstraction.model import (
    AssistantMessage,
    Message,
    Text,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
    checked_message,
)


def encode(messages: list[Message]) -> list[dict]:
    """转换历史并合并结果。缺少调用抛出 RuntimeError，未知类型抛出 TypeError。"""
    encoded = []
    for message in messages:
        if isinstance(message, UserMessage):
            encoded.append({"role": "user", "content": message.text})
        elif isinstance(message, AssistantMessage):
            content = []
            for block in message.content:
                if isinstance(block, Text):
                    content.append({"type": "text", "text": block.text})
                else:
                    content.append(
                        {
                            "type": "tool_use",
                            "id": block.id,
                            "name": block.name,
                            "input": block.arguments,
                        }
                    )
            encoded.append({"role": "assistant", "content": content})
        elif isinstance(message, ToolResult):
            # 一个助手回复可以提出多个调用。结果块必须紧跟该回复，不能各发一轮。
            if not encoded or isinstance(encoded[-1]["content"], str):
                raise RuntimeError("工具结果缺少前置助手调用。")
            if encoded[-1]["role"] == "assistant":
                encoded.append({"role": "user", "content": []})
            encoded[-1]["content"].append(
                {
                    "type": "tool_result",
                    "tool_use_id": message.call_id,
                    "content": message.text,
                    "is_error": message.is_error,
                }
            )
        else:
            raise TypeError("未知的消息类型。")
    return encoded


def decode(response: Response) -> AssistantMessage:
    """保留 response 中的内容块顺序，截断、未支持的块或无效调用抛出 RuntimeError。"""
    if response.stop_reason not in {"end_turn", "stop_sequence", "tool_use"}:
        raise RuntimeError(f"响应未正常结束，未执行工具：{response.stop_reason}")
    blocks: list[Text | ToolCall] = []
    for block in response.content:
        if block.type == "text":
            blocks.append(Text(block.text))
        elif block.type == "tool_use":
            blocks.append(ToolCall(block.id, block.name, block.input))
        else:
            raise RuntimeError(f"本章暂不支持 {block.type} 内容块。")
    message = checked_message(blocks)
    if response.stop_reason == "tool_use" and not message.tool_calls:
        raise RuntimeError("响应缺少工具调用。")
    return message


@dataclass
class Messages:
    """通过 client 请求 model，disable_thinking 仅用于需要显式关闭思考的服务。"""

    client: Anthropic
    model: str
    disable_thinking: bool = False

    def complete(self, messages: list[Message], tools: list[ToolSpec]) -> AssistantMessage:
        """将 messages 和 tools 编码后请求模型，返回助手消息。SDK 或解码异常向上传递。"""
        response = self.client.messages.create(
            model=self.model,
            max_tokens=4096,
            messages=encode(messages),
            tools=[
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ],
            extra_body={"thinking": {"type": "disabled"}} if self.disable_thinking else None,
        )
        return decode(response)
