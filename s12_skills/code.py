"""S12 · 扫描技能目录，向 LLM 公布索引，用 read 或显式命令加载正文。"""

import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from html import escape
from pathlib import Path

import yaml
from pathspec import GitIgnoreSpec

from mini_pi.ai import Text, ToolCall
from mini_pi.core.replay import Scripted
from mini_pi.text_files import read_page
from s08_context_engineering.templates import discover_templates, expand_template
from s12_skills.cli import App, launch

PROMPT = (
    "使用 boundary-review 技能检查 shipping.py 是否符合满 100 元免运费。"
    "先用 read 读取技能文件及它引用的报告格式，再读取源码，给出三个测试点。"
)
EXAMPLES = Path(__file__).parent.resolve() / "examples"


@dataclass(frozen=True)
class Skill:
    """技能的名称、路由描述、入口文件及是否只允许显式选择，内存中不缓存正文。"""

    name: str
    description: str
    path: Path
    manual: bool = False


def parse_file(path: Path) -> tuple[Skill, str]:
    """从 path 读取 UTF-8 Markdown，返回元数据和去掉内嵌 YAML 的正文，格式错误抛 ValueError。"""
    text = path.read_text(encoding="utf-8-sig")
    match = re.match(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|\Z)", text, re.S | re.M)
    if not match:
        raise ValueError("缺少 YAML frontmatter")
    try:
        data = yaml.safe_load(match[1])
    except yaml.YAMLError as exc:
        raise ValueError("YAML 语法错误") from exc
    if not isinstance(data, dict):
        raise ValueError("元数据必须是映射")
    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("缺少 description")
    name = data.get("name") or path.parent.name
    if not isinstance(name, str) or not re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("名称只能使用小写字母、数字和单个连接号")
    if len(name) > 64:
        raise ValueError("名称超过 64 个字符")
    skill = Skill(name, description.strip(), path, data.get("disable-model-invocation") is True)
    return skill, text[match.end() :].strip()


def _regular(path: Path) -> bool:
    # 不跟随指向目录外的链接，也不能让启动后替换文件扩大 read 的权限。
    return (
        path.is_file()
        and path.resolve() == path
        and not path.is_symlink()
        and path.stat().st_nlink == 1
    )


def candidates(root: Path) -> Iterator[Path]:
    """按目录顺序发现 root 下的入口，识别三类忽略文件。不可访问的目录抛出 OSError。"""

    def visit(folder: Path, rules: list[tuple[Path, GitIgnoreSpec]]) -> Iterator[Path]:
        if folder.is_symlink() or folder.resolve() != folder:
            return
        for filename in (".gitignore", ".ignore", ".fdignore"):
            file = folder / filename
            if _regular(file):
                lines = file.read_text(encoding="utf-8-sig").splitlines()
                rules = [*rules, (folder, GitIgnoreSpec.from_lines(lines))]

        def ignored(path: Path) -> bool:
            skip = False
            for base, spec in rules:
                relative = path.relative_to(base).as_posix() + ("/" if path.is_dir() else "")
                match = spec.check_file(relative)
                if match.include is not None:
                    skip = match.include
            return skip

        entry = folder / "SKILL.md"
        if _regular(entry) and not ignored(entry):
            yield entry
            return  # 一个技能目录里的参考材料不再作为新技能发现。
        for path in sorted(folder.iterdir()):
            if path.name.startswith(".") or path.name == "node_modules" or path.is_symlink():
                continue
            if ignored(path):
                continue
            if path.is_dir():
                yield from visit(path, rules)
            elif folder == root and path.suffix == ".md" and _regular(path):
                yield path

    root = root.expanduser().absolute()
    if root.is_dir():
        yield from visit(root, [])
    elif root.suffix == ".md" and _regular(root):
        yield root


def discover(roots: Iterable[Path]) -> tuple[dict[str, Skill], list[str]]:
    """依次加载 roots，真实路径去重，同名保留前者。返回注册表与非致命诊断。"""
    skills = {}
    seen = set()
    issues = []
    for root in roots:
        try:
            for file in candidates(root):
                if file in seen:
                    continue
                seen.add(file)
                try:
                    skill, _ = parse_file(file)
                except (ValueError, OSError) as exc:
                    if (
                        file.name == "SKILL.md"
                        or file == root
                        or str(exc) != "缺少 YAML frontmatter"
                    ):
                        issues.append(f"{file} · {exc}")
                    continue
                if skill.name in skills:
                    issues.append(
                        f"重名 {skill.name} · 采用 {skills[skill.name].path}，跳过 {file}"
                    )
                    continue
                if len(skill.description) > 1024:
                    issues.append(f"{file} · 描述超过 1024 个字符")
                skills[skill.name] = skill
        except (OSError, ValueError) as exc:
            issues.append(f"跳过 {root} · {exc}")
    return skills, issues


def catalog(skills: Iterable[Skill]) -> str:
    """把自动可见的技能转换为 XML 索引，没有匹配项时返回空字符串。"""
    rows = [
        f"<skill><name>{s.name}</name><description>{escape(s.description)}</description>"
        f"<location>{escape(s.path.as_posix())}</location></skill>"
        for s in skills
        if not s.manual
    ]
    if not rows:
        return ""
    return "\n".join(
        [
            "任务匹配时先用 read 读取技能。引用文件相对于技能目录，调用时使用绝对路径。",
            "<available_skills>",
            *rows,
            "</available_skills>",
        ]
    )


