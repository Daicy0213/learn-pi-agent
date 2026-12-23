"""S07 · 为独立读取启用并发，用流式搜索、执行前拦截与结果处理观察工具生命周期。"""

from mini_pi.ai import Text, ToolCall, ToolResult
from mini_pi.ai.streaming import StreamProvider
from mini_pi.config import MAX_TURNS
from mini_pi.core.console import Console, run_chapter
from mini_pi.core.replay import Scripted
from mini_pi.tools import Tool
from s06_steering_followup.code import Agent as QueuedAgent
from s06_steering_followup.queues import Mode
from s07_tool_execution.executor import ToolExecutor
from s07_tool_execution.workspace_tools import setup as setup

PROMPT = (
    "请在同一轮分别调用 read 读取 shipping.py、search 在文件中检索 subtotal。"
    "根据结果解释边界错误，不要修改文件。"
)


class Agent(QueuedAgent):
    """沿用 S06 的投递与停止检查，只替换本轮处理工具调用的函数。"""

    def __init__(
        self,
        provider: StreamProvider,
        tools: dict[str, Tool],
        *,
        executor: ToolExecutor | None = None,
        max_turns: int = MAX_TURNS,
        steering_mode: Mode = "one-at-a-time",
        follow_up_mode: Mode = "one-at-a-time",
    ) -> None:
        """绑定执行器，未指定时串行。模型、工具、预算和投递模式交给 S06 校验。"""
        super().__init__(
            provider,
            tools,
            max_turns=max_turns,
            steering_mode=steering_mode,
            follow_up_mode=follow_up_mode,
        )
        self.executor = executor or ToolExecutor()
        self.execute = self.executor.submit


async def demo(
    tools: dict[str, Tool], executor: ToolExecutor, console: Console, **modes: Mode
) -> None:
    """在独立工作区用 tools、executor 和 console 演示两批调用及结果顺序，异常向上传递。"""
    provider = Scripted(
        [
            ToolCall("s", "search", {"path": "shipping.py", "query": "subtotal"}),
            ToolCall("r", "read", {"path": "shipping.py"}),
        ],
        [
            ToolCall("w", "write", {"path": "notes.md", "content": "检查边界"}),
            ToolCall("v", "read", {"path": "notes.md"}),
        ],
        [Text("两批调用完成。请查看写入策略和结果顺序。")],
    )
    agent = Agent(provider, tools, executor=executor, **modes)
    agent.subscribe(console)
    await agent.prompt("读取、搜索、写入和核对")
    print(
        "历史中的结果顺序",
        [m.call_id for m in agent.state.messages if isinstance(m, ToolResult)],
    )


def main() -> None:
    """安装搜索与执行策略后启动本章 Agent。参数错误时非零退出。"""
    run_chapter(PROMPT, demo, queues=True, setup=setup, agent_type=Agent)


if __name__ == "__main__":
    main()
