"""独立子进程入口。只通过标准输入接收一个任务，通过 JSONL 报告消息边界与最终结果。"""

import asyncio
import json
import os
import sys
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

from mini_pi.ai import AssistantMessage, Text, ToolCall, ToolResult
from mini_pi.ai.streaming import open_stream_provider
from mini_pi.config import Settings
from mini_pi.core.replay import Scripted
from mini_pi.session.context import Prompt
from mini_pi.tools import build_tools
from s08_context_engineering.code import ContextAgent

ROLES = {
    "scout": "只读定位员。根据任务读取文件，返回关键行和依据，不要猜测。",
    "reviewer": "只读审查员。验证给出的结论，必要时读取文件，指出遗漏的测试。",
}


async def work(request: dict, report: Callable[[dict], None] | None = None) -> dict:
    """用 report 发送 request 的进度，返回有限长度的结论与统计，模型错误向上传递。"""
    cwd = Path(request["cwd"]).resolve(strict=True)
    role = ROLES[request["agent"]]
    tools = build_tools(cwd, read_only=True)
    # 子进程复用模型设置，不恢复父会话，不扫描项目扩展，也不给自己注册 subagent。
    prompt = Prompt({"preamble": role}, [])
    if request["offline"]:
        model = Scripted(
            [ToolCall("child-read", "read", {"path": "shipping.py"})],
            [Text("独立审查结束。")],
        )
        connection = nullcontext(model)
    else:
        config = Settings(**request["model"], api_key=os.environ["MINI_PI_WORKER_KEY"])
        connection = open_stream_provider(config)
    async with connection as backend:
        agent = ContextAgent(backend, tools, prompt)
        agent.max_turns = 4
        used = []

        def observe(event):
            if event.type == "tool_execution_start":
                used.append(event.call.name)
            if not report or event.type != "message_end":
                return
            # 只传递用量和配对信息，原始工具正文留在子进程。
            message = event.message
            if isinstance(message, AssistantMessage):
                report(
                    {
                        "type": "message_end",
                        "turn": event.turn,
                        "message": {
                            "role": "assistant",
                            "usage": {
                                "totalTokens": message.usage.total if message.usage else 0
                            },
                            "tools": [call.name for call in message.tool_calls],
                        },
                    }
                )
            elif isinstance(message, ToolResult):
                report(
                    {
                        "type": "message_end",
                        "turn": event.turn,
                        "message": {
                            "role": "toolResult",
                            "toolCallId": message.call_id,
                            "isError": message.is_error,
                        },
                    }
                )

        agent.subscribe(observe)
        answer = await agent.prompt(request["task"])
        if request["offline"]:
            page = next(m for m in agent.state.messages if isinstance(m, ToolResult))
            if page.is_error:
                raise ValueError("样例读取失败。")
            answer += (
                " 比较条件为严格大于。"
                if "subtotal > 100" in page.text
                else " 请复核比较条件。"
            )
        return {"answer": answer[:4000], "turns": agent.state.turn, "tools": used}


def main() -> None:
    """从标准输入读取 UTF-8 JSON。失败只输出异常类型并以非零状态退出。"""

    def report(event: dict) -> None:
        print(json.dumps(event), flush=True)

    try:
        result = asyncio.run(work(json.load(sys.stdin.buffer), report))
    except Exception as exc:
        report({"type": "error", "error": type(exc).__name__})
        raise SystemExit(1) from None
    report({"type": "result", "answer": result["answer"]})


if __name__ == "__main__":
    main()
