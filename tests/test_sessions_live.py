"""使用独立的无私密信息样例检查第三阶段的真实 DeepSeek 请求。"""

import asyncio
from pathlib import Path

import pytest

from mini_pi.ai import ToolSpec
from mini_pi.ai.streaming import open_stream_provider
from mini_pi.config import settings
from mini_pi.session.agent_session import AgentSession
from mini_pi.session.compaction import Budget, measure
from mini_pi.session.context import Prompt
from mini_pi.session.manager import SessionManager
from mini_pi.tools import build_tools
from s08_context_engineering.code import ContextAgent

pytestmark = pytest.mark.live


@pytest.mark.parametrize("protocol", ["chat", "messages"])
def test_live_resume_and_compact(tmp_path: Path, protocol: str) -> None:
    """用指定协议检查系统指令、用量、重启和摘要后问答。仅发送测试代号与固定指令。"""
    config = settings("deepseek", protocol=protocol)
    instructions = Prompt({"preamble": "按要求简短回答。每次回答以 Z9 开头。"}, [])
    directory = tmp_path / "sessions"

    async def scenario() -> None:
        async with open_stream_provider(config) as provider:

            def load(manager):
                return AgentSession(
                    provider,
                    {},
                    manager,
                    instructions,
                    budget=Budget(keep=1, enabled=False),
                    service=config.provider,
                    model=config.model,
                    api=protocol,
                )

            agent = load(SessionManager(tmp_path, directory))
            answer = await agent.prompt(
                "本次任务的代号是 PINE42，以后被问到时请准确回答代号。仅本轮只需回复已记录。"
            )
            assert "Z9" in answer
            assert measure(agent.manager.branch_path()).usage > 0
            reopened = load(SessionManager.open(agent.manager.file))
            key = await reopened.compact(
                "原样记录用户给出的代号。区分仅适用于第一轮的格式要求和后续任务。"
            )
            e = reopened.manager.by_id[key]
            assert "PINE42" in e["summary"] and e["usage"]["totalTokens"] > 0
            resumed = load(SessionManager.open(agent.manager.file))
            assert "PINE42" in await resumed.prompt("之前用户给出的代号是什么？")

    asyncio.run(scenario())


def test_live_branch_from_tool_result(tmp_path: Path) -> None:
    """真实读取独立文件，再恢复并总结离开的分支，检查跨分支的文件证据和来源。"""
    config = settings("deepseek", protocol="chat")
    (tmp_path / "sample.txt").write_text("标记为 BLUE319。", encoding="utf-8")
    tools = build_tools(tmp_path, read_only=True)
    specs = [
        ToolSpec(name, tool.description, tool.parameters()) for name, tool in tools.items()
    ]
    instructions = Prompt.build(
        tmp_path, tmp_path / "agent", specs, context_files=False, model=config.model
    )
    manager = SessionManager(tmp_path, tmp_path / "sessions")

    async def scenario() -> None:
        async with open_stream_provider(config) as provider:

            def load(m):
                return AgentSession(
                    provider,
                    tools,
                    m,
                    instructions,
                    service=config.provider,
                    model=config.model,
                    budget=Budget(enabled=False),
                )

            initial = load(manager)
            await initial.prompt("等下一条指令再读文件。只回答准备好了。")
            base = manager.leaf_id
            answer = await initial.prompt("请调用 read 读取 sample.txt，只答文件中的标记。")
            assert "BLUE319" in answer
            assert any(m["role"] == "toolResult" for m in manager.messages())
            old = manager.leaf_id
            resumed = load(SessionManager.open(manager.file))
            await resumed.navigate(base, summarize=True, focus="原样保留已核实的标记。")
            summary = resumed.manager.entries[-1]
            assert summary["parentId"] == base and summary["fromId"] == old
            assert "BLUE319" in summary["summary"]
            assert summary["details"]["readFiles"] == ["sample.txt"]
            assert not any(m["role"] == "toolResult" for m in resumed.manager.messages())

    asyncio.run(scenario())


@pytest.mark.parametrize("protocol", ["chat", "messages"])
def test_live_two_message_layers(protocol: str) -> None:
    """用两个协议验证 S08 的系统分节与临时变换，仅发送固定样例。"""

    async def scenario() -> None:
        def transform(history):
            history[0]["content"] = "测试编号是 OAK735。"
            return history

        async with open_stream_provider(settings("deepseek", protocol=protocol)) as provider:
            agent = ContextAgent(
                provider,
                {},
                Prompt({"preamble": "请只输出测试编号。"}, []),
                transform=transform,
            )
            agent.add_context({"role": "custom", "content": "工作草稿", "display": False})
            answer = await agent.prompt("测试编号是什么？")
            assert "OAK735" in answer
            assert agent.history[0]["content"] == "工作草稿"

    asyncio.run(scenario())
