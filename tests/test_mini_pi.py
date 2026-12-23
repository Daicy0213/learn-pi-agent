"""S14–S16 · 验证审批、分支恢复、任务隔离、组合入口和请求追踪。"""

import asyncio
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from mini_pi import workspace
from mini_pi.ai import Text, ToolCall, ToolResult
from mini_pi.core.replay import Scripted
from mini_pi.extensions import Extensions
from mini_pi.policies import PermissionGate
from mini_pi.session.manager import SessionManager
from mini_pi.skills import assemble, options
from s12_skills import code as s12
from s13_extension_system import code as s13
from s14_building_extensions import code as s14
from s14_building_extensions import subagent
from s15_mini_pi import code as s15
from s16_architecture import code as s16


def _args(tmp_path, monkeypatch, *flags):
    monkeypatch.setattr(
        sys,
        "argv",
        ["code.py", "--no-context-files", "--agent-dir", str(tmp_path / "global"), *flags],
    )
    return options("sample", s15.cli_options)


@pytest.mark.parametrize(
    ("lesson", "expected"),
    [
        (s12, "下一轮有正文 True"),
        (s13, "工具回执 ast"),
        (s14, "文件存在 False"),
        (s15, "恢复的回执 ID ['locate', 'evidence']"),
        (s16, "已核对日志与下一轮请求"),
    ],
)
def test_demos(tmp_path, monkeypatch, capsys, lesson, expected):
    """逐章离线运行，子任务也走实际的独立进程。所有练习都在 tmp_path 下。"""
    monkeypatch.setattr(workspace, "ROOT", tmp_path)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.setattr(sys, "argv", ["code.py", "--demo"])
    lesson.main()
    output = capsys.readouterr().out
    assert expected in output
    if lesson is s14:
        assert "scout · 2 轮" in output and "无交互确认渠道" in output


def test_memory_only_demo(tmp_path, monkeypatch, capsys):
    """两次装配共享内存状态时，练习目录和外部会话目录都不能产生 JSONL。"""
    monkeypatch.setattr(workspace, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["code.py", "--demo", "--no-session", "--no-skills"])
    s15.main()
    output = capsys.readouterr().out
    assert "会话记录 仅内存" in output and "恢复的回执 ID ['locate', 'evidence']" in output
    assert not list(tmp_path.rglob("*.jsonl"))


@pytest.mark.parametrize(("lesson", "tools"), [(s15, "read"), (s16, "outline")])
def test_replay_needs_tools(tmp_path, monkeypatch, lesson, tools):
    """收窄工具集合后，实验要明确报告缺失能力，不能把失败回执当成成功证据。"""
    monkeypatch.setattr(workspace, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["code.py", "--demo", "--tools", tools])
    with pytest.raises(SystemExit, match="回放需要"):
        lesson.main()


def test_terminal_gate_two_calls(tmp_path, monkeypatch):
    """在真实交互循环中批准第一项，复用旧编号失败后拒绝第二项，核对文件与回执。"""
    args = _args(tmp_path, monkeypatch, "--permission-gate")
    model = Scripted(
        [
            ToolCall("a", "write", {"path": "first.md", "content": "yes"}),
            ToolCall("b", "write", {"path": "second.md", "content": "no"}),
        ],
        [Text("done")],
    )

    async def scenario():
        lines = asyncio.Queue()
        lines.put_nowait("write two files")
        original = print

        def terminal(*values, **kwargs):
            original(*values, **kwargs)
            line = " ".join(map(str, values))
            if "输入 /approve 1" in line:
                lines.put_nowait("/approve 1")
            elif "输入 /approve 2" in line:
                lines.put_nowait("/approve 1")
                lines.put_nowait("/deny 2")
            elif line == "[空闲]":
                lines.put_nowait("exit")

        monkeypatch.setattr("builtins.print", terminal)
        monkeypatch.setattr("mini_pi.core.console._input", lines.get)
        async with s15.create_mini_pi(
            args, backend=model, manager=SessionManager(tmp_path)
        ) as app:
            await asyncio.wait_for(app.serve(), timeout=5)

    asyncio.run(scenario())
    assert (tmp_path / "first.md").read_text(encoding="utf8") == "yes"
    assert not (tmp_path / "second.md").exists()
    assert [(m.call_id, m.is_error) for m in model.requests[1][-2:]] == [
        ("a", False),
        ("b", True),
    ]


