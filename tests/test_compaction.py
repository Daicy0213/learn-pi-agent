"""S11 · 针对切分、增量、异常及分支摘要的可重复实验。"""

import asyncio
from pathlib import Path

import pytest

from mini_pi.ai import AssistantMessage, Text, ToolCall, ToolResult, UserMessage
from mini_pi.ai.streaming import ContextOverflow, ResponseTooLong
from mini_pi.ai.types import Usage
from mini_pi.core.replay import Scripted
from mini_pi.session.agent_session import AgentSession
from mini_pi.session.compaction import (
    Budget,
    compact,
    departing,
    estimate,
    measure,
    prepare,
    serialize_conversation,
)
from mini_pi.session.context import Prompt, record
from mini_pi.session.manager import SessionManager


def _answer(m, *blocks, usage=None):
    return m.append_message(
        record(AssistantMessage(blocks, usage), provider="scripted", model="offline")
    )


def _user(m, text):
    return m.append_message(record(UserMessage(text)))


def test_budget_and_estimates(tmp_path: Path) -> None:
    """只在严格超过阈值时触发。保留区旧 usage 因后续编辑或压缩失效。"""
    budget = Budget(100, 20, 10)
    assert not budget.should_compact(80) and budget.should_compact(81)
    assert not Budget(enabled=False).should_compact(1_000_000)
    assert estimate({"role": "user", "content": "😀😀a"}) == 2
    assert estimate({"role": "bashExecution", "excludeFromContext": True}) == 0
    m = SessionManager(tmp_path)
    m.append_message(Prompt({"rules": "x" * 20}, []).state([]))
    m.append_message({"role": "system", "sections": {"rules": "new"}, "content": ""})
    u = _user(m, "abcd")
    a = _answer(m, Text("ok"), usage=Usage(4, 4, 1, 1, 100))
    _user(m, "12345")
    _answer(m, Text("ok"), usage=Usage())
    cost = measure(m.branch_path())
    assert cost.usage == 100 and cost.trailing == 3
    m.edit(u, "z")
    assert measure(m.branch_path()).tokens == 6
    _answer(m, Text("last"), usage=Usage(1, 2, 3, 4))
    assert measure(m.branch_path()).usage == 10
    m.append("compaction", summary="旧摘要", tokensBefore=10, firstKeptEntryId=a)
    assert measure(m.branch_path()).usage == 0


def test_tool_safe_cut_and_metadata(tmp_path: Path) -> None:
    """工具结果超大时也不能以它开头。紧邻的元数据需要随保留段一起移动。"""
    m = SessionManager(tmp_path)
    _user(m, "起点")
    metadata = m.append("custom", data="状态")
    _answer(m, ToolCall("r", "read", {"path": "x"}))
    m.append_message(record(ToolResult("r", "x" * 500)))
    plan = prepare(m.branch_path(), Budget(keep=20))
    assert plan.first_kept == metadata and plan.prefix[0]["content"] == "起点"
    end = _answer(m, Text("完成"))
    plan = prepare(m.branch_path(), Budget(keep=20))
    assert plan.first_kept == end and plan.prefix[-1]["role"] == "toolResult"
    assert prepare(m.branch_path(), Budget()) is None


def test_split_incremental_and_checkpoint(tmp_path: Path) -> None:
    """历史与本轮前缀分开生成。第二次压缩读取旧摘要，累计文件，原始条目和系统状态保持可读。"""
    m = SessionManager(tmp_path, tmp_path)
    b = Budget(keep=1)
    m.append_message(Prompt({"preamble": "初版"}, []).state([]))
    u = _user(m, "不应出现在摘要请求里")
    m.edit(u, "修订后的约束")
    _answer(m, Text("已知"))
    m.append_message({"role": "system", "content": "", "sections": {"preamble": "新版"}})
    _user(m, "分析文件")
    _answer(m, ToolCall("a", "read", {"path": "a"}), ToolCall("b", "read", {"path": "b"}))
    for key in "ab":
        m.append_message(record(ToolResult(key, "内容")))
    last = _answer(m, Text("读完"))
    before = m.file.read_bytes()
    backend = Scripted(
        [Text("历史摘要")], [Text("前缀摘要")], [Text("新摘要")], [Text("新前缀")]
    )
    first = asyncio.run(compact(m, backend, b))
    assert m.file.read_bytes().startswith(before)
    assert m.by_id[first]["firstKeptEntryId"] == last
    assert (
        "修订后的约束" in backend.requests[0][-1].text
        and "不应出现" not in backend.requests[0][-1].text
    )
    assert "分析文件" in backend.requests[1][-1].text
    assert [v["role"] for v in m.messages()] == ["system", "compactionSummary", "assistant"]
    assert m.messages()[0]["sections"]["preamble"] == "新版"
    assert prepare(m.branch_path(), b) is None
    _user(m, "修改")
    _answer(m, ToolCall("w", "edit", {"path": "a"}))
    m.append_message(record(ToolResult("w", "完成")))
    _answer(m, Text("完成"))
    second = asyncio.run(compact(m, backend, b, "关注修改"))
    assert (
        "历史摘要" in backend.requests[2][-1].text
        and "关注修改" in backend.requests[3][-1].text
    )
    assert m.by_id[second]["details"] == {"readFiles": ["b"], "modifiedFiles": ["a"]}
    assert "<modified-files>\na\n" in m.by_id[second]["summary"]
    assert SessionManager.open(m.file).messages() == m.messages()


