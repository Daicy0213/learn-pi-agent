"""S09 与 S10 · 验证磁盘记录、恢复、导航与分支副本各自的语义。"""

import asyncio
import json
from pathlib import Path

import pytest

from mini_pi.ai import AssistantMessage, Text, ToolCall, ToolResult, UserMessage
from mini_pi.core.replay import Scripted
from mini_pi.session.agent_session import AgentSession
from mini_pi.session.context import Prompt, record
from mini_pi.session.manager import SessionManager


def _user(m, text):
    return m.append_message(record(UserMessage(text)))


def _answer(m, text):
    return m.append_message(
        record(AssistantMessage((Text(text),)), provider="scripted", model="offline")
    )


def test_persist_before_first_request(tmp_path: Path) -> None:
    """空会话不落盘，首次请求之前就能在磁盘恢复用户输入，继续不重复写入。"""
    m = SessionManager(tmp_path, tmp_path / "sessions")
    m.append("model_change", provider="scripted", modelId="offline")
    m.append("custom", customType="ui", data={"saved": True})
    assert not m.file.exists()
    agent = AgentSession(Scripted(), {}, m, Prompt({}, []))
    with pytest.raises(RuntimeError, match="脚本"):
        asyncio.run(agent.prompt("原文"))
    reopened = SessionManager.recent(tmp_path, m.directory)
    assert reopened.file == m.file
    original = m.file.read_bytes()
    assert reopened.messages()[-1]["content"] == "原文"
    resumed = AgentSession(Scripted([Text("收到")]), {}, reopened, Prompt({}, []))
    assert asyncio.run(resumed.continue_()) == "收到"
    assert m.file.read_bytes().startswith(original)
    assert [item["role"] for item in reopened.messages()] == ["system", "user", "assistant"]
    with pytest.raises(RuntimeError, match="其他进程"):
        _user(m, "冲突")
    assert m.entries[-1]["message"]["role"] == "user"
    resumed.reset()
    assert m.file.exists() and not resumed.manager.file.exists()
    assert not SessionManager.recent(tmp_path / "elsewhere", m.directory).entries


def test_bad_tail_and_chain(tmp_path: Path) -> None:
    """尾行残缺仍能追加新行，断链需要报告错误。"""
    m = SessionManager(tmp_path, tmp_path)
    _user(m, "一")
    with m.file.open("ab") as stream:
        stream.write(b'{"id":')
    with pytest.warns(UserWarning, match="第 3 行"):
        restored = SessionManager.open(m.file)
    _user(restored, "二")
    with pytest.warns(UserWarning):
        assert SessionManager.open(m.file).messages()[-1]["content"] == "二"
    with m.file.open("ab") as stream:
        stream.write(b'{"type":"custom","id":"x","parentId":"missing"}\n')
    with pytest.warns(UserWarning), pytest.raises(ValueError, match="父节点"):
        SessionManager.open(m.file)


def test_migration_preserves_original(tmp_path: Path) -> None:
    """旧版线性记录转父指针及压缩 ID，旧消息角色改名，源文件保持原样。"""
    file = tmp_path / "old.jsonl"
    rows = [
        {"type": "session", "cwd": str(tmp_path)},
        {"type": "message", "message": {"role": "user", "content": "hi"}},
        {"type": "message", "message": {"role": "hookMessage", "content": "x"}},
        {
            "type": "compaction",
            "firstKeptEntryIndex": 2,
            "summary": "ok",
            "tokensBefore": 5,
            "timestamp": "t",
        },
    ]
    raw = "\n".join(json.dumps(e) for e in rows)
    file.write_text(raw, encoding="utf-8")
    m = SessionManager.open(file)
    assert m.file != file and file.read_text(encoding="utf-8") == raw
    assert m.entries[-1]["firstKeptEntryId"] == m.entries[1]["id"]
    assert [v["role"] for v in SessionManager.open(m.file).messages()] == [
        "compactionSummary",
        "custom",
    ]


def test_recover_missing_tool_results(tmp_path: Path) -> None:
    """模拟进程崩溃，恢复时保留已完成的回执，只为缺失项补失败回执，绝不重做写入。"""
    m = SessionManager(tmp_path, tmp_path)
    _user(m, "处理")
    calls = (ToolCall("a", "read", {}), ToolCall("b", "write", {}))
    m.append_message(record(AssistantMessage(calls)))
    m.append_message(record(ToolResult("a", "读取完成")))
    backend = Scripted([Text("先核对")])
    agent = AgentSession(backend, {}, SessionManager.open(m.file), Prompt({}, []))
    asyncio.run(agent.continue_())
    last = backend.requests[0][-1]
    assert last.call_id == "b" and last.is_error and "未知" in last.text
    assert backend.requests[0][-2].text == "读取完成"
    assert len([m for m in agent.manager.messages() if m["role"] == "toolResult"]) == 1


def test_branch_fork_clone_and_labels(tmp_path: Path) -> None:
    """导航只移动内存指针，Fork 截在问题前，Clone 包含当前叶。标签可跨分支更新。"""
    m = SessionManager(tmp_path, tmp_path)
    first = _user(m, "起点")
    base = _answer(m, "共同")
    a = _user(m, "方案 A")
    old = _answer(m, "旧回答")
    before = m.file.read_bytes()
    agent = AgentSession(Scripted(), {}, m, Prompt({}, []))
    assert asyncio.run(agent.navigate(a)) == "方案 A"
    assert m.leaf_id == base and m.file.read_bytes() == before
    assert SessionManager.open(m.file).leaf_id == old
    b = _user(m, "方案 B")
    m.label(base, "方案")
    m.label(a, "旧标签")
    assert SessionManager.open(m.file).branch_path()[2]["id"] == b
    fork, draft = m.fork(a)
    assert draft == "方案 A" and a not in fork.by_id
    clone = m.clone()
    assert clone.file != m.file and clone.header["parentSession"] == str(m.file)
    assert clone.labels == fork.labels == {base: "方案"}
    assert b in clone.by_id and a not in clone.by_id
    assert clone.messages() == m.messages() and old in m.by_id
    with pytest.raises(ValueError):
        m.fork(base)
    empty, _ = m.fork(first)
    assert not empty.entries and not empty.file.exists()
    assert asyncio.run(agent.navigate(first)) == "起点"
    assert m.leaf_id is None and agent.state.messages == []


def test_edits_and_label_checkpoint(tmp_path: Path) -> None:
    """最新编辑生效，原文与旁支不改；复制路径时修复标签造成的父指针和压缩边界。"""
    m = SessionManager(tmp_path, tmp_path)
    u = _user(m, "原文")
    m.edit(u, "替换")
    m.edit(u, "定稿")
    assert m.messages()[0]["content"] == "定稿" and m.by_id[u]["message"]["content"] == "原文"
    left = m.leaf_id
    m.branch(u)
    with pytest.raises(ValueError):
        m.edit(left, "不在当前路径")
    label = m.label(u, "记号")
    tail = _user(m, "原样保留")
    checkpoint = m.append("compaction", firstKeptEntryId=label, summary="摘要", tokensBefore=33)
    m.append("custom", data="不发给模型")
    m.append("custom_message", customType="demo", content="提醒", display=False)
    clone = m.clone()
    assert clone.by_id[tail]["parentId"] == u
    assert clone.by_id[checkpoint]["firstKeptEntryId"] == tail
    assert [x["role"] for x in clone.messages()] == ["compactionSummary", "user", "custom"]
    assert SessionManager.open(clone.file).messages() == m.messages()
    m.branch(left)
    m.edit(u, None)
    assert not m.messages()
