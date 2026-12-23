"""S04 · 将 Agent 事件渲染为文本或可核对的事件日志。"""

from mini_pi.ai import AssistantMessage, ToolResult, UserMessage
from mini_pi.tools import result_preview
from s04_streaming_events.events import Event


class Console:
    """消费事件的终端视图。增量直接打印，完整消息只用于结束一行。"""

    def __init__(self, verbose: bool = False) -> None:
        """verbose 控制是否逐条显示事件名、轮次和运行结果。"""
        self.verbose = verbose
        self.writing = False

    async def __call__(self, event: Event) -> None:
        """显示 event 的可见字段，返回 None，不输出原始 HTTP 报文。"""
        if self.verbose:
            detail = event.delta if event.type == "message_update" else event.status
            if event.tool_delta is not None:
                part = event.tool_delta
                detail = f"参数块 [{part.index}] · 新增 {len(part.fragment)} 字符"
            if event.type in {"message_start", "message_end"}:
                if isinstance(event.message, ToolResult):
                    detail = f"ToolResult [{event.message.call_id}]"
                elif isinstance(event.message, UserMessage):
                    detail = f"UserMessage · {event.status}"
                else:
                    detail = (
                        type(event.message).__name__
                        if event.message is not None
                        else "AssistantMessage"
                    )
            print(f"[{event.turn} {event.type}] {detail}", flush=True)
        if event.type == "message_update" and event.delta and not self.verbose:
            print(event.delta, end="", flush=True)
            self.writing = True
        elif event.type == "message_end" and isinstance(event.message, AssistantMessage):
            if self.writing:
                print()
                self.writing = False
        elif (
            event.type == "message_end"
            and isinstance(event.message, UserMessage)
            and event.status != "prompt"
        ):
            print(f"[{event.status}] {event.message.text}")
        elif event.type == "tool_execution_start":
            print(f"  {event.call.name} [{event.call.id}] · {event.status}", flush=True)
        elif event.type == "tool_execution_update":
            print(f"  [{event.call.id}] {event.delta.rstrip()}", flush=True)
        elif event.type == "tool_execution_end" and isinstance(event.message, ToolResult):
            result = event.message
            status = "失败" if result.is_error else "完成"
            print(
                f"  [{result.call_id}] {status} · {result_preview(result.text, 72)}", flush=True
            )
        elif event.type == "agent_end" and self.writing:
            print()
            self.writing = False
