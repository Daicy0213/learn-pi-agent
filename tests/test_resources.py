"""S12–S13 · 验证技能索引、信任选择、受限路径和事件干预的真实结果。"""

import asyncio
import sys
from pathlib import Path
from xml.etree import ElementTree

import pytest

from mini_pi.ai import Text, ToolCall, ToolResult
from mini_pi.core.replay import Scripted
from mini_pi.extensions import Extensions
from mini_pi.session.manager import SessionManager
from mini_pi.skills import assemble, options
from mini_pi.tools import dispatch
from s12_skills import code as skills
from s13_extension_system import code as extensions


def _skill(folder, name="review", description="A & B", extra="", body="PRIVATE"):
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / "SKILL.md"
    file.write_text(
        f"---\nname: {name}\ndescription: {description}\n{extra}\n---\n{body}", encoding="utf8"
    )
    return file


def _app(tmp_path, monkeypatch, *flags, backend=None):
    monkeypatch.setattr(
        sys,
        "argv",
        ["code.py", "--no-context-files", "--agent-dir", str(tmp_path / "user"), *flags],
    )
    args = options("test", extensions.add_options)
    return assemble(args, SessionManager(tmp_path), backend or Scripted(), None)


@pytest.mark.parametrize("ignore", [".gitignore", ".ignore", ".fdignore"])
def test_discovery(tmp_path, ignore):
    """同名首项获胜，遇入口停递归，忽略规则适用于目录，普通说明和坏技能互不干扰。"""
    file = _skill(tmp_path / "a")
    _skill(file.parent / "child", "child")
    _skill(tmp_path / "b")
    _skill(tmp_path / "c", "ignored")
    _skill(tmp_path / "bad", "bad", "''")
    _skill(tmp_path / "manual", "manual", extra="disable-model-invocation: true")
    _skill(tmp_path / "node_modules", "unused")
    (tmp_path / ignore).write_text("c/\n", encoding="utf8")
    (tmp_path / "notes.md").write_text("No header", encoding="utf8")
    items, issues = skills.discover([tmp_path, file])
    assert list(items) == ["review", "manual"] and items["review"].path == file
    assert len(issues) == 2
    index = skills.catalog(items.values())
    ElementTree.fromstring(index[index.index("<available_skills>") :])
    assert "A &amp; B" in index and "PRIVATE" not in index and "manual" not in index
    assert skills.expand(items, "/skill:manual check").endswith("PRIVATE\n</skill>\n\ncheck")
    _skill(file.parent, body="REVISED")
    assert "REVISED" in skills.expand(items, "/skill:review")


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_trust_and_read_scope(tmp_path, monkeypatch, newline):
    """未授权项目不贡献技能。授权之后只允许读取确切入口与声明范围内的参考文档。"""
    (tmp_path / ".git").mkdir()
    file = _skill(tmp_path / ".agents/skills/example")
    ref = file.parent / "references/data.md"
    ref.parent.mkdir()
    ref.write_bytes(newline.join("abc").encode())
    secret = file.parent / "source.md"
    secret.write_text("forbidden", encoding="utf8")
    plain = _app(tmp_path, monkeypatch)
    assert "review" not in skills.install(plain)
    app = _app(tmp_path, monkeypatch, "--trust-project")
    assert "review" in skills.install(app)
    tools = app.agent.tools
    page = dispatch(tools, "read", {"path": str(ref), "offset": 2, "limit": 1})
    assert page.startswith("b" + newline[:-1] + "\n\n") and "offset=3" in page
    for path in (secret, file.parent / "../example/SKILL.md"):
        with pytest.raises(ValueError):
            dispatch(tools, "read", {"path": str(path)})
    with pytest.raises(ValueError):
        dispatch(tools, "edit", {"path": str(file), "old": "PRIVATE", "new": "x"})
    assert "PRIVATE" in file.read_text(encoding="utf8")
    assert skills.install(_app(tmp_path, monkeypatch, "--no-skills")) == {}