@pytest.mark.parametrize("decision", ["approve", "deny", "exit", "abort"])
def test_gate(tmp_path, monkeypatch, decision):
    """只有正确的审批编号能放行，取消与退出会清理等待者，写入之前没有文件。"""
    args = _args(tmp_path, monkeypatch)
    model = Scripted(
        [ToolCall("a", "write", {"path": "x.md", "content": "abc"})], [Text("done")]
    )
    app = assemble(args, SessionManager(tmp_path), model, None)
    pi = Extensions(app)
    gate = PermissionGate(pi)
    pi.bind()

    async def scenario():
        task = asyncio.create_task(app.agent.prompt("test"))
        async with asyncio.timeout(3):
            while gate.pending is None:
                await asyncio.sleep(0)
        assert not (tmp_path / "x.md").exists()
        with pytest.raises(ValueError):
            await app.handle("/approve", "2")
        if decision == "abort":
            assert app.agent.abort()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            if decision == "exit":
                app.on_exit()
            else:
                await app.handle("/" + decision, "1")
            await task
            assert model.requests[1][-1].is_error == (decision != "approve")
        assert gate.pending is None
        with pytest.raises(ValueError):
            await app.handle("/approve", "1")

    asyncio.run(scenario())
    assert (tmp_path / "x.md").exists() == (decision == "approve")


def test_plan_branch_and_selection(tmp_path, monkeypatch):
    """白名单约束计划退出，命令修改可恢复，DONE 编号去重且隔离分支。"""
    args = _args(tmp_path, monkeypatch, "--tools", "read,write", "--plan", "--read-only")
    log = SessionManager(tmp_path, tmp_path / "sessions")
    model = Scripted(
        [Text("1. read\n2. save")],
        [ToolCall("w", "write", {"path": "x.txt", "content": "no"})],
        [Text("[DONE:1] [DONE:1] [DONE:999]")],
    )

    async def scenario():
        async with s15.create_mini_pi(args, backend=model, manager=log) as app:
            assert list(app.agent.tools) == ["read"]
            with pytest.raises(ValueError):
                await app.handle("/plan", "execute")
            await app.agent.prompt("plan")
            fork = log.leaf_id
            await app.handle("/plan", "execute")
            assert list(app.agent.tools) == ["read", "write"]
            await app.agent.prompt("execute")
            assert model.requests[-1][-1].is_error
            assert log.entries[-1]["data"]["done"] == [1]
            assert "仅制定计划" not in str(model.requests[1])
            assert not (tmp_path / "x.txt").exists()
            log.branch(fork)
            app.agent.restore(log)
            assert list(app.agent.tools) == ["read"]
        args.plan = False
        async with s15.create_mini_pi(
            args, backend=Scripted(), manager=SessionManager.open(log.file)
        ) as app:
            assert list(app.agent.tools) == ["read", "write"]
            assert app.agent.manager.entries[-1]["data"]["mode"] == "execute"
            await app.handle("/plan", "on")
            app.agent.reset()
            assert list(app.agent.tools) == ["read", "write"]

    asyncio.run(scenario())


