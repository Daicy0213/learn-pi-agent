"""离线实验。生成一个有 2002 行的临时文件，观察指定行数和自动截断如何影响结果。"""

from pathlib import Path
from tempfile import TemporaryDirectory

from mini_pi.chat import result_preview
from s02_tool_use.code import build_tools, dispatch


def main() -> None:
    """在临时目录里执行三次真实 read，打印模型可见的续读提示，文件错误向上传递。"""
    with TemporaryDirectory() as folder:
        target = Path(folder) / "pages.txt"
        lines = [f"第 {n} 行 · 示例" for n in range(1, 2003)]
        target.write_bytes("\n".join(lines).encode("utf-8"))
        tools = build_tools(target.parent, read_only=True)
        for options in ({}, {"offset": 2001, "limit": 1}, {"offset": 2002}):
            arguments = {"path": target.name, **options}
            page = dispatch(tools, "read", arguments)
            print(f"read {arguments}")
            print(result_preview(page))


if __name__ == "__main__":
    main()
