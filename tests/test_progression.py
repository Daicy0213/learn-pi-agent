"""验证前三章的实际入口、工具检查和所有阶段共用的工作目录选择。"""

import json
import sys
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mini_pi import options, workspace
from mini_pi.session.cli import _options, _session
from s01_agent_loop import code as s01
from s01_agent_loop.demo import _response
from s02_tool_use import code as s02
from s03_llm_abstraction import code as s03


def _chat(monkeypatch, *responses):
    client = Mock()
    snapshots = []
    sequence = iter(responses)

    def create(**request):
        snapshots.append(deepcopy(request))
        return next(sequence)

    client.chat.completions.create.side_effect = create
    monkeypatch.setattr(s01, "OpenAI", lambda **kw: nullcontext(client))
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("LLM_PROTOCOL", "chat")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    return snapshots


@pytest.mark.parametrize(
    ("argv", "sample"),
    [
        ([], False),
        (["--prompt", "任意内容"], False),
        (["--prompt", "案例"], False),
        (["案例"], False),
        (["--prompt"], True),
        (["--demo"], True),
        (["--workspace", ".", "--prompt"], False),
    ],
)
@pytest.mark.parametrize("stage", [1, 4, 9, 11])
def test_workdir(stage, argv, sample, tmp_path, monkeypatch) -> None:
    """只有无显式目录的内置案例和离线 demo 使用副本，文本相同的自选问题沿用 cwd。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workspace, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["code.py", *argv])
    args = options.parse_args(
        "案例",
        streaming=stage >= 4,
        demo=stage == 1,
        configure=(lambda p: _options(p, stage)) if stage >= 9 else None,
    )
    folder = (
        _session(args).cwd
        if stage >= 9 and not args.demo
        else workspace.new_workspace(args.workspace)
    )
    if sample:
        assert folder.parent == tmp_path / ".work"
        assert (folder / "shipping.py").read_bytes() == workspace.EXAMPLE.read_bytes()
    else:
        assert folder == tmp_path and not (tmp_path / ".work").exists()


@pytest.mark.parametrize("lesson", [s01, s02, s03])
def test_no_key_demo(lesson, tmp_path, monkeypatch, capsys) -> None:
    """在新目录启动无密钥回放。只有 S02 修改案例，当前目录中的同名文件保持不变。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(workspace, "ROOT", tmp_path)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    original = tmp_path / "shipping.py"
    original.write_bytes(b"preserve")
    monkeypatch.setattr(sys, "argv", ["code.py", "--demo"])
    lesson.main()
    (sample,) = (tmp_path / ".work").glob("*/shipping.py")
    assert (b"subtotal >= 100" in sample.read_bytes()) == (lesson is s02)
    assert original.read_bytes() == b"preserve" and "read [" in capsys.readouterr().out


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_s01_raw_round_trip(tmp_path, monkeypatch, newline) -> None:
    """检查声明与工具调用、逐次请求快照和跨任务历史，不加载后续章节的统一接口。"""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "test.md").write_bytes(newline.join("甲乙丙").encode("utf-8"))
    monkeypatch.setattr(sys, "argv", ["code.py"])
    monkeypatch.setattr("builtins.input", Mock(side_effect=["读取", "继续", "exit"]))
    snapshots = _chat(
        monkeypatch,
        _response(1, "read", {"path": "test.md", "offset": 2, "limit": 1}),
        _response(2),
        _response(3),
    )
    s01.main()
    first, second, third = snapshots
    assert first["tools"] == [{"type": "function", "function": s01.READ}]
    assert first["messages"] == [{"role": "user", "content": "读取"}]
    _, call, result = second["messages"]
    assert call["tool_calls"][0]["id"] == result["tool_call_id"] == "call_1"
    assert (
        result["content"].startswith("乙" + newline[:-1] + "\n\n")
        and "offset=3" in result["content"]
    )
    assert third["messages"][-1]["content"] == "继续" and len(third["messages"]) == 5