@pytest.mark.parametrize(
    "bad",
    ["---\nname: [\n---", "---\n- item\n---\n", "---\ndescription: ok\nname: bad--name\n---\n"],
)
def test_malformed(tmp_path, bad):
    """声明不合法时报告诊断，拒绝将正文当作元数据。"""
    p = tmp_path / "SKILL.md"
    p.write_text(bad, encoding="utf8")
    found, issues = skills.discover([p])
    assert not found and len(issues) == 1


def test_extension_context_and_reopen(tmp_path, monkeypatch):
    """检查外部扩展、上下文分层、结果替换和 /focus 状态随活动路径变化。"""
    file = tmp_path / "target.py"
    file.write_text("raise Exception()\ndef foo(): pass", encoding="utf8")
    example = Path(extensions.__file__).parent / "examples/line_count.py"
    model = Scripted([ToolCall("id", "outline", {"path": file.name})], [Text("ok")])
    app = _app(tmp_path, monkeypatch, "--extension", str(example), backend=model)
    pi = extensions.install(app)
    phases = []
    pi.on("context", lambda rows: phases.append([m["role"] for m in rows]))
    pi.on("context_with_system", lambda rows: phases.append([m["role"] for m in rows]))

    async def scenario():
        manager = app.agent.manager
        await app.handle("/focus", "first")
        key = manager.leaf_id
        await app.handle("/focus", "second")
        await app.agent.prompt("check")
        assert model.requests[0][1].text.endswith("second")
        assert phases[:2] == [["custom", "user"], ["system", "custom", "user"]]
        assert model.requests[-1][-1] == ToolResult("id", "target.py\n2 foo\n定义数量 1")
        assert "second" not in str(manager.messages())
        manager.branch(key)
        app.agent.restore(manager)
        assert pi.state("review.focus") == "first"
        app.agent.reset()
        assert pi.state("review.focus") is None

    asyncio.run(scenario())


@pytest.mark.parametrize("reject", ["policy", "exception", "readonly"])
def test_guard(tmp_path, monkeypatch, reject):
    """验证宿主先于扩展、拒绝后不再调用后续检查、检查异常不能放行。"""
    model = Scripted(
        [ToolCall("a", "write", {"path": "x.md", "content": "bad"})], [Text("done")]
    )
    app = _app(
        tmp_path, monkeypatch, *(["--read-only"] if reject == "readonly" else []), backend=model
    )
    pi = Extensions(app)
    seen = []

    async def check(call):
        seen.append(call.id)
        if reject == "exception":
            raise RuntimeError("no")
        return "blocked"

    pi.on("tool_call", check)
    pi.on("tool_call", lambda c: seen.append("late"))
    pi.bind()
    asyncio.run(app.agent.prompt("x"))
    assert model.requests[1][-1].is_error and not (tmp_path / "x.md").exists()
    assert seen == ([] if reject == "readonly" else ["a"])


def test_registration_and_pairing(tmp_path, monkeypatch):
    """重复注册、越权的上下文改写和错误 ID 不能破坏既有协议。"""
    model = Scripted([ToolCall("a", "read", {"path": "file.md"})], [Text("end")])
    app = _app(tmp_path, monkeypatch, backend=model)
    pi = Extensions(app)
    with pytest.raises(ValueError):
        pi.register_tool("read", app.agent.tools["read"])
    with pytest.raises(ValueError):
        pi.register_command("reset", print)
    pi.on("tool_result", lambda *_: ToolResult("forged", "x"))
    pi.bind()
    with pytest.raises(ValueError):
        pi.bind()
    asyncio.run(app.agent.prompt("start"))
    result = model.requests[-1][-1]
    assert result.call_id == "a" and result.is_error
    pi.on("context", lambda m: [*m, {"role": "system", "content": "no"}])
    with pytest.raises(ValueError, match="系统"):
        asyncio.run(app.agent.prompt("again"))
