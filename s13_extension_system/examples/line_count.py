"""显式加载的独立示例。演示命令和串联的结果处理，不读额外文件。"""

from mini_pi.ai import ToolCall, ToolResult


def register(pi) -> None:
    """向 pi 注册 /outline-info，给大纲回执追加定义数量。重名由宿主报告。"""

    def count(call: ToolCall, result: ToolResult) -> ToolResult | None:
        if call.name == "outline" and not result.is_error:
            total = sum(row.split(" ")[0].isdigit() for row in result.text.splitlines())
            return ToolResult(call.id, f"{result.text}\n定义数量 {total}")
        return None

    pi.register_command("outline-info", lambda _: print("已开启大纲计数。"))
    pi.on("tool_result", count)
