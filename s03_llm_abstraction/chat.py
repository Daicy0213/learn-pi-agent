"""Chat Completions 与课程内部消息之间的双向适配。"""

import json
from dataclasses import asdict, dataclass

from openai import OpenAI
from openai.types.chat import ChatCompletion, ChatCompletionMessage

from s03_llm_abstraction.model import (
    AssistantMessage,
    Message,
    SystemMessage,
    Text,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
    checked_message,
)


def checked_reply(response: ChatCompletion) -> ChatCompletionMessage:
    """提取第一条完整回复，截断、空回复或无效的函数调用抛出 RuntimeError。"""
    if not response.choices:
        raise RuntimeError("模型没有返回候选回复。")
    choice = response.choices[0]
    if choice.finish_reason not in {"stop", "tool_calls"}:
        raise RuntimeError(f"响应未正常结束，未执行工具：{choice.finish_reason}")
    reply = choice.message
    if not reply.tool_calls and (choice.finish_reason != "stop" or not reply.content):
        raise RuntimeError("模型没有给出完整回答。")
    ids = set()
    for call in reply.tool_calls or []:
        if call.type != "function" or not call.id or call.id in ids:
            raise RuntimeError("工具调用类型或 ID 无效。")
        ids.add(call.id)
    return reply


def encode(message: Message) -> dict:
    """将内部消息编码为 Chat Completions 消息。未知类型抛出 TypeError。"""
    if isinstance(message, SystemMessage):
        return {"role": "system", "content": message.text}
    if isinstance(message, UserMessage):
        return {"role": "user", "content": message.text}
    if isinstance(message, ToolResult):
        prefix = "错误：" if message.is_error else ""
        return {
            "role": "tool",
            "tool_call_id": message.call_id,
            "content": prefix + message.text,
        }
    if not isinstance(message, AssistantMessage):
        raise TypeError("未知的消息类型。")

    calls = [
        {
            "id": block.id,
            "type": "function",
            "function": {
                "name": block.name,
                "arguments": json.dumps(block.arguments, ensure_ascii=False),
            },
        }
        for block in message.tool_calls
    ]
    result = {"role": "assistant", "content": message.text or None}
    if calls:
        result["tool_calls"] = calls
    return result


def decode(response: ChatCompletion) -> AssistantMessage:
    """解码模型响应。遇到截断、缺失内容或畸形调用时抛出 RuntimeError。"""
    reply = checked_reply(response)
    blocks: list[Text | ToolCall] = []
    if reply.content:
        blocks.append(Text(reply.content))
    for call in reply.tool_calls or []:
        try:
            arguments = json.loads(call.function.arguments)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("工具参数不是有效的 JSON。") from exc
        blocks.append(ToolCall(call.id, call.function.name, arguments))
    return checked_message(blocks)


@dataclass
class ChatCompletions:
    """用 client 和 model 请求兼容服务。仅在服务支持时设置 disable_thinking。"""

    client: OpenAI
    model: str
    disable_thinking: bool = False

    def complete(self, messages: list[Message], tools: list[ToolSpec]) -> AssistantMessage:
        """发送历史和工具声明，返回内部消息。API 异常和解码错误向上传递。"""
        response = self.client.chat.completions.create(
            model=self.model,
            messages=[encode(message) for message in messages],
            tools=[{"type": "function", "function": asdict(spec)} for spec in tools] or None,
            extra_body={"thinking": {"type": "disabled"}} if self.disable_thinking else None,
        )
        return decode(response)
