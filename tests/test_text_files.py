"""验证文本工具的内容、分页提示、UTF-8 分块和跨章协作。"""

import argparse
import asyncio
import threading
from pathlib import Path

import pytest

from mini_pi.ai import Text, ToolCall, ToolResult, UserMessage
from mini_pi.ai.providers.replay import Replay
from mini_pi.core.agent import Agent
from mini_pi.core.replay import Scripted
from mini_pi.text_files import MAX_LINES, MAX_OUTPUT_BYTES, read_page
from mini_pi.tools import _bash_tail, build_tools, dispatch, result_preview
from s01_agent_loop import code as s01
from s01_agent_loop import read as text_files
from s07_tool_execution import code as s07


def test_shared_schema(tmp_path: Path) -> None:
    """只读和完整注册表向模型声明相同的可选整数参数，取消信号只对宿主可见。"""
    schema = build_tools(tmp_path, read_only=True)["read"].parameters()
    assert schema == build_tools(tmp_path)["read"].parameters()
    assert schema["required"] == ["path"]
    assert set(schema["properties"]) == {"path", "offset", "limit"}
    for key in ("offset", "limit"):
        assert schema["properties"][key]["type"] == "integer"
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize(
    "args",
    [
        {"offset": 0},
        {"offset": -1},
        {"offset": "1"},
        {"offset": True},
        {"offset": 1.5},
        {"limit": None},
        {"limit": False},
        {"limit": -1},
        {"limit": "10"},
        {"limit": 2.0},
        {"cancelled": "no"},
    ],
)
def test_reject_bad_range(tmp_path: Path, args: dict) -> None:
    """给定非法 args，拒绝请求的时机要早于文件打开。"""
    with pytest.raises(ValueError, match="offset|limit|参数"):
        dispatch(build_tools(tmp_path), "read", {"path": "missing.txt", **args})


@pytest.mark.parametrize("chunk_size", [1, 2, 3, 5, 64])
def test_split_and_select(tmp_path: Path, monkeypatch, chunk_size: int) -> None:
    """在各个 chunk_size 上对照完整字符串切片，包括 BOM、CRLF、空行和末尾空行。"""
    monkeypatch.setattr(text_files, "CHUNK_BYTES", chunk_size)
    source = "\ufeff字😀\r\n\n甲\rb\n中文\n"
    target = tmp_path / "sample.md"
    target.write_bytes(source.encode())
    lines = source.split("\n")
    for offset in range(1, len(lines) + 1):
        for limit in (None, 0, 1, 2, 3, 100):
            end = offset - 1 + limit if limit is not None else len(lines)
            expected = "\n".join(lines[offset - 1 : end])
            actual = read_page(target, offset, limit)
            if end < len(lines):
                body, notice = actual.rsplit("\n\n", 1)
                assert body == expected
                assert f"offset={end + 1}" in notice
                assert f"还剩 {len(lines) - end} 行" in notice
            else:
                assert actual == expected
    with pytest.raises(ValueError, match="共 5 行"):
        read_page(target, 6)


def test_empty_and_invalid(tmp_path: Path) -> None:
    """空文件有一个可寻址的空位置，非法 UTF-8 返回受控错误。"""
    target = tmp_path / "empty.txt"
    target.touch()
    assert read_page(target) == ""
    with pytest.raises(ValueError, match="超出"):
        read_page(target, 2)
    target.write_bytes(b"\xff")
    with pytest.raises(ValueError, match="UnicodeDecodeError"):
        dispatch(build_tools(tmp_path), "read", {"path": target.name})


