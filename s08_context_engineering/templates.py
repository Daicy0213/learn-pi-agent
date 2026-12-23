"""S08 · 将可信 Markdown 模板按名称展开为用户文本，不执行命令。"""

import re
import warnings
from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Template:
    """名称来自文件名。description 与 hint 仅供界面展示，body 参与替换。"""

    name: str
    path: Path
    body: str
    description: str
    hint: str = ""


def parse_args(text: str) -> list[str]:
    """拆分模板参数，保留空引号、单词内撇号和未闭合引号。无 shell 展开。"""
    args = []
    i = 0
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        value = ""
        if text[i] in ("'", '"'):
            start, quote = i, text[i]
            i += 1
            while i < len(text) and text[i] != quote:
                if text[i] == "\\" and text[i + 1 : i + 2] == quote:
                    i += 1
                value += text[i]
                i += 1
            if i == len(text):
                i, value = start, ""
            else:
                i += 1
        while i < len(text) and not text[i].isspace():
            value += text[i]
            i += 1
        args.append(value)
    return args


_PLACEHOLDER = re.compile(
    r"\$\{(\d+|ARGUMENTS|@):-([^}]*)\}|\$\{@:(\d+)(?::(\d+))?\}|\$(ARGUMENTS|@|\d+)"
)


def substitute(body: str, args: list[str]) -> str:
    """只扫描一次正文。支持位置、全部参数、默认值和切片，缺失参数按空串处理。"""

    def replace(match: re.Match) -> str:
        target, fallback, start, length, simple = match.groups()
        if start is not None:
            left = max(0, int(start) - 1)
            right = left + int(length) if length is not None else None
            return " ".join(args[left:right])
        key = target or simple
        if key in ("@", "ARGUMENTS"):
            value = " ".join(args)
        else:
            index = int(key) - 1
            value = args[index] if 0 <= index < len(args) else ""
        return value or fallback or ""

    return _PLACEHOLDER.sub(replace, body)


def _read(path: Path) -> Template:
    body = path.read_text(encoding="utf-8-sig")
    meta = {}
    if body.startswith("---\n"):
        closing = re.search(r"^---[ \t]*$", body[4:], re.M)
        if closing is None:
            raise ValueError("模板头未闭合")
        meta = yaml.safe_load(body[4 : 4 + closing.start()]) or {}
        if not isinstance(meta, dict):
            raise ValueError("模板头需要字段名和值")
        body = body[4 + closing.end() :].lstrip("\n")
    line = next((x for x in body.splitlines() if x.strip()), "")
    description = meta.get("description")
    if not isinstance(description, str) or not description:
        description = line[:60] + ("..." if len(line) > 60 else "")
    hint = meta.get("argument-hint")
    return Template(path.stem, path, body, description, hint if isinstance(hint, str) else "")


def discover_templates(
    cwd: Path,
    agent_dir: Path,
    *,
    trusted: bool = False,
    paths: list[Path] | None = None,
    defaults: bool = True,
) -> dict[str, Template]:
    """按全局、可信项目、显式路径的顺序读取直接子文件。同名保留先到者，失败给出警告。"""
    roots = [agent_dir.expanduser() / "prompts"] if defaults else []
    if defaults and trusted:
        roots.append(cwd / ".pi" / "prompts")
    roots.extend(cwd / p.expanduser() for p in paths or [])
    templates = {}
    for root in roots:
        try:
            files = sorted(root.glob("*.md")) if root.is_dir() else [root]
            for file in files:
                if not file.is_file() or file.suffix != ".md":
                    continue
                try:
                    template = _read(file)
                except (OSError, UnicodeError, ValueError, yaml.YAMLError) as exc:
                    warnings.warn(f"跳过模板 {file} · {type(exc).__name__}", stacklevel=2)
                    continue
                if first := templates.get(template.name):
                    warnings.warn(f"模板重名，保留 {first.path}，忽略 {file}", stacklevel=2)
                else:
                    templates[template.name] = template
        except OSError as exc:
            warnings.warn(f"无法读取模板目录 {root} · {exc}", stacklevel=2)
    return templates


def expand_template(templates: dict[str, Template], text: str) -> str:
    """将匹配的 /名称 展开一次，普通输入和未知名称原样返回。"""
    match = re.fullmatch(r"/(\S+)(?:\s+(.*))?", text, re.S)
    if not match or not (template := templates.get(match[1])):
        return text
    return substitute(template.body, parse_args(match[2] or ""))
