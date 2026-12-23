"""S08 · 从文件发现、系统状态到模型请求，检查每个边界。"""

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from mini_pi.ai import AssistantMessage, Text, ToolCall, ToolResult, ToolSpec, UserMessage
from mini_pi.ai.providers.openai_compatible import encode
from mini_pi.ai.streaming import chat_chunks
from mini_pi.ai.types import SystemMessage, Usage
from mini_pi.session.context import (
    Prompt,
    convert_to_llm,
    discover_context,
    prepare_request,
    record,
    system_patch,
    system_state,
)


def test_discovery_and_trust(tmp_path: Path) -> None:
    """全局优先，目录从远到近，每层仅读一个，信任开关只控制 .pi 指令。"""
    home = tmp_path / "agent"
    cwd = tmp_path / "pkg"
    home.mkdir()
    (cwd / ".pi").mkdir(parents=True)
    for directory, name, text in [
        (home, "CLAUDE.md", "全局"),
        (tmp_path, "AGENTS.md", "上层"),
        (cwd, "AGENTS.override.md", "优先"),
        (cwd, "AGENTS.md", "忽略"),
        (home, "SYSTEM.md", "基础"),
        (cwd / ".pi", "SYSTEM.md", "本地"),
        (home, "APPEND_SYSTEM.md", "追加"),
    ]:
        (directory / name).write_text(text, encoding="utf-8-sig")
    files = discover_context(cwd, home)
    assert [v for p, v in files if p.is_relative_to(tmp_path)] == ["全局", "上层", "优先"]
    assert len([p for p, _ in discover_context(cwd, cwd) if p.parent == cwd]) == 1
    default = Prompt.build(cwd, home, [])
    assert default.sections["preamble"] == "基础" and "tools" not in default.sections
    trusted = Prompt.build(cwd, home, [], trusted=True)
    assert trusted.sections["preamble"] == "本地" and "追加" in trusted.sections["addendum"]
    assert "优先" in trusted.sections["project_context"]
    assert "project_context" not in Prompt.build(cwd, home, [], context_files=False).sections
    forced = Prompt.build(cwd, home, [], force="完全指定")
    assert convert_to_llm([forced.state([])]) == [SystemMessage("完全指定")]
    assert encode(SystemMessage("规则")) == {"role": "system", "content": "规则"}


def test_tool_state_and_patch(tmp_path: Path) -> None:
    """系统补丁需要处理分节删除、工具更新及移除，不污染旧快照。"""
    a, b = ToolSpec("read", "读取", {}), ToolSpec("edit", "编辑", {})
    first = Prompt.build(tmp_path, tmp_path, [a, b], append="额外", context_files=False).state(
        [a, b]
    )
    current = Prompt.build(tmp_path, tmp_path, [a], context_files=False).state([a])
    patch = system_patch(first, current)
    assert patch["toolsRemoved"] == ["edit"] and patch["sections"]["addendum"] is None
    assert "edit" not in patch["sections"]["rules"]
    assert system_state([first, patch]) == current
    assert system_patch(current, current) is None
    forced = Prompt({}, [], "指定").state([a])
    assert system_state([current, system_patch(current, forced)]) == forced


def test_projection_isolation_and_tool_pairs() -> None:
    """异步筛选不得改原始消息。display 与 excludeFromContext 是两个维度。"""
    raw = [
        {"role": "custom", "display": False, "content": "提示"},
        {"role": "bashExecution", "excludeFromContext": True, "output": "私有"},
        record(AssistantMessage((ToolCall("x", "read", {"path": "a"}),))),
        record(ToolResult("x", "ok")),
    ]

    async def edit(messages):
        messages[2]["content"][0]["arguments"]["path"] = "b"
        return messages

    result = asyncio.run(prepare_request(raw, edit))
    assert len(result) == 3 and result[0] == UserMessage("提示")
    assert raw[2]["content"][0]["arguments"]["path"] == "a"
    assert result[1].tool_calls[0].arguments["path"] == "b"
    with pytest.raises(ValueError, match="拆散"):
        asyncio.run(prepare_request(raw, lambda values: values[:-1]))
    with pytest.raises(ValueError, match="孤立"):
        convert_to_llm([raw[-1]])


def test_usage_only_terminal_chunk() -> None:
    """Chat 末尾仅含 usage 的空 choices 包也要计入，缓存命中不能重复相加。"""

    async def chunks():
        delta = SimpleNamespace(content="好", tool_calls=[])
        yield SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason="stop")])
        stats = SimpleNamespace(
            prompt_tokens=22, completion_tokens=4, total_tokens=26, prompt_cache_hit_tokens=9
        )
        yield SimpleNamespace(choices=[], usage=stats)

    async def scenario():
        return [value async for value in chat_chunks(chunks())]

    assert asyncio.run(scenario())[-1] == AssistantMessage(
        (Text("好"),), Usage(13, 4, 9, 0, 26)
    )


def test_linked_worktree_shadowing(tmp_path: Path) -> None:
    """同一仓库嵌套工作树屏蔽主仓库同名说明，保留中间父目录说明。"""
    git = tmp_path / ".git" / "worktrees" / "feature"
    root = tmp_path / "trees" / "feature"
    git.mkdir(parents=True)
    root.mkdir(parents=True)
    (git / "commondir").write_text("../..", encoding="utf-8")
    (root / ".git").write_text(f"gitdir: {git}", encoding="utf-8")
    for directory, body in [(tmp_path, "主仓库"), (root.parent, "中间"), (root, "工作树")]:
        (directory / "AGENTS.md").write_text(body, encoding="utf-8")
    found = discover_context(root, tmp_path / "home")
    assert [v for p, v in found if p.is_relative_to(tmp_path)] == ["中间", "工作树"]


def test_force_applies_after_transform() -> None:
    """强制文本在变换之后替换所有旧系统消息，保留用户问题。"""
    original = [{"role": "system", "content": "旧规则"}, record(UserMessage("问题"))]

    def append_extra(values):
        return [*values, {"role": "system", "content": "改写"}]

    assert asyncio.run(prepare_request(original, append_extra, force="最终规则")) == [
        SystemMessage("最终规则"),
        UserMessage("问题"),
    ]