def test_line_budget_and_following_page(tmp_path: Path, capsys) -> None:
    """超出页长时只发送首部，S01 下一轮可以按页尾 offset 获取证据。"""
    target = tmp_path / "long.py"
    head = "\n".join(f"# {n:05d} 行" for n in range(MAX_LINES))
    target.write_bytes((head + "\n").encode())
    assert read_page(target) == head + "\n"
    target.write_bytes((head + "\n尾部标记").encode())
    first = read_page(target)
    body, notice = first.rsplit("\n\n", 1)
    assert body == head and "offset=2001" in notice and "共 2001 行" in notice
    assert "offset=2001" in result_preview(first)
    assert read_page(target, 2001) == "尾部标记"
    assert read_page(target, 2).endswith("尾部标记")
    tools = build_tools(tmp_path, read_only=True)
    agent = Replay(target.name, "尾部标记")
    answer = s01.agent_loop(agent, [UserMessage("检查")], tools)
    assert "未找到" in answer and "offset=2001" in answer and "False" not in answer
    assert "offset=2001" in capsys.readouterr().out


def test_byte_budget_and_long_first_line(tmp_path: Path) -> None:
    """完整行刚好装下、下行超限以及超长首行都要给出正确结果，不产生残缺字符。"""
    target = tmp_path / "long.txt"
    line = "a" * (MAX_OUTPUT_BYTES - 3) + "字"
    target.write_bytes(line.encode())
    assert read_page(target) == line
    target.write_bytes((line + "\n下一行").encode())
    page = read_page(target)
    assert page.startswith(line + "\n\n[") and "offset=2" in page
    assert "50 KiB" in page
    body, notice = read_page(target, limit=1).rsplit("\n\n", 1)
    assert body == line and "还剩 1 行" in notice and "offset=2" in notice
    giant = "😀" * 100_000
    target.write_bytes(("前\n" + giant + "\n尾").encode())
    first = read_page(target)
    assert first.startswith("前\n\n[") and "offset=2" in first
    assert "😀" not in first
    notice = read_page(target, offset=2)
    assert "第 2 行" in notice and "400000 字节" in notice and "😀" not in notice
    assert read_page(target, offset=3) == "尾"


def test_bounded_scan(tmp_path: Path, monkeypatch) -> None:
    """即使只取一行仍统计全文，所有磁盘读取都有界，忽略扫描中追加的内容。"""
    path = tmp_path / "big.txt"
    path.write_bytes(b"x\n" + b"y" * 1_000_000 + b"\nlast")
    original = Path.open
    requests = []

    class CheckedFile:
        def __init__(self):
            self.raw = original(path, "rb")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.raw.close()

        def fileno(self):
            return self.raw.fileno()

        def read(self, n=-1):
            assert 0 < n <= text_files.CHUNK_BYTES
            if not requests:
                with original(path, "ab") as writer:
                    writer.write(b"\nappended")
            requests.append(n)
            return self.raw.read(n)

    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: CheckedFile())
    assert "还剩 2 行" in read_page(path, limit=1)
    assert sum(requests) == 1_000_007 and len(requests) > 1


def test_edit_never_uses_a_page(tmp_path: Path) -> None:
    """编辑应看到第一页以外的重复和目标。大文件不能因编辑而被覆盖成一页。"""
    target = tmp_path / "source.txt"
    tools = build_tools(tmp_path)
    source = b"key\n" + b"x\n" * 2200 + b"key\nend"
    target.write_bytes(source)
    args = {"path": target.name, "old": "key", "new": "changed"}
    with pytest.raises(ValueError, match="恰好匹配"):
        dispatch(tools, "edit", args)
    dispatch(tools, "edit", {**args, "old": "end"})
    assert target.read_bytes() == source.replace(b"end", b"changed")
    large = b"key" + b"x" * 100_000
    target.write_bytes(large)
    with pytest.raises(ValueError, match="16 KiB"):
        dispatch(tools, "edit", args)
    assert target.read_bytes() == large


def test_bash_counts_raw_input(tmp_path: Path) -> None:
    """wc 应读完所有换行符，不能把正文截断标记计入行数。"""
    target = tmp_path / "input.txt"
    target.write_bytes(b"abc\r\n" * 12_345 + b"end")
    assert dispatch(build_tools(tmp_path), "bash", {"command": "wc -l input.txt"}) == "12345"


