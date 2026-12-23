"""显式运行 -m live，使用独立样例和 DeepSeek 验证第四、第五阶段真实命令入口。"""

import json
import shutil
import subprocess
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


def test_rpc_live(tmp_path: Path) -> None:
    """向独立的 S16 进程提交一个读取任务，核对 RPC 事件、持久记录及用量信号。"""
    shutil.copyfile(EXAMPLE, tmp_path / EXAMPLE.name)
    command = [
        sys.executable,
        "-X",
        "utf8",
        "-m",
        "s16_architecture.code",
        "--provider",
        "deepseek",
        "--protocol",
        "chat",
        "--mode",
        "rpc",
        "--workspace",
        str(tmp_path),
        "--agent-dir",
        str(tmp_path / "config"),
        "--session-dir",
        str(tmp_path / "sessions"),
        "--tools",
        "read",
        "--no-context-files",
        "--no-prompt-templates",
        "--no-skills",
        "--read-only",
    ]
    request = {"id": "p", "type": "prompt", "message": "用 read 读取 shipping.py，答出函数名。"}
    result = subprocess.run(
        command,
        input=json.dumps(request).encode() + b"\n",
        capture_output=True,
        timeout=100,
        check=True,
    )
    rows = [json.loads(raw) for raw in result.stdout.split(b"\n") if raw]
    assert rows[0] == {
        "id": "p",
        "type": "response",
        "command": "prompt",
        "success": True,
        "data": {"disposition": "started"},
    }
    assert rows[-1] == {"type": "agent_settled", "aborted": False}
    assert rows[-2]["type"] == "agent_end" and rows[-2]["status"] == "ok"
    messages = rows[-2]["messages"]
    assert any(
        m["role"] == "toolResult" and m["toolName"] == "read" and not m["isError"]
        for m in messages
    )
    tokens = sum(m["usage"]["totalTokens"] for m in messages if m["role"] == "assistant")
    assert tokens > 0 and f"'total': {tokens}," in result.stderr.decode()
    (path,) = (tmp_path / "sessions").rglob("*.jsonl")
    saved = SessionManager.open(path).messages()
    assert [m["content"] for m in saved] == [m["content"] for m in messages]
