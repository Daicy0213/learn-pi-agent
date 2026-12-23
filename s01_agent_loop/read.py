"""按块扫描 UTF-8 文件。文件大小与送入模型的正文预算彼此独立。"""

import codecs
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path

MAX_LINES = 2_000
MAX_OUTPUT_BYTES = 50 * 1024
CHUNK_BYTES = 64 * 1024


def checked_path(folder: Path, path: str) -> Path:
    """定位 folder 下的顶层文本文件 path，越界、链接或类型错误时抛出 ValueError。"""
    # 实验只需要顶层文件。限制文件名也排除了绝对路径、盘符与父目录。
    if not re.fullmatch(r"[\w-]{1,64}\.(py|md|txt)", path):
        raise ValueError("请使用顶层文件名，如 main.py、notes.md 或 test_case.txt。")
    target = folder / path
    if os.name == "nt" and target.is_reserved():
        raise ValueError("不能操作 Windows 设备名。")
    if target.is_symlink() or target.resolve().parent != folder.resolve():
        raise ValueError("文件必须位于工作目录内，且不能是符号链接。")
    if target.exists() and (not target.is_file() or target.stat().st_nlink > 1):
        raise ValueError("只允许操作没有其他硬链接的普通文件。")
    return target


def text_chunks(target: Path, *, cancelled: Callable[[], bool] | None = None) -> Iterator[str]:
    """按块解码已校验的 target，保留 BOM 和换行。取消、读取或编码错误向上传递。"""
    decoder = codecs.getincrementaldecoder("utf-8")()
    with target.open("rb") as source:
        # 限定为打开时的文件长度，避免追逐不断追加的日志。
        remaining = os.fstat(source.fileno()).st_size
        while remaining:
            if cancelled and cancelled():
                raise ValueError("读取已取消。")
            data = source.read(min(remaining, CHUNK_BYTES))
            if not data:
                break
            remaining -= len(data)
            yield decoder.decode(data)
        yield decoder.decode(b"", final=True)


def read_page(
    target: Path,
    offset: int = 1,
    limit: int | None = None,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> str:
    """返回 target 从第 offset 行起最多 limit 行正文与续读提示。越界或输入无效抛出 ValueError。

    调用者先检查路径。每块查询 cancelled，读取错误和 UTF-8 解码错误向上传递。
    """
    if type(offset) is not int or offset < 1:
        raise ValueError("offset 必须是从 1 开始的整数。")
    if limit is not None and (type(limit) is not int or limit < 0):
        raise ValueError("limit 必须是非负整数。")

    # 末尾 LF 后的空行也可寻址，与 Pi 按 split("\n") 计算的 offset 一致。
    total = 1
    end = None if limit is None else offset + limit
    prefix = bytearray()
    first_bytes = 0
    for chunk in text_chunks(target, cancelled=cancelled):
        start = total
        total += chunk.count("\n")
        if limit == 0 or total < offset or (end is not None and start >= end):
            continue
        # 已经溢出时只需计数。第一行可能跨越很多块，仍要量出它的确切长度。
        if len(prefix) > MAX_OUTPUT_BYTES and start > offset:
            continue
        parts = chunk.split("\n")
        if start <= offset:
            first_bytes += len(parts[offset - start].encode("utf-8"))
        left = max(0, offset - start)
        right = None if end is None else end - start
        selected = "\n".join(parts[left:right]).encode("utf-8")
        # 多保留一个字节，区分恰好填满与确实还有内容。
        prefix.extend(selected[: MAX_OUTPUT_BYTES + 1 - len(prefix)])

    if offset > total:
        raise ValueError(f"offset={offset} 超出文件范围，共 {total} 行。")
    if first_bytes > MAX_OUTPUT_BYTES:
        return (
            f"[第 {offset} 行有 {first_bytes} 字节，超过 50 KiB，未返回残行。"
            "请先拆分此行再读取。]"
        )

    # 按完整行截断。只在已经确定行边界之后解码，避免切断多字节字符。
    if len(prefix) > MAX_OUTPUT_BYTES:
        del prefix[prefix.rfind(b"\n") :]
        reason = "50 KiB"
    else:
        reason = ""
    rows = prefix.split(b"\n", MAX_LINES)
    if len(rows) > MAX_LINES and (rows[-1] or reason):
        prefix = b"\n".join(rows[:MAX_LINES])
        reason = f"{MAX_LINES:,} 行"
    body = prefix.decode("utf-8")
    if reason:
        shown = min(len(rows), MAX_LINES)
        last = offset + shown - 1
        return (
            f"{body}\n\n[已显示第 {offset}–{last} 行，共 {total} 行，"
            f"达到 {reason} 的上限。使用 offset={last + 1} 继续。]"
        )
    if end is not None and end <= total:
        return f"{body}\n\n[还剩 {total - end + 1} 行。使用 offset={end} 继续。]"
    return body
