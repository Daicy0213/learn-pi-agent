"""S08 · 请求副本、角色转换与协议适配。"""

import inspect
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from copy import deepcopy
from dataclasses import dataclass

from mini_pi.ai import Message, ToolSpec
from mini_pi.ai.streaming import OutputStream, StreamProvider
from s08_context_engineering.messages import AgentMessage, convert_to_llm, record
from s08_context_engineering.resources import Prompt
from s08_context_engineering.system import normalize_context, resolve_transcript, system_state

type Transform = Callable[
    [list[AgentMessage]], list[AgentMessage] | Awaitable[list[AgentMessage]]
]


async def prepare_request(
    messages: list[AgentMessage],
    transform: Transform | None = None,
    *,
    force: str | None = None,
) -> list[Message]:
    """隔离上下文副本，先运行可选的同步或异步变换，再校验和转换。异常交给调用方。"""
    snapshot = deepcopy(messages)
    if transform:
        changed = transform(snapshot)
        snapshot = await changed if inspect.isawaitable(changed) else changed
    if force is not None:
        current = system_state(snapshot)
        snapshot = [
            {
                "role": "system",
                "content": force,
                **(
                    {"timestamp": current["timestamp"]}
                    if current and "timestamp" in current
                    else {}
                ),
                "toolsAdded": current["toolsAdded"] if current else [],
            },
            *(m for m in snapshot if m["role"] != "system"),
        ]
    return normalize_context(convert_to_llm(snapshot))


@dataclass
class ContextProvider:
    """供只持有模型消息的调用方复用。按 prompt 补充指令，变换后交给 provider。"""

    provider: StreamProvider
    prompt: Prompt
    transform: Transform | None = None

    async def stream(self, messages: list[Message], tools: list[ToolSpec]) -> OutputStream:
        """投影本次历史并转发响应，保留原始列表。变换和模型错误向上传递。"""
        history = [self.prompt.state(tools), *(record(m) for m in messages)]
        visible = await prepare_request(history, self.transform, force=self.prompt.forced)
        request = resolve_transcript(visible)
        async with aclosing(self.provider.stream(request.messages, request.tools)) as stream:
            async for item in stream:
                yield item