def test_retained_old_checkpoint_invisible(tmp_path: Path) -> None:
    """两次压缩保留段重叠时旧检查点可能仍在物理路径，只投影最新一条。"""
    m = SessionManager(tmp_path)
    start = _user(m, "保留")
    m.append("compaction", summary="旧", tokensBefore=20, firstKeptEntryId=start)
    _user(m, "新用户")
    m.append("compaction", summary="新", tokensBefore=18, firstKeptEntryId=start)
    assert [v.get("summary", v.get("content")) for v in m.messages()] == [
        "新",
        "保留",
        "新用户",
    ]


def test_failed_split_and_navigation_are_not_committed(tmp_path: Path) -> None:
    """第二段摘要请求工具、导航摘要失败时，叶指针和原日志均保持不变。"""
    m = SessionManager(tmp_path, tmp_path)
    _user(m, "旧")
    base = _answer(m, Text("旧回复"))
    _user(m, "新")
    end = _answer(m, Text("新回复"))
    data = m.file.read_bytes()
    agent = AgentSession(
        Scripted([Text("历史")], [ToolCall("a", "edit", {})]),
        {},
        m,
        Prompt({}, []),
        budget=Budget(keep=1),
    )
    with pytest.raises(RuntimeError, match="请求工具"):
        asyncio.run(agent.compact())
    with pytest.raises(RuntimeError, match="脚本"):
        asyncio.run(agent.navigate(base, summarize=True))
    assert m.leaf_id == end and m.file.read_bytes() == data


def test_branch_summary_selected_question_and_common_ancestor(tmp_path: Path) -> None:
    """选中问题时它也离开上下文，摘要应包含问题，排除共同祖先、隐藏项与工具回执。"""
    m = SessionManager(tmp_path)
    base = _user(m, "共同祖先")
    u = _user(m, "原始提问")
    m.edit(u, "最终提问")
    _answer(m, ToolCall("x", "read", {"path": "a"}))
    m.append_message(record(ToolResult("x", "不发送回执")))
    old = _answer(m, Text("最新结论"))
    backend = Scripted([Text("分支要点")])
    agent = AgentSession(backend, {}, m, Prompt({}, []), budget=Budget())
    assert asyncio.run(agent.navigate(u, summarize=True)) == "原始提问"
    entry = m.by_id[m.leaf_id]
    assert entry["fromId"] == old and entry["parentId"] == base
    assert entry["details"]["readFiles"] == ["a"]
    transcript = backend.requests[0][-1].text
    assert (
        "最终提问" in transcript
        and "共同祖先" not in transcript
        and "不发送回执" not in transcript
    )
    assert m.messages()[-1]["role"] == "branchSummary"


def test_branch_summary_budget(tmp_path: Path) -> None:
    """预算不足时可捎带上一份摘要，嵌套摘要的文件信息不因消息裁剪丢失。"""
    m = SessionManager(tmp_path)
    base = _user(m, "共同")
    m.append(
        "branch_summary", fromId=base, summary="x" * 400, details={"readFiles": ["before"]}
    )
    m.append(
        "branch_summary", fromId=base, summary="y" * 400, details={"modifiedFiles": ["after"]}
    )
    _user(m, "末尾")
    selected, details = departing(m, base, Budget(20, 10, 2))
    assert [v["role"] for v in selected] == ["branchSummary", "user"]
    assert details == {"readFiles": ["before"], "modifiedFiles": ["after"]}


