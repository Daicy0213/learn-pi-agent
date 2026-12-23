"""显式运行 pytest -m live 时，使用真实模型和独立文件检查第二阶段的流式交互。"""

import argparse
import asyncio
import shutil
from pathlib import Path

import pytest

from mini_pi.ai import ToolResult, UserMessage
from mini_pi.ai.streaming import open_stream_provider
from mini_pi.config import settings
from mini_pi.core.agent import Agent
from mini_pi.core.events import Event
from mini_pi.tools import build_tools
from mini_pi.workspace import EXAMPLE
from s04_streaming_events import code as s04
from s05_stateful_agent import code as s05
from s06_steering_followup import code as s06
from s07_tool_execution import code as s07

pytestmark = pytest.mark.live


@pytest.mark.parametrize(
    ("lesson", "protocol"),
    [(s04, "chat"), (s04, "messages"), (s05, "chat"), (s06, "chat"), (s07, "chat")],
)
def test_streaming_lesson(tmp_path: Path, lesson, protocol: str) -> None:
    """验证 lesson 的默认任务经指定协议获得文件证据和文本增量，写入仅可能发生在 tmp_path。"""
    shutil.copyfile(EXAMPLE, tmp_path / EXAMPLE.name)
    tools = build_tools(tmp_path)
    events = []

    async def observe(event: Event) -> None:
        events.append(event)

    async def scenario() -> None:
        async with open_stream_provider(settings("deepseek", protocol=protocol)) as provider:
            if lesson is s04:
                answer = await s04.run_loop(
                    provider, [UserMessage(lesson.PROMPT)], tools, observe
                )
            else:
                executor = None
                if lesson is s07:
                    executor = s07.setup(
                        tools, argparse.Namespace(serial=False, read_only=True)
                    )
                agent = (
                    lesson.Agent(provider, tools, executor=executor)
                    if lesson is s07
                    else lesson.Agent(provider, tools)
                )
                agent.subscribe(observe)
                if lesson is s06:

                    def steer_once(event: Event) -> None:
                        if event.type == "turn_start" and event.turn == 1:
                            agent.steer("简短回答。")
                            agent.follow_up("用一句话给出最重要的测试。")

                    agent.subscribe(steer_once)
                answer = await agent.prompt(lesson.PROMPT)
            assert answer.strip()

    asyncio.run(scenario())
    assert events[-1].status == "ok"
    assert any(e.type == "message_update" and e.delta for e in events)
    assert any(
        isinstance(e.message, ToolResult) and "subtotal > 100" in e.message.text for e in events
    )
    if lesson is s06:
        assert [
            e.status
            for e in events
            if e.type == "message_end" and isinstance(e.message, UserMessage)
        ] == [
            "prompt",
            "steer",
            "follow_up",
        ]
    if lesson is s07:
        assert any(e.type == "tool_execution_update" for e in events)


@pytest.mark.parametrize("protocol", ["chat", "messages"])
def test_read_range_live(tmp_path: Path, protocol: str) -> None:
    """验证指定协议下的真实模型使用整数分页参数读取测试文件，只有目标行送入历史。"""
    source = tmp_path / "pages.txt"
    source.write_bytes(b"before\n" * 2000 + b"violet-724\nafter")
    events = []

    async def scenario():
        async with open_stream_provider(settings("deepseek", protocol=protocol)) as provider:
            agent = Agent(provider, build_tools(tmp_path, read_only=True))
            agent.subscribe(events.append)
            answer = await agent.prompt(
                "请调用 read，path 为 pages.txt，offset 为 2001，limit 为 1。"
                "只回答该行的标记，不要继续读。"
            )
            assert "violet-724" in answer

    asyncio.run(scenario())
    first = next(e for e in events if e.type == "tool_execution_end")
    assert first.call.arguments == {"path": source.name, "offset": 2001, "limit": 1}
    assert first.message.text.startswith("violet-724\n\n[")
    assert "offset=2002" in first.message.text
    assert "before" not in first.message.text and "after" not in first.message.text
