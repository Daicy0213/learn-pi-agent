"""S08–S11 · 跨过事件、应用消息、协议和持久层检查同一份证据。"""

import asyncio
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest

from mini_pi.ai import AssistantMessage, Text, ToolCall, ToolResult, ToolSpec, UserMessage
from mini_pi.ai.types import Usage
from mini_pi.core.replay import Scripted
from mini_pi.tools import build_tools
from s08_context_engineering import code as s08
from s08_context_engineering.messages import SystemMessage, convert_to_llm, record
from s08_context_engineering.pipeline import prepare_request
from s08_context_engineering.resources import Prompt
from s08_context_engineering.system import normalize_context, resolve_transcript, system_state
from s08_context_engineering.templates import (
    discover_templates,
    expand_template,
    parse_args,
    substitute,
)
from s09_session_persistence.code import AgentSession
from s09_session_persistence.manager import SessionManager as Log
from s10_session_tree.code import AgentSession as TreeAgent
from s10_session_tree.tree import SessionManager as Tree
from s11_context_compaction.compaction import Budget, compact, measure
from s11_context_compaction.projection import SessionManager as Journal


def test_system_deltas_and_request_boundary():
    """增量保留原位到协议边界。覆盖同名工具、删除分节和强制正文互不干扰。"""
    read = ToolSpec("read", "旧", {})
    changed = ToolSpec("read", "新", {})
    rows = [
        record(SystemMessage("甲", {"rules": "旧", "note": "补充"}, (read,), timestamp=12)),
        record(UserMessage("问题")),
        record(SystemMessage("乙", {"rules": "新", "note": None}, (changed,), ("read",))),
    ]
    assert rows[-1]["toolsRemoved"] == [{"name": "read"}]
    assert system_state(rows)["timestamp"] == 12
    visible = asyncio.run(prepare_request(rows))
    assert visible == convert_to_llm(rows)
    assert resolve_transcript(visible, mid_system=True).messages == visible
    assert normalize_context(visible, prompt="前言")[1:] == visible
    request = resolve_transcript(visible)
    assert len(request.messages) == 2
    assert request.messages[0].text == "甲\n\n乙\n\n新"
    assert request.tools == [changed]
    override = resolve_transcript(asyncio.run(prepare_request(rows, force="临时")))
    assert override.tools == [changed] and override.messages[0].text == "临时"
    assert rows[0]["sections"]["rules"] == "旧"


@pytest.mark.parametrize("disk", [False, True])
def test_event_commit_and_request_snapshot(tmp_path: Path, disk: bool):
    """观察真实 read 的两种结束事件，检查日志顺序与模型看到的副本。"""
    (tmp_path / "a.txt").write_text("真实证据", encoding="utf8")
    provider = Scripted(
        [ToolCall("r", "read", {"path": "a.txt"})], [Text("完成")], [Text("再见")]
    )
    prompt = Prompt({"rules": "初始"}, [])
    tools = build_tools(tmp_path, read_only=True)

    async def transform(rows):
        for row in rows:
            if row["role"] == "toolResult":
                row["content"][0]["text"] = "简写"
        return [row for row in rows if row["role"] != "custom"]

    if disk:
        log = Log(tmp_path, tmp_path / "log")
        agent = AgentSession(provider, tools, log, prompt, transform=transform)
    else:
        agent = s08.ContextAgent(provider, tools, prompt, transform=transform)
    agent.add_context({"role": "custom", "content": "隐藏注释", "display": False})
    seen = []

    def observer(event):
        if event.type == "tool_execution_end":
            prompt.sections["rules"] = "更新"
        seen.append((event, [m["role"] for m in agent.history]))

    agent.subscribe(observer)
    asyncio.run(agent.prompt("读文件"))
    assert next(r for e, r in seen if e.type == "tool_execution_end")[-1] == "assistant"
    assert (
        next(
            r for e, r in seen if e.type == "message_end" and isinstance(e.message, ToolResult)
        )[-1]
        == "toolResult"
    )
    assert next(r for e, r in seen if e.type == "message_update")[-1] == "system"
    assert [record(m)["role"] for m in seen[-1][0].messages] == [
        "system",
        "user",
        "assistant",
        "toolResult",
        "system",
        "assistant",
    ]
    assert provider.requests[0][0].text == "初始"
    assert provider.requests[1][0].text == "更新"
    assert provider.requests[1][-1].text == "简写"
    assert "真实证据" in agent.history[4]["content"][0]["text"]
    asyncio.run(agent.prompt("继续"))
    assert sum(m["role"] == "system" for m in agent.history) == 2
    if disk:
        assert log.entries[0]["type"] == "custom_message"
        assert Log.open(log.file).messages() == agent.history


