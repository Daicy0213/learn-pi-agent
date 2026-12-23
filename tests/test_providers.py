"""用两种协议的响应样本检查模型边界、工具配对、配置选择和厂商参数隔离。"""

from unittest.mock import Mock

import pytest
from anthropic.types import Message as Response

from mini_pi.ai import AssistantMessage, Text, ToolCall, ToolResult, ToolSpec, UserMessage
from mini_pi.ai.providers.anthropic import Messages, decode, encode
from mini_pi.ai.providers.openai_compatible import ChatCompletions
from mini_pi.ai.registry import open_provider
from mini_pi.config import settings


def _response(reason="tool_use"):
    return Response(
        id="mock",
        model="offline",
        role="assistant",
        type="message",
        stop_reason=reason,
        usage={"input_tokens": 1, "output_tokens": 2},
        content=[
            {"type": "text", "text": "读取"},
            {"type": "tool_use", "id": "a", "name": "read", "input": {"path": "a.txt"}},
            {"type": "tool_use", "id": "b", "name": "read", "input": {"path": "b.txt"}},
        ],
    )


def test_messages_batch() -> None:
    """Messages 保留原始块顺序，将两个工具结果合并，下一次追问仍为独立消息。"""
    reply = decode(_response())
    assert reply.content == (
        Text("读取"),
        ToolCall("a", "read", {"path": "a.txt"}),
        ToolCall("b", "read", {"path": "b.txt"}),
    )
    history = [
        UserMessage("读两个文件"),
        reply,
        ToolResult("a", "one"),
        ToolResult("b", "missing", True),
        AssistantMessage((Text("缺少第二个文件"),)),
        UserMessage("继续"),
    ]
    encoded = encode(history)
    assert len(encoded) == 5
    assert encoded[1]["content"][1]["input"] == {"path": "a.txt"}
    assert encoded[2]["role"] == "user"
    assert [block["tool_use_id"] for block in encoded[2]["content"]] == ["a", "b"]
    assert encoded[2]["content"][1]["is_error"]
    assert encoded[-1] == {"role": "user", "content": "继续"}


def test_messages_invalid() -> None:
    """截断和重复调用 ID 都不能产生可执行消息。"""
    with pytest.raises(RuntimeError):
        decode(_response("max_tokens"))
    duplicate = _response()
    duplicate.content[-1].id = "a"
    with pytest.raises(RuntimeError):
        decode(duplicate)


@pytest.mark.parametrize(
    ("name", "protocol", "adapter"),
    [
        ("openai", "chat", ChatCompletions),
        ("compatible", "chat", ChatCompletions),
        ("anthropic", "messages", Messages),
        ("deepseek", "chat", ChatCompletions),
        ("deepseek", "messages", Messages),
    ],
)
def test_select(monkeypatch: pytest.MonkeyPatch, name, protocol, adapter) -> None:
    """在隔离配置下验证 name、protocol 选定的 adapter，不发送网络请求。"""
    prefix = name.upper()
    monkeypatch.setenv(f"{prefix}_API_KEY", "offline-key")
    monkeypatch.setenv(f"{prefix}_BASE_URL", "https://example.invalid")
    monkeypatch.delenv("DEEPSEEK_MESSAGES_BASE_URL", raising=False)
    config = settings(name, "test", protocol)
    assert "offline-key" not in repr(config)
    with open_provider(config) as provider:
        assert isinstance(provider, adapter)
        assert provider.disable_thinking == (name == "deepseek")
        url = str(provider.client.base_url).rstrip("/")
        suffix = "/anthropic" if name == "deepseek" and protocol == "messages" else ""
        assert url == "https://example.invalid" + suffix


def test_anthropic_options() -> None:
    """原生 Messages 请求使用 input_schema，不发送 DeepSeek 专有选项。"""
    client = Mock()
    client.messages.create.return_value = _response()
    adapter = Messages(client, "test")
    adapter.complete([UserMessage("读取")], [ToolSpec("read", "读", {"type": "object"})])
    request = client.messages.create.call_args.kwargs
    assert request["extra_body"] is None
    assert request["tools"][0]["input_schema"] == {"type": "object"}


def test_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    """覆盖默认、旧变量、通用变量和显式参数的优先级，并防止跨服务复用密钥。"""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline")
    monkeypatch.setenv("DEEPSEEK_MODEL", "old")
    for key in ("LLM_PROVIDER", "LLM_MODEL", "LLM_PROTOCOL", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    assert settings().model == "old"
    monkeypatch.setenv("LLM_MODEL", "generic")
    assert settings().model == "generic"
    assert settings(model="explicit").model == "explicit"
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        settings("openai")
    with pytest.raises(ValueError, match="不支持"):
        settings("anthropic", protocol="chat")
