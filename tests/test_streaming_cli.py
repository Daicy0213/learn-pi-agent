"""第二阶段的命令行契约。使用临时目录，保证离线回放既不读取密钥也不访问真实服务。"""

import shutil
import sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from mini_pi.ai import Text, UserMessage
from mini_pi.core import console
from mini_pi.core.replay import Scripted
from mini_pi.workspace import EXAMPLE
from s04_streaming_events import code as s04
from s05_stateful_agent import code as s05
from s06_steering_followup import code as s06
from s07_tool_execution import code as s07


@pytest.mark.parametrize(
    ("lesson", "flags", "expected"),
    [
        (s04, [], "最终历史 4 条"),
        (s05, [], "模型收到 3 次请求"),
        (s06, [], "请求 3 看见的用户消息"),
        (s04, ["--read-only"], "工具 read\n"),
        (s05, ["--read-only"], "工具 read\n"),
        (s06, ["--read-only"], "工具 read\n"),
        (s07, ["--serial"], "['s', 'r', 'w', 'v']"),
        (s07, ["--read-only"], "只读模式禁止写入"),
    ],
)
def test_chapter_demo(tmp_path: Path, monkeypatch, capsys, lesson, flags, expected) -> None:
    """各章运行演示，按 flags 检查预期事件和临时文件，配置读取被禁止。"""
    shutil.copyfile(EXAMPLE, tmp_path / EXAMPLE.name)
    monkeypatch.setattr(sys, "argv", ["code.py", "--demo", "--events", *flags])
    monkeypatch.setattr(console, "new_workspace", lambda folder: tmp_path)
    monkeypatch.setattr(console, "settings", Mock(side_effect=AssertionError))
    lesson.main()
    output = capsys.readouterr().out
    assert "agent_end" in output and expected in output
    assert (tmp_path / "notes.md").exists() == ("--serial" in flags)


@pytest.mark.parametrize("flags", [["--prompt"], ["--prompt", "问题"], ["--workspace", "."]])
def test_incompatible_demo(monkeypatch, flags) -> None:
    """避免误将离线演示用于自定义问题或真实目录。"""
    monkeypatch.setattr(sys, "argv", ["code.py", "--demo", *flags])
    with pytest.raises(SystemExit) as exc:
        s07.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("lesson", [s04, s05, s06, s07])
@pytest.mark.parametrize("user_input", [None, "自由问题"])
def test_single_prompt(tmp_path: Path, monkeypatch, lesson, user_input) -> None:
    """对每章验证 --prompt 及自选 user_input 只提交一次且不等待输入。"""
    flags = [user_input] if user_input else []
    monkeypatch.setattr(
        sys, "argv", ["code.py", "--workspace", str(tmp_path), "--prompt", *flags]
    )
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("LLM_PROTOCOL", "chat")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    provider = Scripted([Text("完成")])
    monkeypatch.setattr(console, "open_stream_provider", lambda config: nullcontext(provider))
    monkeypatch.setattr("builtins.input", Mock(side_effect=AssertionError))
    lesson.main()
    assert provider.requests == [[UserMessage(user_input or lesson.PROMPT)]]


@pytest.mark.parametrize("lesson", [s04, s05, s06, s07])
def test_interactive_entry(tmp_path: Path, monkeypatch, lesson, capsys) -> None:
    """不传任务即进入交互。检查当前工作目录、状态命令以及退出时等待本次运行。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["code.py"])
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("LLM_PROTOCOL", "chat")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    provider = Scripted([Text("完成")])
    monkeypatch.setattr(console, "open_stream_provider", lambda config: nullcontext(provider))
    commands = iter(["自由问题", "exit"] if lesson is s04 else ["/status", "自由问题", "exit"])

    async def read():
        return next(commands)

    monkeypatch.setattr(console, "_input", read)
    lesson.main()
    output = capsys.readouterr().out
    assert str(tmp_path) in output and "完成" in output
    assert ("待完成工具" in output) == (lesson is not s04)
    assert provider.requests == [[UserMessage("自由问题")]]
