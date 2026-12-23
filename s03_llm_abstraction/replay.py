"""用固定的两步决策检查文件读取和消息回传，无需密钥或网络。"""

from dataclasses import dataclass

from s03_llm_abstraction.model import (
    AssistantMessage,
    Message,
    Text,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)


@dataclass
class Replay:
    """读取 path 的第一页，检查可见正文是否包含 needle。每次任务只提出一次调用。"""

    path: str
    needle: str

    def complete(self, messages: list[Message], tools: list[ToolSpec]) -> AssistantMessage:
        """按最后一条消息返回调用或匹配结果，缺少 read 或结果无法配对时抛出 ValueError。"""
        if not messages:
            raise ValueError("请先提交一条用户消息。")
        if isinstance(messages[-1], UserMessage):
            if not any(spec.name == "read" for spec in tools):
                raise ValueError("回放需要 read 工具。")
            return AssistantMessage((ToolCall("r1", "read", {"path": self.path}),))

        result = messages[-1]
        if not isinstance(result, ToolResult) or result.call_id != "r1":
            raise ValueError("回放需要 r1 的工具结果。")
        if result.is_error:
            return AssistantMessage((Text("读取失败："), Text(result.text)))
        body, separator, notice = result.text.rpartition("\n\n")
        if separator and notice.startswith("[已显示第 ") and "offset=" in notice:
            if self.needle not in body:
                return AssistantMessage((Text(f"本页未找到，尚未检查后续内容。{notice}"),))
        elif result.text.startswith("[第 ") and "未返回残行" in result.text:
            return AssistantMessage((Text(result.text),))
        else:
            body = result.text
        return AssistantMessage(
            (Text(f"找到 {self.needle!r}："), Text(str(self.needle in body)))
        )


if __name__ == "__main__":
    from s03_llm_abstraction.code import main

    main(replay=True)
