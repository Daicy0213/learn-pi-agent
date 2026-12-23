"""从章节入口和命令行验证第三阶段的独立实验及跨进程恢复。"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mini_pi.ai import Text, UserMessage
from mini_pi.core.replay import Scripted
from mini_pi.session.agent_session import AgentSession
from mini_pi.session.cli import command, run_lesson
from mini_pi.session.compaction import Budget
from mini_pi.session.context import Prompt, record
from mini_pi.session.manager import SessionManager
from mini_pi.workspace import ROOT


@pytest.mark.parametrize(
    ("stage", "result"),
    [
        (8, "请求含临时备注 False"),
        (9, "恢复时的末条消息 user"),
        (10, "活动路径包含方案 A False"),
        (11, "增量请求包含旧摘要 True"),
    ],
)
def test_offline(stage, result, monkeypatch, capsys, tmp_path) -> None:
    """每章使用不带密钥的离线实验，不依赖全局配置。"""
    from s08_context_engineering import code as s08
    from s09_session_persistence import code as s09
    from s10_session_tree import code as s10
    from s11_context_compaction import code as s11

    lesson = [s08, s09, s10, s11][stage - 8]
    monkeypatch.setattr("mini_pi.workspace.ROOT", tmp_path)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["code.py", "--events", "--demo"])
    run_lesson(stage, lesson.PROMPT, lesson.demo)
    output = capsys.readouterr().out
    assert result in output and "message_end" in output


@pytest.mark.parametrize("explicit", [True, False])
def test_preview_and_resume_across_processes(tmp_path: Path, explicit: bool) -> None:
    """从显式指定的工作区或当前目录查找最近会话，另开进程恢复并离线退出。"""
    m = SessionManager(tmp_path, tmp_path / "sessions")
    m.append_message(record(UserMessage("待处理")))
    (tmp_path / "AGENTS.md").write_text("局部规则", encoding="utf-8")
    entry = [sys.executable, str(ROOT / "s09_session_persistence" / "code.py")]
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "DEEPSEEK_API_KEY": "offline",
        "LLM_PROVIDER": "deepseek",
        "LLM_PROTOCOL": "chat",
    }
    initial = m.file.read_bytes()
    preview = subprocess.run(
        [*entry, "--session", str(m.file), "--show-context"],
        env=env,
        capture_output=True,
        check=True,
        encoding="utf-8",
    )
    assert "局部规则" in preview.stdout
    workspace = ["--workspace", str(tmp_path)] if explicit else []
    result = subprocess.run(
        [*entry, *workspace, "--session-dir", str(m.directory), "--continue"],
        cwd=None if explicit else tmp_path,
        input="/session\nexit\n",
        env=env,
        capture_output=True,
        check=True,
        encoding="utf-8",
    )
    assert m.leaf_id in result.stdout and m.file.read_bytes() == initial


def test_interactive_tree_commands(tmp_path: Path, capsys) -> None:
    """树命令仅在对应章节可用，切换文件与标签操作保留工作区。"""
    m = SessionManager(tmp_path, tmp_path)
    backend = Scripted([Text("第一条")], [Text("第二条")])
    agent = AgentSession(backend, {}, m, Prompt({}, []), budget=Budget())

    async def scenario():
        await agent.prompt("第一问")
        base = m.leaf_id
        await agent.prompt("第二问")
        user = m.by_id[m.leaf_id]["parentId"]
        assert not await command(agent, 9, "/tree", "")
        for name, arg in [
            ("/label", base + " 起点"),
            ("/tree", ""),
            ("/tokens", ""),
            ("/tree", user),
            ("/fork", user),
            ("/fork-at", base),
            ("/clone", ""),
            ("/session", ""),
        ]:
            assert await command(agent, 11, name, arg)
        assert agent.manager.file != m.file and agent.manager.cwd == tmp_path

    asyncio.run(scenario())
    output = capsys.readouterr().out
    assert "起点" in output and "待修改（未发送） 第二问" in output
