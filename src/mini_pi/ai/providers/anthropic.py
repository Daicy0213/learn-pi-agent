"""复用 S03 的 Messages 协议适配。"""

from s03_llm_abstraction.messages import Messages, decode, encode

__all__ = ["Messages", "encode", "decode"]
