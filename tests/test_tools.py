"""S02 · 本地工具的输入、执行范围和文件操作测试。"""

import shutil
from pathlib import Path

import pytest

from mini_pi.tools import MAX_BYTES, build_tools, dispatch
from mini_pi.workspace import EXAMPLE


def test_edit_and_read(tmp_path: Path) -> None:
    """在临时目录修复比较符，校验换行和其余字节保持不变。"""
    tools = build_tools(tmp_path)
    args = {"path": EXAMPLE.name}
    source = EXAMPLE.read_text(encoding="utf-8").replace("\n", "\r\n")
    dispatch(tools, "write", {**args, "content": source})
    dispatch(tools, "edit", {**args, "old": "> 100", "new": ">= 100"})
    assert dispatch(tools, "read", args) == source.replace("> 100", ">= 100")


@pytest.mark.parametrize("old", ["", "missing", "a", "aa"])
def test_edit_requires_unique_match(tmp_path: Path, old: str) -> None:
    """old 为空、缺失、重复或重叠时，临时文件保持原样。"""
    tools = build_tools(tmp_path)
    target = tmp_path / "a.md"
    target.write_text("aaa", encoding="utf-8")
    with pytest.raises(ValueError, match="恰好匹配一次"):
        dispatch(tools, "edit", {"path": target.name, "old": old, "new": "b"})
    assert target.read_bytes() == b"aaa"


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("unknown", {}),
        ("read", []),
        ("read", {}),
        ("read", {"path": 1}),
        ("read", {"path": "a.py", "other": "b"}),
        ("write", {"path": "../out.txt", "content": "bad"}),
        ("write", {"path": "C:\\out.txt", "content": "bad"}),
        ("write", {"path": ".env", "content": "bad"}),
        ("write", {"path": "big.md", "content": "字" * (MAX_BYTES // 3 + 1)}),
        ("bash", {"command": "ls && pwd"}),
        ("bash", {"command": "wc -l a.py ; pwd"}),
        ("bash", {"command": "wc -l ../outside.txt"}),
    ],
)
def test_reject_invalid_request(tmp_path: Path, name: str, args: object) -> None:
    """在空目录里拒绝未注册的 name 和不符合约束的 args。"""
    with pytest.raises(ValueError):
        dispatch(build_tools(tmp_path), name, args)
    assert not list(tmp_path.iterdir())


def test_write_does_not_overwrite(tmp_path: Path) -> None:
    """重复创建临时文件时返回可恢复的错误。"""
    tools = build_tools(tmp_path)
    dispatch(tools, "write", {"path": "a.txt", "content": "first"})
    with pytest.raises(ValueError, match="已存在"):
        dispatch(tools, "write", {"path": "a.txt", "content": "second"})
    assert (tmp_path / "a.txt").read_bytes() == b"first"


def test_bash(tmp_path: Path) -> None:
    """在包含样例的临时目录里实际运行三条只读命令。"""
    shutil.copyfile(EXAMPLE, tmp_path / EXAMPLE.name)
    tools = build_tools(tmp_path)
    assert dispatch(tools, "bash", {"command": "pwd"}).endswith(tmp_path.name)
    assert dispatch(tools, "bash", {"command": "ls"}) == EXAMPLE.name
    lines = dispatch(tools, "bash", {"command": "wc -l shipping.py"})
    assert int(lines.split()[0]) == EXAMPLE.read_bytes().count(b"\n")
    (tmp_path / "data.txt").write_bytes(b"one\ntwo")
    assert dispatch(tools, "bash", {"command": "wc -l data.txt"}) == "1"
