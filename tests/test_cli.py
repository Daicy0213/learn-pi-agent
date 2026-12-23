"""通过真实的参数解析、输入循环和工具执行验证交互行为，模型只用离线回复。"""

import sys
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from mini_pi import cli
from mini_pi.ai import AssistantMessage, Text, ToolCall, ToolResult, UserMessage
from mini_pi.loop import agent_loop
from mini_pi.tools import build_tools
from s01_agent_loop.code import agent_loop as read_loop


def _terminal(monkeypatch, args, inputs, *replies):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("LLM_PROTOCOL", "chat")
    monkeypatch.setattr(sys, "argv", ["code.py", *args])
    monkeypatch.setattr("builtins.input", Mock(side_effect=inputs))
    provider = Mock()
    provider.complete.side_effect = replies
    monkeypatch.setattr(cli, "open_provider", lambda config: nullcontext(provider))
    return provider


@pytest.mark.parametrize(
    ("args", "expected"),
    [(["--prompt"], "案例"), (["--prompt", "自选"], "自选"), (["旧用法"], "旧用法")],
)
def test_single(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, args, expected) -> None:
    """给定 args 在临时目录单次运行，确认传给模型的文本是 expected。"""
    provider = _terminal(
        monkeypatch, [*args, "--workspace", str(tmp_path)], [], AssistantMessage((Text("ok"),))
    )
    cli.run_cli(read_loop, "案例", read_only=True)
    messages, specs = provider.complete.call_args.args
    assert messages[0] == UserMessage(expected)
    assert [spec.name for spec in specs] == ["read"]
    assert provider.complete.call_count == 1


@pytest.mark.parametrize("end", [" exit ", "QUIT", "/exit", EOFError()])
def test_no_task(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, end) -> None:
    """空行和不同退出输入 end 不应发送模型请求。"""
    provider = _terminal(monkeypatch, ["--workspace", str(tmp_path)], [" ", end])
    cli.run_cli(agent_loop, "示例")
    provider.complete.assert_not_called()


def test_follow_up(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """两次输入共享当前目录、先前的回答和工具结果。"""
    monkeypatch.chdir(tmp_path)
    folder = Mock(return_value=tmp_path)
    monkeypatch.setattr(cli, "new_workspace", folder)
    create = ToolCall("w", "write", {"path": "note.txt", "content": "violet"})
    read = ToolCall("r", "read", {"path": "note.txt"})
    provider = _terminal(
        monkeypatch,
        [],
        ["记录", "再读", "exit"],
        AssistantMessage((create,)),
        AssistantMessage((Text("已保存"),)),
        AssistantMessage((read,)),
        AssistantMessage((Text("violet"),)),
    )
    cli.run_cli(agent_loop, "案例")
    folder.assert_called_once_with(tmp_path)
    assert provider.complete.call_count == 4
    messages, _ = provider.complete.call_args.args
    assert messages[0] == UserMessage("记录")
    assert messages[2].call_id == "w"
    assert messages[3].text == "已保存"
    assert messages[4] == UserMessage("再读")
    assert messages[6] == ToolResult("r", "violet")
    assert (tmp_path / "note.txt").read_bytes() == b"violet"


def test_incomplete_history(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """单次响应解析失败时，下一次提问仍可使用先前完成的历史。"""
    provider = _terminal(
        monkeypatch,
        [],
        ["成功", "失败", "继续", "exit"],
        AssistantMessage((Text("完成"),)),
        RuntimeError("截断"),
        AssistantMessage((Text("好"),)),
    )
    cli.interact(agent_loop, provider, build_tools(tmp_path))
    messages, _ = provider.complete.call_args.args
    assert [m.text for m in messages] == ["成功", "完成", "继续", "好"]


def test_custom_workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """S01 可以在指定目录读取不同名称的 UTF-8 文件，但拒绝写入。"""
    (tmp_path / "规则.txt").write_text("测试", encoding="utf-8")
    calls = (
        ToolCall("r", "read", {"path": "规则.txt"}),
        ToolCall("w", "write", {"path": "bad.txt", "content": "no"}),
    )
    provider = _terminal(
        monkeypatch,
        ["--workspace", str(tmp_path), "--prompt", "任意文件"],
        [],
        AssistantMessage(calls),
        AssistantMessage((Text("读完"),)),
    )
    cli.run_cli(read_loop, "示例", read_only=True)
    messages, _ = provider.complete.call_args.args
    assert messages[2] == ToolResult("r", "测试")
    assert messages[3].is_error
    assert not (tmp_path / "bad.txt").exists()


def test_bad_options(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """同时提供两种任务或使用失效目录时，在模型请求之前终止。"""
    for args in (["任务", "--prompt"], ["--workspace", str(tmp_path / "missing")]):
        provider = _terminal(monkeypatch, args, [])
        with pytest.raises(SystemExit):
            cli.run_cli(agent_loop, "案例")
        provider.complete.assert_not_called()