def expand(skills: dict[str, Skill], text: str) -> str:
    """将 /skill:name 与参数展开为一条用户消息。未知名称原样返回，入口被替换时抛出异常。"""
    if not text.startswith("/skill:"):
        return text
    name, _, args = text[7:].partition(" ")
    skill = skills.get(name)
    if not skill:
        return text
    if not _regular(skill.path):
        raise ValueError(f"技能不存在或不可用：{name}")
    current, body = parse_file(skill.path)
    if current.name != name:
        raise ValueError("技能名称已经变化，请重新启动。")
    args = args.strip()
    block = (
        f'<skill name="{name}" location="{escape(skill.path.as_posix())}">\n'
        f"引用基准目录 {skill.path.parent.as_posix()}\n\n{body}\n</skill>"
    )
    return block + ("\n\n" + args if args else "")


def sources(app: App) -> list[Path]:
    """按应用选项选择技能根。只有信任项目时才扫描项目目录和到仓库根的祖先目录。"""
    args, cwd = app.args, app.agent.manager.cwd
    explicit = []
    for path in args.skill:
        # 显式路径相对于会话的工作目录。保留链接检查，不在此处调用 resolve。
        candidate = Path(os.path.abspath(cwd / path.expanduser()))
        if not candidate.is_dir() and not (candidate.suffix == ".md" and _regular(candidate)):
            print("技能诊断", candidate, "· 找不到技能目录或 Markdown 文件")
            continue
        explicit.append(candidate)
    if args.no_skills:
        return explicit
    roots = [args.agent_dir.expanduser() / "skills"]
    if args.trust_project:
        roots.append(cwd / ".pi" / "skills")
        for base in (cwd, *cwd.parents):
            roots.append(base / ".agents" / "skills")
            if (base / ".git").exists():
                break
    return [*roots, *explicit, EXAMPLES]


def install(app: App) -> dict[str, Skill]:
    """为 app 安装技能索引、显式展开和受限读取，返回已发现的技能。"""
    skills, issues = discover(sources(app))
    for issue in issues:
        print("技能诊断", issue)
    templates = discover_templates(
        app.agent.manager.cwd,
        app.args.agent_dir,
        trusted=app.args.trust_project,
        paths=app.args.prompt_template,
        defaults=not app.args.no_prompt_templates,
    )

    app.reserved.update(
        {
            "/session",
            "/tree",
            "/fork",
            "/fork-at",
            "/clone",
            "/label",
            "/summarize",
            "/compact",
            "/tokens",
        }
    )

    def expand_input(text: str) -> str:
        if app.is_command(text):
            return text
        return expand_template(templates, expand(skills, text))

    app.expand = expand_input
    if index := catalog(skills.values()):
        app.sections["skills"] = index

    async def show(_: str) -> None:
        for skill in skills.values():
            print(skill.name, "手动" if skill.manual else "自动", skill.path)

    async def show_templates(_: str) -> None:
        for template in templates.values():
            print("/" + template.name, template.hint, template.description, template.path)

    app.commands["/prompts"] = show_templates
    app.commands["/skills"] = show
    # 普通文件仍走 S02 的路径检查。新增的绝对路径仅指向发现过的入口或其参考文档。
    allowed = {s.path for s in skills.values()}
    for skill in skills.values():
        if skill.path.name == "SKILL.md":
            folder = skill.path.parent / "references"
            if folder.is_dir() and not folder.is_symlink() and folder.resolve() == folder:
                allowed.update(
                    p for p in folder.iterdir() if p.suffix in {".md", ".txt"} and _regular(p)
                )
    if allowed:
        original = app.agent.tools["read"]

        def read(path, offset=1, limit=None, *, cancelled=None):
            file = Path(path)
            if file in allowed and _regular(file):
                return read_page(file, offset, limit, cancelled=cancelled)
            return original.execute(path, offset, limit, cancelled=cancelled)

        app.agent.tools["read"] = replace(
            original,
            execute=read,
            fields={
                **original.fields,
                "path": "顶层文本文件名，或技能索引中的绝对路径及其 references 文档",
            },
        )
    return skills


def replay() -> Scripted:
    """分别读取技能、引用文档和项目源码，只回放模型的选择。"""
    return Scripted(
        [
            ToolCall(
                "skill", "read", {"path": (EXAMPLES / "boundary-review/SKILL.md").as_posix()}
            )
        ],
        [
            ToolCall(
                "ref",
                "read",
                {"path": (EXAMPLES / "boundary-review/references/report.md").as_posix()},
            )
        ],
        [ToolCall("code", "read", {"path": "shipping.py"})],
        [Text("临界值用例需要单独核对。")],
    )


async def demo(app: App) -> None:
    """运行真实循环并展示索引、自动读取和显式展开的可见性差异。"""
    if app.args.no_skills:
        print("已禁用技能，当前没有技能索引或可展开的命令。")
        return
    await app.agent.prompt("用合适的技能核对边界。")
    requests = app.agent.backend.requests
    print("首轮有索引", "<available_skills>" in requests[0][0].text)
    print("首轮有正文", "# 边界审查" in requests[0][0].text)
    print("下一轮有正文", "# 边界审查" in requests[1][-1].text)
    print("正文已到，参考尚未到", "# 报告格式" not in str(requests[1]))
    print("第三轮有参考", "# 报告格式" in requests[2][-1].text)
    print("历史回执", [m["toolCallId"] for m in app.agent.history if m["role"] == "toolResult"])
    print("手动展开", app.expand("/skill:review-note 已核对比较符"))


def main() -> None:
    """启动技能章节。命令行参数和运行错误由公共入口报告。"""
    launch(PROMPT, install, replay, demo)


if __name__ == "__main__":
    main()
