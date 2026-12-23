"""显式加载的独立示例。演示命令和串联的结果处理，不读额外文件。"""

from mini_pi.ai import ToolCall, ToolResult


def register(pi) -> None:
    """向 pi 注册 /outline-info，给大纲回执追加定义数量。重名由宿主报告。"""

    seen = []

    def received(info: dict) -> None:
        seen.append(info["id"])

    def count(call: ToolCall, result: ToolResult) -> ToolResult | None:
        if call.name == "outline" and not result.is_error:
            total = sum(row.split(" ")[0].isdigit() for row in result.text.splitlines())
            return ToolResult(call.id, f"{result.text}\n定义数量 {total}")
        return None

    # 这个频道只传递大纲的来源信息，计数回执仍由 tool_result 返回。
    off = pi.events.on("review:outline", received)
    pi.on("session_shutdown", lambda _: off())
    pi.register_command("outline-info", lambda _: print("已观察的大纲调用", len(seen)))
    pi.on("tool_result", count)