def test_bash_tail_limits() -> None:
    """截断 Bash 输出时保留尾部，显式提示省略，避免切断 UTF-8。"""
    tail = _bash_tail(b"hide\n" + b"line\n" * 1999 + b"last\n")
    assert "截断" in tail and "hide" not in tail and tail.endswith("last")
    assert tail.count("line") == 1999
    long = _bash_tail(("😀" * 50_000 + "END").encode())
    assert long.endswith("END") and "�" not in long
    assert len(long.partition("\n")[2].encode()) <= MAX_OUTPUT_BYTES


def test_search_all_pages(tmp_path: Path, monkeypatch) -> None:
    """核对跨块、超长行和第一页之外的搜索，拒绝把 read 的提示当成命中。"""
    target = tmp_path / "data.md"
    target.write_bytes(("空\n" * 2300 + "X" * 55_000 + "目标\n真目标\n目标").encode())
    tools = build_tools(tmp_path)
    engine = s07.setup(tools, argparse.Namespace(serial=False, read_only=True))
    monkeypatch.setattr(text_files, "CHUNK_BYTES", 11)
    args = {"path": target.name, "query": "目标"}
    whole = dispatch(tools, "search", args)
    assert "2301  X" in whole and "此行已截断" in whole
    assert "2302  真目标\n2303  目标" in whole
    assert "搜索结果已截断" not in dispatch(tools, "search", {**args, "limit": 3})
    assert "搜索结果已截断" in dispatch(tools, "search", {**args, "limit": 2})
    assert "没有匹配行" in dispatch(tools, "search", {**args, "query": "offset="})
    monkeypatch.setattr(text_files, "CHUNK_BYTES", 4096)
    events = []

    async def observe(event):
        events.append(event)

    call = ToolCall("s", "search", args)
    result = asyncio.run(engine.execute([call], tools, 1, observe))[0]
    assert result == ToolResult("s", whole.rstrip())
    assert "".join(e.delta for e in events) == whole


def test_async_read_and_resume(tmp_path: Path) -> None:
    """两次工具决策携带 offset 和 limit，流式循环按 ID 记录真实结果。"""
    (tmp_path / "p.txt").write_bytes(b"abc\ndef\nghi")
    provider = Scripted(
        [ToolCall("1", "read", {"path": "p.txt", "limit": 1})],
        [ToolCall("2", "read", {"path": "p.txt", "offset": 2, "limit": 2})],
        [Text("完成")],
    )
    agent = Agent(provider, build_tools(tmp_path))
    asyncio.run(agent.prompt("读完"))
    assert "offset=2" in provider.requests[1][-1].text
    assert provider.requests[2][-1] == ToolResult("2", "def\nghi")


def test_cancel_during_scan(tmp_path: Path, monkeypatch) -> None:
    """等待扫描开始才取消，验证执行器将信号传给同步工具且运行可以继续。"""
    (tmp_path / "p.txt").write_bytes(b"abc" * 100_000)
    started = threading.Event()
    original = text_files.text_chunks

    def paused(target, *, cancelled):
        started.set()
        for _ in range(500):
            if cancelled():
                break
            threading.Event().wait(0.01)
        yield from original(target, cancelled=cancelled)

    monkeypatch.setattr(text_files, "text_chunks", paused)
    provider = Scripted([ToolCall("a", "read", {"path": "p.txt"})], [Text("重新规划")])
    agent = Agent(provider, build_tools(tmp_path))

    async def scenario():
        task = asyncio.create_task(agent.prompt("开始"))
        assert await asyncio.to_thread(started.wait, 3)
        assert agent.abort()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert agent.state.messages[-1] == ToolResult("a", "读取已取消。", True)
        assert await agent.continue_() == "重新规划"

    asyncio.run(scenario())
