"""流式协议的离线测试。分开验证厂商片段、完整响应和一次运行的提交边界。"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as Obj

import pytest

from mini_pi.ai import AssistantMessage, Text, ToolCall, ToolResult, UserMessage
from mini_pi.ai.streaming import MessagesStream, chat_chunks
from mini_pi.core.loop import run_loop
from mini_pi.core.replay import Scripted
from mini_pi.tools import Tool


async def _items(*items):
    for item in items:
        yield item


def _chunk(*parts, text=None, finish=None):
    delta = Obj(content=text, tool_calls=parts)
    return Obj(choices=[Obj(delta=delta, finish_reason=finish)])


def _part(index, arguments, name=None, identity=None):
    function = Obj(name=name, arguments=arguments)
    return Obj(index=index, id=identity, type="function", function=function)


async def _collect(stream):
    return [item async for item in stream]


def test_chat_interleaved_calls() -> None:
    """按 index 拼回交错的调用，保留分片文本并忽略末尾的用量统计。"""
    chunks = _items(
        _chunk(text="先"),
        _chunk(_part(1, '{"p', "read", "b"), _part(0, '{"', "re", "a"), text="看"),
        _chunk(_part(0, 'path":"a"}', "ad"), _part(1, 'ath":"b"}'), finish="tool_calls"),
        Obj(choices=[]),
    )
    assert asyncio.run(_collect(chat_chunks(chunks))) == [
        "先",
        "看",
        AssistantMessage(
            (
                Text("先看"),
                ToolCall("a", "read", {"path": "a"}),
                ToolCall("b", "read", {"path": "b"}),
            )
        ),
    ]


@pytest.mark.parametrize(
    "chunks",
    [
        [_chunk(text="一半")],
        [_chunk(_part(0, "{}", "x", "a"), finish="length")],
        [_chunk(_part(0, "{", "x", "a"), finish="tool_calls")],
        [_chunk(_part(1, "{}", "x", "a"), finish="tool_calls")],
        [_chunk(_part(0, "{}", "x", "a"), _part(1, "{}", "x", "a"), finish="tool_calls")],
        [_chunk(_part(0, "{", "x", "a")), _chunk(_part(0, "}", identity="b"), finish="stop")],
        [_chunk(finish="tool_calls")],
        [_chunk(text="a", finish="stop"), _chunk(text="b")],
    ],
)
def test_reject_incomplete_chat(chunks) -> None:
    """畸形 chunks 不得形成可执行的消息。"""
    with pytest.raises(RuntimeError):
        asyncio.run(_collect(chat_chunks(_items(*chunks))))


def _messages(*events):
    @asynccontextmanager
    async def stream(**kwargs):
        yield _items(*events)

    return MessagesStream(Obj(messages=Obj(stream=stream)), "test").stream([], [])


def _argument(raw):
    return Obj(
        type="content_block_delta",
        index=1,
        delta=Obj(type="input_json_delta", partial_json=raw),
    )


def test_messages_requires_stop_and_consistent_input() -> None:
    """验证 SDK 最终快照不能替代消息结束与 JSON 完整性检查。"""
    text = Obj(type="content_block_delta", index=0, delta=Obj(type="text_delta", text="查"))
    blocks = [
        Obj(type="text", text="查"),
        Obj(type="tool_use", id="x", name="read", input={"a": 1}),
    ]
    stop = Obj(type="message_stop", message=Obj(content=blocks, stop_reason="tool_use"))
    stream = _messages(text, _argument('{"a":'), _argument("1}"), stop)
    assert asyncio.run(_collect(stream)) == [
        "查",
        AssistantMessage((Text("查"), ToolCall("x", "read", {"a": 1}))),
    ]
    for stream in (
        _messages(text),
        _messages(_argument("{"), stop),
        _messages(_argument("{}"), stop),
    ):
        with pytest.raises(RuntimeError):
            asyncio.run(_collect(stream))


def test_events_and_history() -> None:
    """同轮的工具和回复一起完成。界面片段不出现在下一轮历史里。"""
    events = []
    history = [UserMessage("试试")]
    call = ToolCall("1", "read", {})
    provider = Scripted([Text("先"), Text("读"), call], [Text("完成")])

    async def emit(event):
        events.append(event)

    result = asyncio.run(
        run_loop(provider, history, {"read": Tool("", {}, lambda: "abc")}, emit)
    )
    assert result == "完成"
    assert [e.type for e in events] == [
        "agent_start",
        "turn_start",
        "message_start",
        "message_end",
        "message_start",
        "message_update",
        "message_update",
        "message_end",
        "tool_execution_start",
        "tool_execution_end",
        "message_start",
        "message_end",
        "turn_end",
        "turn_start",
        "message_start",
        "message_update",
        "message_end",
        "turn_end",
        "agent_end",
    ]
    assert provider.requests[1] == history[:3]
    assert history[2] == ToolResult("1", "abc")
    assert events[-1].turn == 2 and events[-1].status == "ok"


@pytest.mark.parametrize("extra", [False, True])
def test_interruption_never_dispatches(extra: bool) -> None:
    """模拟断流和完整消息之后的额外片段，两种情况都不提交或执行。"""

    class Broken:
        async def stream(self, messages, tools):
            yield "草稿"
            if extra:
                yield AssistantMessage((ToolCall("x", "write", {}),))
                yield "多余"

    history = [UserMessage("写入")]
    writes, events = [], []

    async def emit(event):
        events.append(event)

    with pytest.raises(RuntimeError):
        asyncio.run(
            run_loop(Broken(), history, {"write": Tool("", {}, lambda: writes.append(1))}, emit)
        )
    assert history == [UserMessage("写入")] and not writes
    assert [(e.type, e.status) for e in events[-2:]] == [
        ("turn_end", "error"),
        ("agent_end", "error"),
    ]


def test_transport_error_keeps_draft_out_of_history() -> None:
    """流中途抛出的连接异常应隐藏原始细节，关闭连接并保留可继续的输入。"""
    closed = []

    async def broken():
        yield Obj(
            type="content_block_delta", index=0, delta=Obj(type="text_delta", text="草稿")
        )
        raise ConnectionResetError("敏感的连接信息")

    @asynccontextmanager
    async def stream(**kwargs):
        try:
            yield broken()
        finally:
            closed.append(True)

    provider = MessagesStream(Obj(messages=Obj(stream=stream)), "test")
    history = [UserMessage("问题")]
    with pytest.raises(RuntimeError, match="读取响应流失败") as exc:
        asyncio.run(run_loop(provider, history, {}))
    assert "敏感" not in str(exc.value)
    assert closed == [True] and history == [UserMessage("问题")]
