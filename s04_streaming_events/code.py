"""S04 · 在一个循环中接收流式回复，发布事件，顺序执行 S02 的工具。"""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from functools import partial
from threading import Event as StopEvent

from mini_pi.ai import (
    AssistantMessage,
    Message,
    Text,
    ToolCall,
    ToolResult,
    ToolSpec,
    UserMessage,
)
from mini_pi.ai.types import checked_message
from mini_pi.config import MAX_TURNS
from mini_pi.core.console import run_chapter
from mini_pi.tools import Tool, dispatch
from s04_streaming_events.events import Emit, Event, ignore
from s04_streaming_events.replay import Scripted
from s04_streaming_events.streaming import (
    OutputStream,
    ResponseTooLong,
    StreamProvider,
    ToolDelta,
)
from s04_streaming_events.view import Console

type Commit = Callable[[ToolResult], Awaitable[None]]

PROMPT = "先用 read 阅读 shipping.py，然后分三点说明函数行为、边界条件与修正建议。"


async def stream_reply(
    provider: StreamProvider,
    messages: list[Message],
    specs: list[ToolSpec],
    turn: int,
    emit: Emit,
) -> AssistantMessage:
    """把 provider 的文本增量转成 turn 事件。只返回完整消息，流异常或格式错误抛出异常。"""
    draft = ""
    await emit(Event("message_start", turn, message=AssistantMessage(())))
    final = None
    async with aclosing(provider.stream(list(messages), specs)) as stream:
        async for item in stream:
            if final is not None:
                raise RuntimeError("完整消息后仍出现分片。")
            if isinstance(item, str):
                draft += item
                snapshot = AssistantMessage((Text(draft),))
                await emit(Event("message_update", turn, message=snapshot, delta=item))
            elif isinstance(item, ToolDelta):
                await emit(Event("message_update", turn, tool_delta=item))
            elif isinstance(item, AssistantMessage):
                final = checked_message(list(item.content), item.usage)
            else:
                raise RuntimeError("响应流包含未知类型。")
    if final is None:
        raise RuntimeError("流中断，未收到完整消息。")
    return final


async def run_sync(call: ToolCall, tools: dict[str, Tool], on_cancel: Commit) -> ToolResult:
    """在线程执行一次同步调用。取消时请求停止并交付实际结果，再传播取消。"""
    stop = StopEvent()

    def invoke() -> ToolResult:
        try:
            text = dispatch(tools, call.name, call.arguments, cancelled=stop.is_set)
            return ToolResult(call.id, text)
        except ValueError as exc:
            return ToolResult(call.id, str(exc), True)
        except Exception as exc:
            return ToolResult(call.id, f"工具异常：{type(exc).__name__}", True)

    job = asyncio.create_task(asyncio.to_thread(invoke))
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        # 线程可能已经改动文件。收到取消后等实际结果，避免下次重复执行。
        stop.set()
        await on_cancel(await job)
        raise


async def serial(
    calls: list[ToolCall], tools: dict[str, Tool], turn: int, emit: Emit, commit: Commit
) -> bool:
    """顺序执行本轮调用，逐个报告事件并提交回执。返回是否需要模型处理结果。"""

    async def finish(result: ToolResult, call: ToolCall) -> None:
        try:
            await emit(
                Event(
                    "tool_execution_end", turn, message=result, call=call, status="sequential"
                )
            )
            await commit(result)
        except asyncio.CancelledError:
            await commit(result)
            raise

    for call in calls:
        await emit(Event("tool_execution_start", turn, call=call, status="sequential"))
        await asyncio.sleep(0)
        result = await run_sync(call, tools, partial(finish, call=call))
        await finish(result, call)
    return bool(calls)


async def fail_truncated(calls: list[ToolCall], turn: int, emit: Emit, commit: Commit) -> None:
    """按顺序为截断批次生成失败回执，不访问注册表。事件或提交异常向上传递。"""
    for call in calls:
        await emit(Event("tool_execution_start", turn, call=call, status="truncated"))
        error = ToolResult(call.id, "输出达到上限，未执行。请用完整参数重新调用。", True)
        await emit(
            Event("tool_execution_end", turn, message=error, call=call, status="truncated")
        )
        await commit(error)


