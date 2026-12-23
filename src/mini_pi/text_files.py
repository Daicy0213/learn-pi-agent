"""从 S01 复用同一套路径检查、分块扫描与分页实现。"""

from s01_agent_loop.read import (
    CHUNK_BYTES,
    MAX_LINES,
    MAX_OUTPUT_BYTES,
    checked_path,
    read_page,
    text_chunks,
)

__all__ = [
    "CHUNK_BYTES",
    "MAX_LINES",
    "MAX_OUTPUT_BYTES",
    "checked_path",
    "read_page",
    "text_chunks",
]