def test_templates_are_trusted_and_non_recursive(tmp_path: Path):
    """检查引号、空参数、切片、默认值、重名和项目目录信任策略。"""
    folder = tmp_path / ".pi" / "prompts"
    folder.mkdir(parents=True)
    (folder / "review.md").write_text("$1", encoding="utf8")
    assert not discover_templates(tmp_path, tmp_path)
    trusted = discover_templates(tmp_path, tmp_path, trusted=True)
    assert expand_template(trusted, '/review "a b"') == "a b"
    assert parse_args(r"""don't "" "a \"b\"" 'x y' "oops""") == [
        "don't",
        "",
        'a "b"',
        "x y",
        '"oops',
    ]
    assert substitute("${1:-空}/${@:2:2}/${5:-$1}", ["", "$3", "B", "C"]) == "空/$3 B/$1"
    assert substitute("$@|$ARGUMENTS", ["a", "b"]) == "a b|a b"
    home = tmp_path / "prompts"
    home.mkdir()
    (home / "review.md").write_text("全局", encoding="utf8")
    with pytest.warns(UserWarning, match="重名"):
        result = discover_templates(tmp_path, tmp_path, trusted=True)
    assert expand_template(result, "/review") == "全局"


@pytest.mark.parametrize("interactive", [False, True])
def test_cli_expands_once(tmp_path: Path, monkeypatch, interactive):
    """显式模板相对工作区解析，展开后的斜杠文本作为用户输入进入模型。"""
    (tmp_path / "go.md").write_text("/reset $1", encoding="utf8")
    model = Scripted([Text("完成")])
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unused")
    monkeypatch.setattr(
        "mini_pi.session.cli.open_stream_provider", lambda config: nullcontext(model)
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "code.py",
            "--workspace",
            str(tmp_path),
            "--no-context-files",
            "--no-prompt-templates",
            "--prompt-template",
            "go.md",
            "--prompt",
            "/go OK",
        ],
    )
    if interactive:
        del sys.argv[-2:]
        inputs = iter(["/prompts", "/go OK", "exit"])

        async def read():
            return next(inputs)

        monkeypatch.setattr("mini_pi.core.console._input", read)
    s08.main()
    assert model.requests[0][-1].text == "/reset OK"


def test_reopen_fork_and_compact_preserve_system(tmp_path: Path):
    """S09 写入，S10 复制，S11 压缩。系统正文只回放一次，历史文件保持原样。"""
    log = Log(tmp_path, tmp_path / "journal")
    log.append_message(record(SystemMessage("甲", timestamp=10)))
    log.append_message(record(UserMessage("原问题")))
    log.append_message(record(AssistantMessage((Text("答"),), Usage(2, 3))))
    log.append_message(record(SystemMessage("乙")))
    assert measure(log.branch_path()).trailing == 1
    log.append_message(record(UserMessage("新问题")))
    log.append_message(record(SystemMessage("保留段内更新")))
    original = log.file.read_bytes()
    copy = Tree.open(log.file).clone()
    manager = Journal.open(copy.file)
    key = asyncio.run(compact(manager, Scripted([Text("摘要")]), Budget(keep=1)))
    assert manager.by_id[key]["systemMessage"]["timestamp"] == 10
    manager.append_message(record(SystemMessage("丙")))
    history = Journal.open(copy.file).messages()
    assert system_state(history)["content"] == "甲\n\n乙\n\n保留段内更新\n\n丙"
    assert [m["role"] for m in history] == ["system", "compactionSummary", "user", "system"]
    assert log.file.read_bytes() == original