async def run_turn(
    provider: StreamProvider,
    messages: list[Message],
    tools: dict[str, Tool],
    turn: int,
    inputs: list[tuple[UserMessage, str]],
    emit: Emit,
    execute=serial,
) -> tuple[AssistantMessage, bool]:
    """处理一轮新输入与工具调用。返回回复和是否需要继续，异常时补齐回执并向上传递。"""
    results: list[ToolResult] = []
    calls: list[ToolCall] = []

    async def commit(result: ToolResult) -> None:
        # 取消可能落在 message_end 监听器中。清理阶段重新交付同一回执时避免重复。
        if results and results[-1].call_id == result.call_id:
            return
        await emit(Event("message_start", turn, message=result))
        messages.append(result)
        results.append(result)
        await emit(Event("message_end", turn, message=result))

    try:
        await emit(Event("turn_start", turn))
        for user, kind in inputs:
            await emit(Event("message_start", turn, message=user, status=kind))
            await emit(Event("message_end", turn, message=user, status=kind))
        specs = [ToolSpec(k, t.description, t.parameters()) for k, t in tools.items()]
        truncated = False
        try:
            reply = await stream_reply(provider, messages, specs, turn, emit)
        except ResponseTooLong as exc:
            if not exc.partial or not exc.partial.tool_calls:
                raise
            reply = exc.partial
            truncated = True
        await asyncio.sleep(0)
        messages.append(reply)
        calls = reply.tool_calls
        await emit(Event("message_end", turn, message=reply))
        more = False
        if truncated:
            await fail_truncated(calls, turn, emit, commit)
            more = True
        elif calls:
            more = await execute(calls, tools, turn, emit, commit)
    except (asyncio.CancelledError, Exception) as exc:
        # 已提交的助手调用必须一一配对。未知结果不能推断为没有副作用。
        for call in calls[len(results) :]:
            missing = ToolResult(call.id, "执行中断，结果未知。请核对工作区。", True)
            messages.append(missing)
            results.append(missing)
        status = "aborted" if isinstance(exc, asyncio.CancelledError) else "error"
        await emit(Event("turn_end", turn, status=status, tool_results=tuple(results)))
        raise
    await emit(Event("turn_end", turn, message=reply, status="ok", tool_results=tuple(results)))
    return reply, more


async def run_loop(
    provider: StreamProvider,
    messages: list[Message],
    tools: dict[str, Tool],
    emit: Emit = ignore,
    *,
    resume: bool = False,
    max_turns: int = MAX_TURNS,
) -> str:
    """在 messages 上运行，向 emit 报告进度并返回最终文本。无输入、超限或断流时报错。

    首次进入时最后一条用户消息是新输入。恢复已有历史时不重复发送输入事件。
    """
    if not messages or not isinstance(messages[-1], (UserMessage, ToolResult)):
        raise ValueError("请先提供用户消息或完整工具结果。")
    last = messages[-1]
    inputs = [(last, "prompt")] if isinstance(last, UserMessage) and not resume else []
    start = len(messages) - len(inputs)
    turn = 0
    status = "error"
    try:
        await emit(Event("agent_start"))
        while turn < max_turns:
            turn += 1
            reply, more = await run_turn(provider, messages, tools, turn, inputs, emit)
            inputs = []
            await asyncio.sleep(0)
            if not more:
                status = "ok"
                return reply.text
        raise RuntimeError("达到轮数上限。")
    except asyncio.CancelledError:
        status = "aborted"
        raise
    finally:
        await emit(Event("agent_end", turn, status=status, messages=tuple(messages[start:])))


async def demo(tools: dict[str, Tool], console: Console) -> None:
    """用实验 tools 和 console 对比断流与正常提交。意外错误向上传递。"""

    class Interrupted:
        """模拟在发出一个文本片段后断开的连接。"""

        async def stream(self, messages, tools) -> OutputStream:
            """忽略输入，只交付临时文本，故意不提供完整消息。"""
            yield "这段文字尚未完成……"
            yield ToolDelta(0, '{"path":"ship')

    history = [UserMessage("检查条件")]
    try:
        await run_loop(Interrupted(), history, tools, console)
    except RuntimeError as exc:
        print(f"{exc} 此时历史只有 {len(history)} 条消息。")

    provider = Scripted(
        [Text("先读文件。"), ToolCall("r1", "read", {"path": "shipping.py"})],
        [Text("读取完成。"), Text("请核对上方的工具结果。")],
    )
    await run_loop(provider, history, tools, console)
    print(f"最终历史 {len(history)} 条。")


def main() -> None:
    """启动当前单循环的交互、单次或离线模式。命令行错误以非零状态退出。"""
    run_chapter(PROMPT, demo, stateful=False, loop=run_loop)


if __name__ == "__main__":
    main()