def test_preview_is_read_only(tmp_path, monkeypatch, capsys):
    """预览已有会话不写入 plan 条目，关闭 read 后也不向模型推荐依赖 read 的技能。"""
    log = SessionManager(tmp_path, tmp_path / "sessions")
    log.append_message({"role": "user", "content": "old"})
    before = log.file.read_bytes()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "code.py",
            "--session",
            str(log.file),
            "--show-context",
            "--plan",
            "--tools",
            "outline",
            "--no-context-files",
        ],
    )
    s15.main()
    assert log.file.read_bytes() == before
    assert "<available_skills>" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"task": "a"},
        {"chain": []},
        {"agent": "scout", "task": ""},
        {"tasks": [{"agent": "other", "task": "x"}]},
        {"agent": "reviewer", "task": "x", "chain": []},
        {"tasks": [{"agent": "scout", "task": "a"}] * 5},
        {"tasks": [{"agent": "scout", "task": "x", "cwd": "."}]},
    ],
)
def test_bad_subagent_calls(bad):
    """拒绝冲突模式、超限、无效角色和擅自指定工作目录。"""
    with pytest.raises(ValueError):
        subagent.unpack(bad)


def test_batch_order_and_chain(monkeypatch):
    """检查并行数上限、结果顺序和串行占位符。"""
    active = peak = 0

    async def child(pi, agent, task):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0.015 if task == "a" else 0)
        active -= 1
        return task.upper()

    monkeypatch.setattr(subagent, "child", child)
    jobs = [{"agent": "scout", "task": task} for task in ["a", "b", "c"]]
    assert asyncio.run(subagent.schedule(None, {"tasks": jobs})) == ["A", "B", "C"]
    assert peak == 2
    jobs[1]["task"] = "ref:{previous}"
    assert asyncio.run(subagent.schedule(None, {"chain": jobs[:2]})) == ["A", "REF:A"]


def test_process_cancellation(tmp_path, monkeypatch):
    """父任务取消时回收已启动的进程，即使其标准输出仍未返回。"""
    app = assemble(
        _args(tmp_path, monkeypatch, "--demo"), SessionManager(tmp_path), Scripted(), None
    )
    pi = Extensions(app)

    async def scenario():
        ready = asyncio.Event()

        async def never():
            ready.set()
            await asyncio.Future()

        proc = Mock(returncode=None, wait=AsyncMock())
        proc.stdin.drain = AsyncMock()
        proc.stdout.readline = never
        monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
        job = asyncio.create_task(subagent.child(pi, "scout", "ok"))
        await asyncio.wait_for(ready.wait(), timeout=1)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        proc.kill.assert_called_once()
        proc.wait.assert_awaited_once()

    asyncio.run(scenario())


def test_trace_and_explicit_skill(tmp_path, monkeypatch):
    """通过真实单次入口展开手动技能。观测记录只含结构，缺失文件生成配对的失败回执。"""
    args = _args(tmp_path, monkeypatch, "--prompt", "/skill:review-note PRIVATE")
    model = Scripted([ToolCall("one", "read", {"path": "hidden.py"})], [Text("PRIVATE")])
    trace = s16.Trace()

    async def scenario():
        async with s15.create_mini_pi(
            args, manager=SessionManager(tmp_path), backend=model, wrap=trace.wrap
        ) as app:
            app.agent.subscribe(trace.observe)
            await app.serve()

    asyncio.run(scenario())
    assert "<skill name=" in model.requests[0][-1].text
    assert isinstance(model.requests[1][-1], ToolResult) and model.requests[1][-1].is_error
    assert trace.requests == 2 and trace.runs == 1
    assert "PRIVATE" not in str(trace.rows) and "hidden.py" not in trace.report()
    assert [r["id"] for r in trace.rows if r["kind"] == "commit"] == ["one"]


@pytest.mark.parametrize("lesson", [s12, s13, s14, s15, s16])
def test_interactive_exit(tmp_path, monkeypatch, lesson, capsys):
    """无参数启动使用当前目录，命令与退出都不发模型请求。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    monkeypatch.setenv("LLM_PROVIDER", "deepseek")
    monkeypatch.setenv("LLM_PROTOCOL", "chat")
    monkeypatch.setattr(sys, "argv", ["code.py"])
    monkeypatch.setattr("builtins.input", Mock(side_effect=["/skills", "exit"]))
    lesson.main()
    output = capsys.readouterr().out
    assert str(tmp_path) in output and "boundary-review" in output
    assert not list(tmp_path.iterdir())