@pytest.mark.parametrize(
    ("name", "extra"),
    [
        ("write", {}),
        ("read", {"folder": "outside"}),
        ("read", {"limit": True}),
        ("read", {"offset": 0}),
        ("read", {"limit": None}),
        ("read", {"path": "../private.md"}),
    ],
)
def test_s01_check_before_io(tmp_path, name, extra, monkeypatch) -> None:
    """拒绝未开放的工具、错误字段或越界路径，验证失败发生在读文件之前。"""
    read = Mock(side_effect=AssertionError)
    monkeypatch.setattr(s01, "read_page", read)
    with pytest.raises(ValueError):
        s01.execute_read(tmp_path, name, {"path": "x.md", **extra})
    read.assert_not_called()


def test_s01_requires_named_arguments(tmp_path) -> None:
    """直接调用执行函数时，数组不能代替具名参数对象。"""
    with pytest.raises(ValueError, match="JSON 对象"):
        s01.execute_read(tmp_path, "read", ["main.py"])


def test_s03_read_only_replay(tmp_path, monkeypatch, capsys) -> None:
    """离线模式也应按启动参数缩小工具集合。"""
    monkeypatch.setattr(workspace, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["code.py", "--demo", "--read-only"])
    s03.main()
    output = capsys.readouterr().out
    assert "1 项工具声明" in output and "True" in output


@pytest.mark.parametrize("restricted", [False, True])
def test_s02_current_dir_and_gate(tmp_path, restricted, monkeypatch) -> None:
    """自定义提示在 cwd 写入，受限模式不声明也不执行写操作，即便模型伪造调用。"""
    monkeypatch.chdir(tmp_path)
    flags = ["--read-only"] if restricted else []
    monkeypatch.setattr(sys, "argv", ["code.py", *flags, "--prompt", s02.PROMPT])
    history = _chat(
        monkeypatch, _response(1, "write", {"path": "note.txt", "content": "ok"}), _response(2)
    )
    s02.main()
    declared = [t["function"]["name"] for t in history[0]["tools"]]
    assert declared == (["read"] if restricted else ["read", "write", "edit", "bash"])
    assert (tmp_path / "note.txt").exists() != restricted
    assert history[1]["messages"][-1]["content"].startswith("错误：") == restricted
    assert not (tmp_path / ".work").exists()


def test_s02_bad_batch_before_write(tmp_path, monkeypatch) -> None:
    """同一批的第二个调用含坏 JSON 时，第一个合法调用也不能提前写入。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["code.py", "--prompt", "写入"])
    batch = _response(1, "write", {"path": "note.txt", "content": "ok"})
    bad = _response(2, "read", {"path": "note.txt"}).choices[0].message.tool_calls[0]
    bad.function.arguments = "{"
    batch.choices[0].message.tool_calls.append(bad)
    _chat(monkeypatch, batch)
    with pytest.raises(SystemExit, match="JSON"):
        s02.main()
    assert not (tmp_path / "note.txt").exists()


def test_s03_same_registration(tmp_path) -> None:
    """S02 提供本地执行，S03 仅编码声明，确保两个协议看到同样的 Schema。"""
    registry = s02.build_tools(tmp_path)
    client = Mock()
    client.chat.completions.create.return_value = _response(1)
    s03.agent_loop(s03.ChatCompletions(client, "demo"), [s03.UserMessage("hi")], registry)
    declarations = client.chat.completions.create.call_args.kwargs["tools"]
    json.dumps(declarations)
    client.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn", content=[SimpleNamespace(type="text", text="ok")]
    )
    s03.agent_loop(s03.Messages(client, "demo"), [s03.UserMessage("hi")], registry)
    blocks = client.messages.create.call_args.kwargs["tools"]
    schema = {name: tool.parameters() for name, tool in registry.items()}
    assert {
        item["function"]["name"]: item["function"]["parameters"] for item in declarations
    } == schema
    assert {item["name"]: item["input_schema"] for item in blocks} == schema
