"""显式运行 -m live，使用独立样例和 DeepSeek 验证第四、第五阶段真实命令入口。"""

import shutil
import sys
from pathlib import Path

import pytest

from mini_pi.session.manager import SessionManager
from mini_pi.workspace import EXAMPLE
from s12_skills import code as s12
from s13_extension_system import code as s13
from s14_building_extensions import code as s14
from s15_mini_pi import code as s15
from s16_architecture import code as s16

pytestmark = pytest.mark.live


@pytest.mark.parametrize(
    ("lesson", "protocol"),
    [
        (s12, "chat"),
        (s12, "messages"),
        (s13, "messages"),
        (s14, "chat"),
        (s15, "chat"),
        (s15, "messages"),
        (s16, "messages"),
    ],
)
def test_application_live(lesson, protocol, tmp_path: Path, monkeypatch, capsys) -> None:
    """在 tmp_path 使用 protocol 运行 lesson，按落盘证据验证技能、委派与跨轮反馈。"""
    shutil.copyfile(EXAMPLE, tmp_path / EXAMPLE.name)
    args = [
        "code.py",
        "--provider",
        "deepseek",
        "--protocol",
        protocol,
        "--workspace",
        str(tmp_path),
        "--agent-dir",
        str(tmp_path / "config"),
        "--session-dir",
        str(tmp_path / "sessions"),
        "--no-context-files",
        "--prompt",
    ]
    if lesson != s12:
        args.append("--no-skills")
    if lesson != s15:
        args.append("--read-only")
    monkeypatch.setattr(sys, "argv", args)
    lesson.main()
    out = capsys.readouterr().out
    (log,) = (tmp_path / "sessions").rglob("*.jsonl")
    history = SessionManager.open(log).messages()
    results = [m for m in history if m["role"] == "toolResult" and not m["isError"]]
    evidence = "\n".join(m["content"][0]["text"] for m in results)
    names = {m["toolName"] for m in results}
    assert history[-1]["role"] == "assistant"
    assert (tmp_path / EXAMPLE.name).read_bytes() == EXAMPLE.read_bytes()
    if lesson == s12:
        assert "# 边界审查" in evidence and "subtotal > 100" in evidence
    elif lesson == s14:
        assert "subagent" in names and "scout" in evidence
    else:
        assert {"outline", "read"} <= names and "shipping_fee" in evidence
        if lesson == s15:
            report = (tmp_path / "review.md").read_text(encoding="utf8")
            assert "write" in names and "100" in report and report in evidence
        if lesson == s16:
            assert "模型请求" in out and "回执提交顺序" in out