def test_runtime_reconciles_tools_before_next_input(tmp_path: Path):
    """恢复时以本地工具为准，删除声明必须先于新问题，强制指令只影响请求。"""
    manager = Log(tmp_path, tmp_path / "log")
    original = AgentSession(
        Scripted([Text("完成")]),
        build_tools(tmp_path, read_only=True),
        manager,
        Prompt({"rules": "正常"}, []),
    )
    asyncio.run(original.prompt("开始"))
    initial = manager.messages()[0]
    declared = {t["name"] for t in initial["toolsAdded"]}
    assert "read" in declared

    class Capture(Scripted):
        """记录第二次运行传到实际模型的工具名。"""

        async def stream(self, messages, tools):
            """确认后端收到空注册表，再回放预期文本。"""
            assert not tools
            async for item in super().stream(messages, tools):
                yield item

    model = Capture([Text("已切换")], [Text("结束")])
    agent = AgentSession(model, {}, Log.open(manager.file), Prompt({}, [], "临时规则"))
    asyncio.run(agent.prompt("换环境"))
    asyncio.run(agent.prompt("继续"))
    records = agent.history
    assert [m["role"] for m in records[3:]] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert {ref["name"] for ref in records[3]["toolsRemoved"]} == declared
    assert system_state(records)["sections"] == {"rules": "正常"}
    assert all(request[0].text == "临时规则" for request in model.requests)
    assert "临时规则" not in manager.file.read_text(encoding="utf8")


def test_navigation_rolls_back_invalid_target(tmp_path: Path):
    """目标路径无法解码时保留原叶节点、运行视图和活动路径。"""
    tree = Tree(tmp_path)
    root = tree.append_message(record(UserMessage("共同目标")))
    broken = tree.append_message({"role": "assistant", "content": [{"type": "image"}]})
    tree.branch(root)
    good = tree.append_message(record(AssistantMessage((Text("原来的回答"),))))
    agent = TreeAgent(Scripted(), {}, tree, Prompt({}, []))
    before = agent.state.messages.copy()
    with pytest.raises(ValueError, match="内容块"):
        asyncio.run(agent.navigate(broken))
    assert tree.leaf_id == good and agent.state.messages == before
    assert tree.branch_path()[-1]["id"] == good


def test_earlier_cli_can_reopen_checkpoint(tmp_path: Path, monkeypatch):
    """较早章节显式打开含检查点的文件时，应按原格式恢复，避免重复发送历史。"""
    from s09_session_persistence import code as s09

    journal = Journal(tmp_path, tmp_path / "log")
    journal.append_message(record(UserMessage("已总结的原文")))
    journal.append_message(record(AssistantMessage((Text("旧答案"),))))
    tail = journal.append_message(record(UserMessage("保留段")))
    journal.append("compaction", firstKeptEntryId=tail, summary="历史摘要", tokensBefore=20)
    model = Scripted([Text("完成")])
    monkeypatch.setattr(
        "mini_pi.session.cli.open_stream_provider", lambda _: nullcontext(model)
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "unused")
    monkeypatch.setattr(
        sys,
        "argv",
        ["code.py", "--no-context-files", "--session", str(journal.file), "--prompt", "新问题"],
    )
    s09.main()
    visible = [m.text for m in model.requests[0] if isinstance(m, UserMessage)]
    assert "历史摘要" in visible[0]
    assert visible[1:] == ["保留段", "新问题"]
