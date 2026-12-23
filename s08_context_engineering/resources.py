"""S08 · 发现项目说明，按信任设置组装具名系统分节。"""

import warnings
from dataclasses import asdict, dataclass
from html import escape
from pathlib import Path

from mini_pi.ai import ToolSpec
from s08_context_engineering.messages import SystemRecord

NAMES = ("AGENTS.override.md", "AGENTS.md", "AGENTS.MD", "CLAUDE.md", "CLAUDE.MD")


def _candidate(directory: Path) -> Path | None:
    return next((directory / name for name in NAMES if (directory / name).is_file()), None)


def _shadowed(cwd: Path) -> Path | None:
    # 嵌套 worktree 的同名说明会遮蔽主仓库的副本。普通子目录仍继承祖先规则。
    for root in (cwd, *cwd.parents):
        dot = root / ".git"
        if dot.is_dir():
            return None
        if not dot.is_file():
            continue
        try:
            key, _, path = dot.read_text(encoding="utf-8").partition(":")
            if key != "gitdir":
                return None
            gitdir = (root / path.strip()).resolve()
            common = (
                gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()
            ).resolve()
            main = common.parent
            current = _candidate(root)
            if current and main in root.parents and common == (main / ".git").resolve():
                return main / current.name
        except OSError:
            return None
        return None
    return None


def discover_context(cwd: Path, agent_dir: Path) -> list[tuple[Path, str]]:
    """先读全局说明，再从根目录走到 cwd。每层选一个可读文件，按真实路径去重。"""
    cwd = cwd.resolve()
    hidden = _shadowed(cwd)
    seen = set()
    files = []
    for index, directory in enumerate((agent_dir.resolve(), *reversed(cwd.parents), cwd)):
        for name in NAMES:
            path = directory / name
            if not path.is_file():
                continue
            canonical = path.resolve()
            if canonical in seen or (index and path == hidden):
                break
            try:
                body = path.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                warnings.warn(f"跳过不可读说明文件 {path}", stacklevel=2)
                continue
            files.append((path, body))
            seen.add(canonical)
            break
    return files


def _rules(names: set[str]) -> str:
    guidelines = {
        "read": "先读取文件再判断其内容。续读时使用结果给出的 offset。",
        "search": "需要定位字面量时可以用 search 搜索原文件。",
        "edit": "只替换唯一匹配的原文，修改后重新读取核对。",
        "write": "write 只能创建新文件。",
        "bash": "只使用工具声明列出的只读命令。",
    }
    rules = [rule for name, rule in guidelines.items() if name in names]
    rules.append("简洁回答。说明依据，清楚标出相关路径。")
    return "\n".join("- " + rule for rule in dict.fromkeys(rules))


@dataclass
class Prompt:
    """一次装配的系统状态。sections 为具名分节，forced 为可选的完全替换文本。"""

    sections: dict[str, str]
    sources: list[Path]
    forced: str | None = None

    @classmethod
    def build(
        cls,
        cwd: Path,
        agent_dir: Path,
        specs: list[ToolSpec],
        *,
        model: str = "",
        custom: str | None = None,
        append: str | None = None,
        force: str | None = None,
        context_files: bool = True,
        trusted: bool = False,
    ) -> "Prompt":
        """按工具、模型和项目组装分节。trusted 允许项目 .pi 配置，读失败抛出异常。"""
        if force is not None:
            return cls({}, [], force)
        files = discover_context(cwd, agent_dir) if context_files else []
        sources = []

        def read_setting(name: str, explicit: str | None) -> str:
            if explicit is not None:
                return explicit
            local = cwd / ".pi" / name
            path = local if trusted and local.is_file() else agent_dir / name
            if not path.is_file():
                return ""
            sources.append(path)
            return path.read_text(encoding="utf-8-sig").strip()

        base = read_setting("SYSTEM.md", custom)
        extra = read_setting("APPEND_SYSTEM.md", append)
        sections = {
            "preamble": base or "你是编程助手。根据工作区中的证据回答问题，按用户要求使用工具。"
        }
        if not base:
            sections["tools"] = (
                "\n".join(f"- {s.name} · {s.description}" for s in specs) or "无"
            )
            sections["rules"] = _rules({s.name for s in specs})
        if extra:
            sections["addendum"] = extra
        if files:
            sections["project_context"] = "\n\n".join(
                f'<project_instructions path="{escape(str(path))}">\n'
                f"{body}\n</project_instructions>"
                for path, body in files
            )
        if model:
            sections["model"] = model
        sections["cwd"] = cwd.resolve().as_posix()
        wrapped = {
            k: v if k == "preamble" else f"<{k}>\n{v}\n</{k}>" for k, v in sections.items()
        }
        return cls(wrapped, sources + [path for path, _ in files])

    def state(self, specs: list[ToolSpec]) -> SystemRecord:
        """将当前工具的声明与指令组合为完整系统快照，排除 Python 执行函数。"""
        state: SystemRecord = {
            "role": "system",
            "content": self.forced or "",
            "toolsAdded": [asdict(s) for s in specs],
        }
        if self.forced is None:
            state["sections"] = dict(self.sections)
        return state
