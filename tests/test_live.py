"""显式选择 pytest -m live 才调用 DeepSeek。每个协议在独立样例副本运行章节入口。"""

import shutil
import sys
from pathlib import Path

import pytest

from mini_pi.workspace import EXAMPLE
from s01_agent_loop import code as s01
from s02_tool_use import code as s02
from s03_llm_abstraction import code as s03

pytestmark = pytest.mark.live


@pytest.mark.parametrize("protocol", ["chat", "messages"])
@pytest.mark.parametrize("lesson", [s01, s02, s03], ids=["read", "fix", "report"])
def test_lesson_cli(tmp_path: Path, lesson, protocol: str, monkeypatch, capsys) -> None:
    """验证每个真实入口的工具调用与结果。服务和协议显式指定，写入限测试目录。"""
    target = tmp_path / EXAMPLE.name
    shutil.copyfile(EXAMPLE, target)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "code.py",
            "--workspace",
            str(tmp_path),
            "--provider",
            "deepseek",
            "--protocol",
            protocol,
            "--prompt",
        ],
    )
    lesson.main()
    output = capsys.readouterr().out
    assert "read [" in output
    if lesson is s01:
        assert target.read_bytes() == EXAMPLE.read_bytes()
        assert "8" in output.split("轮 · 回答")[-1] or "八" in output.split("轮 · 回答")[-1]
    elif lesson is s02:
        assert target.read_bytes() == EXAMPLE.read_bytes().replace(b"> 100", b">= 100")
    else:
        report = (tmp_path / "report.md").read_text(encoding="utf-8")
        assert all(amount in report for amount in ("99", "100", "101"))