@pytest.mark.parametrize("failure", [ContextOverflow, ResponseTooLong])
@pytest.mark.parametrize("repeat", [False, True])
def test_bounded_recovery(tmp_path: Path, failure, repeat: bool) -> None:
    """超长输入后追加隐藏记录，恢复尝试最多一次。普通元数据不能越过待处理输入。"""

    class Overflow:
        def __init__(self):
            self.count = 0

        async def stream(self, messages, tools):
            self.count += 1
            if self.count == 1 or (self.count == 3 and repeat):
                raise failure("模拟超长")
            if self.count == 2:
                assert not tools and "原任务" in messages[-1].text
            yield AssistantMessage((Text("摘要" if self.count == 2 else "成功"),))

    m = SessionManager(tmp_path)
    backend = Overflow()
    agent = AgentSession(backend, {}, m, Prompt({}, []), budget=Budget(keep=1))
    with pytest.warns(UserWarning):
        if repeat:
            with pytest.raises(failure):
                asyncio.run(agent.prompt("原任务"))
        else:
            assert asyncio.run(agent.prompt("原任务")) == "成功"
    assert (
        backend.count == 3 and len([e for e in m.entries if e["type"] == "context_edit"]) == 1
    )
    assert all(v.get("stopReason") != "error" for v in m.messages())
    other = SessionManager(tmp_path)
    _user(other, "原任务")
    other.append("custom", data="元数据")
    assert prepare(other.branch_path(), Budget(keep=1)) is None


def test_automatic_and_manual_cancel(tmp_path: Path) -> None:
    """越线后自动压缩，摘要期间拒绝重入。取消时不提交检查点且能再次操作。"""
    m = SessionManager(tmp_path)
    agent = AgentSession(
        Scripted([Text("回答")], [Text("摘要")]), {}, m, Prompt({}, []), budget=Budget(4, 2, 1)
    )
    assert asyncio.run(agent.prompt("长输入" * 20)) == "回答"
    assert m.entries[-1]["type"] == "compaction"
    _user(m, "补充")
    end = _answer(m, Text("继续"))

    async def scenario():
        started = asyncio.Event()

        class Slow:
            async def stream(self, messages, tools):
                started.set()
                await asyncio.Event().wait()
                yield ""

        agent.backend = Slow()
        task = asyncio.create_task(agent.compact())
        await started.wait()
        with pytest.raises(RuntimeError, match="摘要"):
            await agent.prompt("禁止重入")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert m.leaf_id == end
        agent.reset()

    asyncio.run(scenario())


def test_summary_caps_each_result_and_omits_thinking(tmp_path: Path) -> None:
    """摘要的 2,000 字符限制逐条计算，保留回执开头、完整用户消息及原始文件内容。"""
    m = SessionManager(tmp_path, tmp_path)
    _user(m, "问" * 3000)
    _answer(m, ToolCall("a", "read", {"path": "one"}), ToolCall("b", "read", {"path": "two"}))
    first = m.append_message(record(ToolResult("a", "甲" * 2000 + "尾部")))
    m.append_message(record(ToolResult("b", "乙" * 1999 + "😀结束")))
    raw = m.messages()
    raw[1]["content"].insert(0, {"type": "thinking", "thinking": "不带入"})
    text = serialize_conversation(raw)
    assert "问" * 3000 in text and "甲" * 2000 in text and "乙" * 1999 in text
    assert "不带入" not in text and "尾部" not in text and "😀" not in text
    assert "2 more characters" in text and "3 more characters" in text
    assert 'read(path="one")' in text and "�" not in text
    assert (
        SessionManager.open(m.file)
        .by_id[first]["message"]["content"][0]["text"]
        .endswith("尾部")
    )


def test_zero_keep_and_empty_branch_material(tmp_path: Path) -> None:
    """保留目标为零仍要保留合法切点，只有元数据的离开路径无需调用模型。"""
    m = SessionManager(tmp_path)
    base = _user(m, "任务")
    answer = _answer(m, Text("完成"))
    marker = m.append("custom", data="元数据")
    budget = Budget(keep=0)
    assert prepare(m.branch_path(), budget).first_kept == answer
    model = Scripted()
    agent = AgentSession(model, {}, m, Prompt({}, []), budget=budget)
    asyncio.run(agent.navigate(answer, summarize=True))
    assert not model.requests and m.entries[-1]["fromId"] == marker
    assert m.entries[-1]["parentId"] == answer and base in m.by_id
