"""S07 及后续章节共享的流式搜索、执行策略与注册入口。"""

import argparse
import asyncio
from collections.abc import AsyncGenerator, Iterator
from contextlib import closing
from pathlib import Path

from mini_pi.ai import ToolCall, ToolResult
from mini_pi.text_files import MAX_OUTPUT_BYTES, text_chunks
from mini_pi.tools import IntegerOption, Tool, WorkspaceTools
from s07_tool_execution.executor import ToolExecutor


def _search(target: Path, query: str, limit: int) -> Iterator[str]:
    """逐块查找字面量。每块后的空字符串让异步调用者有机会检查取消。"""
    if not query or "\n" in query or "\r" in query:
        raise ValueError("请输入非空的单行搜索词。")
    count = used = 0
    for number, preview in _matching_lines(target, query):
        if number == 0:
            yield ""
            continue
        row = f"{number}  {preview}\n"
        if count >= limit or used + len(row.encode("utf-8")) > MAX_OUTPUT_BYTES:
            yield f"[搜索结果已截断，已显示 {count} 条。请缩小搜索范围。]\n"
            return
        count += 1
        used += len(row.encode("utf-8"))
        yield row
    if not count:
        yield "没有匹配行。"


def _matching_lines(target: Path, query: str) -> Iterator[tuple[int, str]]:
    """保留行首预览和跨块匹配所需的尾部，超长行也能匹配预览以外的词。"""
    line = 1
    preview = suffix = ""
    matched = False
    overlap = len(query) - 1
    for chunk in text_chunks(target):
        parts = chunk.split("\n")
        for index, part in enumerate(parts):
            if index:
                if matched:
                    yield line, _preview(preview)
                line += 1
                preview = suffix = ""
                matched = False
            if not matched:
                combined = suffix + part
                matched = query in combined
                suffix = combined[-overlap:] if overlap else ""
            preview += part[: 501 - len(preview)]
        yield 0, ""
    if matched:
        yield line, _preview(preview)


def _preview(text: str) -> str:
    text = text.removesuffix("\r")
    return text[:500] + "…（此行已截断）" if len(text) > 500 else text


def setup(tools: WorkspaceTools, args: argparse.Namespace) -> ToolExecutor:
    """给 tools 注册搜索工具，按 args 配置串行与写入策略，返回执行器。"""

    def search(path: str, query: str, limit: int = 100) -> str:
        return "".join(_search(tools.file(path), query, limit))

    async def matches(path: str, query: str, limit: int = 100) -> AsyncGenerator[str, None]:
        # 在线程里推进一次扫描，取消时等当前步骤退出后再关闭生成器。
        with closing(_search(tools.file(path), query, limit)) as rows:
            while True:
                step = asyncio.create_task(asyncio.to_thread(next, rows, None))
                try:
                    row = await asyncio.shield(step)
                except asyncio.CancelledError:
                    await step
                    raise
                if row is None:
                    return
                if row:
                    yield row

    tools["search"] = Tool(
        "按字面量搜索文件。默认返回前 100 条匹配，最多 50 KiB，每行预览 500 字符。",
        {
            "path": "工作区中的文本文件名",
            "query": "非空单行搜索词",
            "limit": IntegerOption("最多返回的匹配行数，默认 100"),
        },
        search,
        parallel_safe=True,
        stream=matches,
    )

    def before(call: ToolCall) -> str | None:
        if args.read_only and call.name in {"write", "edit"}:
            return "只读模式禁止写入，请改为说明修改建议。"
        return None

    def after(call: ToolCall, result: ToolResult) -> ToolResult:
        if call.name == "search" and not result.is_error:
            return ToolResult(call.id, result.text.rstrip())
        return result

    return ToolExecutor(parallel=not args.serial, before=before, after=after)
