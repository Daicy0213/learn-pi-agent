"""保留旧版 DeepSeek 入口，协议实现位于 ai.providers.openai_compatible。"""

from dataclasses import dataclass

from mini_pi.ai.providers.openai_compatible import ChatCompletions, decode, encode

__all__ = ["DeepSeek", "decode", "encode"]


@dataclass
class DeepSeek(ChatCompletions):
    """沿用旧版的 client、model 构造参数以及关闭思考模式的默认行为。"""

    disable_thinking: bool = True
