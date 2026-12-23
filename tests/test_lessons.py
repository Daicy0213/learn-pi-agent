"""离线重放三章的模型交互，检查每次请求的消息和副作用。"""

import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest
from openai.types.chat import ChatCompletion

from mini_pi.ai import Text, ToolCall, ToolResult, UserMessage
from mini_pi.ai.providers.openai_compatible import (
    ChatCompletions,
    checked_reply,
    decode,
    encode,
)
from mini_pi.config import MAX_TURNS, settings
from mini_pi.tools import build_tools
from mini_pi.workspace import EXAMPLE
from s01_agent_loop import code as s01
from s02_tool_use import code as s02
from s03_llm_abstraction import code as s03
from s03_llm_abstraction.replay import Replay


def _call(key: str, name: str = "read", args: str = '{"path":"shipping.py"}') -> dict:
    return {"type": "function", "id": key, "function": {"name": name, "arguments": args}}


def _reply(*calls: dict, text: str | None = None) -> ChatCompletion:
    message = {"role": "assistant", "content": text, "tool_calls": list(calls) or None}
    reason = "tool_calls" if calls else "stop"
    return ChatCompletion(
        id="offline",
        created=0,
        model="test",
        object="chat.completion",
        choices=[{"index": 0, "finish_reason": reason, "message": message}],
    )


def _client(*replies: ChatCompletion) -> Mock:
    responses = iter(replies)
    client = Mock()
    client.history = []

    def create(**request):
        # 模拟 HTTP 发送时的快照，避免后来追加的消息改变先前的请求。
        client.history.append(deepcopy(request["messages"]))
        return next(responses)

    client.chat.completions.create.side_effect = create
    return client


def test_s01_round_trip() -> None:
    """一次读文件要用两轮，第二次请求包含调用及关联结果。"""
    client = _client(_reply(_call("r1"), text="先确认"), _reply(text="8 元"))
    messages = [UserMessage("运费？")]
    tools = build_tools(EXAMPLE.parent, read_only=True)
    assert s01.agent_loop(ChatCompletions(client, "test"), messages, tools) == "8 元"
    first, second = client.history
    assert first == [{"role": "user", "content": "运费？"}]
    assert second[1]["tool_calls"][0]["id"] == second[2]["tool_call_id"] == "r1"
    assert "subtotal > 100" in second[2]["content"]
    assert len(messages) == 4
    assert list(tools) == ["read"]


def test_s01_no_tools_and_turn_limit() -> None:
    """直接回答只请求一次，反复请求工具则按上限停止。"""
    client = _client(_reply(text="你好"))
    tools = build_tools(EXAMPLE.parent, read_only=True)
    assert (
        s01.agent_loop(ChatCompletions(client, "test"), [UserMessage("问候")], tools) == "你好"
    )
    assert len(client.history) == 1
    repeating = _client(*[_reply(_call(str(i))) for i in range(MAX_TURNS)])
    with pytest.raises(RuntimeError, match="上限"):
        s01.agent_loop(ChatCompletions(repeating, "test"), [UserMessage("重读")], tools)
    assert len(repeating.history) == MAX_TURNS


def test_s02_error_feedback(tmp_path: Path) -> None:
    """在临时目录中验证同一批次中的错误与成功均有序回传。"""
    create = _call("3", "write", '{"path":"a.md","content":"ok"}')
    client = _client(
        _reply(_call("1", "missing"), _call("2", args="{}"), create), _reply(text="好")
    )
    provider = ChatCompletions(client, "test")
    assert s02.agent_loop(provider, [UserMessage("写入")], build_tools(tmp_path)) == "好"
    results = client.history[1][2:]
    assert [result["tool_call_id"] for result in results] == ["1", "2", "3"]
    assert all(result["content"].startswith("错误") for result in results[:2])
    assert (tmp_path / "a.md").read_bytes() == b"ok"


@pytest.mark.parametrize("failure", ["length", "duplicate", "empty", "no_answer", "bad_json"])
def test_bad_reply_has_no_effect(tmp_path: Path, failure: str) -> None:
    """不同的 failure 都应在写入临时文件前被拒绝。"""
    create = _call("1", "write", '{"path":"a.md","content":"no"}')
    response = _reply(create)
    if failure == "length":
        response.choices[0].finish_reason = "length"
    elif failure == "duplicate":
        response = _reply(create, _call("1"))
    elif failure == "empty":
        response.choices.clear()
    elif failure == "bad_json":
        response = _reply(create, _call("2", args="{"))
    else:
        response = _reply()
    with pytest.raises(RuntimeError):
        provider = ChatCompletions(_client(response), "test")
        s02.agent_loop(provider, [UserMessage("写入")], build_tools(tmp_path))
    assert not list(tmp_path.iterdir())


def test_s03_codec() -> None:
    """文本与多个调用能共存，JSON 参数往返后保持含义和调用 ID。"""
    response = _reply(_call("a"), _call("b", "bash", '{"command":"ls"}'), text="检查")
    message = decode(response)
    assert message.content == (
        Text("检查"),
        ToolCall("a", "read", {"path": "shipping.py"}),
        ToolCall("b", "bash", {"command": "ls"}),
    )
    encoded = encode(message)
    assert encoded["content"] == "检查"
    assert json.loads(encoded["tool_calls"][1]["function"]["arguments"]) == {"command": "ls"}
    assert encode(UserMessage("问题")) == {"role": "user", "content": "问题"}
    assert encode(ToolResult("a", "失败", True))["content"] == "错误：失败"
    with pytest.raises(RuntimeError):
        decode(_reply(_call("x", args="[]")))
    with pytest.raises(RuntimeError):
        decode(_reply(_call("x", args="{")))
    with pytest.raises(RuntimeError):
        checked_reply(_reply(_call("")))


def test_s03_real_adapter_offline(tmp_path: Path) -> None:
    """用 SDK 响应对象离线驱动 DeepSeek 适配器，核对发往模型的工具结果。"""
    client = _client(_reply(_call("r")), _reply(text="请检查文件名"))
    provider = ChatCompletions(client, "offline")
    s03.trace_loop(provider, [UserMessage("查看")], build_tools(tmp_path))
    _, assistant, result = client.history[1]
    assert result["tool_call_id"] == assistant["tool_calls"][0]["id"] == "r"
    assert "文件不存在" in result["content"]


def test_s03_switch_provider(tmp_path: Path) -> None:
    """用纯 Python 提供方替换 DeepSeek，循环仍能处理工具调用和结果。"""
    target = tmp_path / "shipping.py"
    tools = build_tools(tmp_path)
    provider = Mock(wraps=Replay("shipping.py", "subtotal > 100"))
    target.write_bytes(b"subtotal > 100")
    assert s03.trace_loop(provider, [UserMessage("查看")], tools).endswith("True")
    assert provider.complete.call_count == 2
    specs = provider.complete.call_args.args[1]
    assert all(not hasattr(spec, "execute") for spec in specs)
    target.write_bytes(b"subtotal >= 100")
    assert s03.trace_loop(provider, [UserMessage("查看")], tools).endswith("False")


def test_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 monkeypatch 移除环境变量，确认没有密钥时在本地失败。"""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(ValueError, match="DEEPSEEK_API_KEY"):
        settings("deepseek", protocol="chat")
