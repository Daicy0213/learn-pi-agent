"""复用 S03 的 Chat 协议适配。"""

from s03_llm_abstraction.chat import ChatCompletions, checked_reply, decode, encode

__all__ = ["ChatCompletions", "encode", "decode", "checked_reply"]
