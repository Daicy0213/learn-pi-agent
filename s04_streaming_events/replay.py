"""S04 起共用的离线提供方。只回放模型输出，所有工具仍由真实循环执行。"""

import asyncio
from collections.abc import Iterable

from mini_pi.ai import AssistantMessage, Message, Text, ToolCall, ToolSpec
from s04_streaming_events.streaming import OutputStream


class Scripted:
    """逐轮消费预先指定的助手内容块，并保存实际请求的历史快照。"""

    def __init__(self, *turns: Iterable[Text | ToolCall]) -> None:
        """接收每轮的完整内容块序列 turns，不访问网络。"""
        self._turns = iter(turns)
        self.requests: list[list[Message]] = []

    async def stream(self, messages: list[Message], tools: list[ToolSpec]) -> OutputStream:
        """记录 messages，按文本块产生增量并返回完整回复。忽略声明，脚本耗尽抛出异常。"""
        self.requests.append(list(messages))
        blocks = next(self._turns, None)
        if blocks is None:
            raise RuntimeError("离线脚本没有更多回复。")
        reply = AssistantMessage(tuple(blocks))
        for block in reply.content:
            if isinstance(block, Text):
                yield block.text
                await asyncio.sleep(0)
        yield reply
