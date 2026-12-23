"""S07 · 分离按序预检、工具执行、结果处理与历史提交。"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from copy import deepcopy
from dataclasses import dataclass, replace

from mini_pi.ai import ToolCall, ToolResult
from mini_pi.core.events import Emit, Event
from mini_pi.tools import Tool, validate_call
from s04_streaming_events.code import Commit, run_sync


@dataclass(frozen=True)
class Block:
    """预检拒绝的理由及是否请求省略自动回访。默认仍允许模型纠正调用。"""

    reason: str
    terminate: bool = False


@dataclass(frozen=True)
class Outcome:
    """最终回执及仅在本批有效的停止建议。历史只接收 result。"""

    result: ToolResult
    terminate: bool = False


type Refusal = str | Block | None
type Before = Callable[[ToolCall], Refusal | Awaitable[Refusal]]
type After = Callable[
    [ToolCall, ToolResult], ToolResult | Outcome | Awaitable[ToolResult | Outcome]
]


@dataclass
class ToolExecutor:
    """parallel 允许安全批次并发。before 可拒绝调用，after 可修改结果或建议停止。"""

    parallel: bool = False
    before: Before | None = None
    after: After | None = None

    async def execute(
        self, calls: list[ToolCall], tools: dict[str, Tool], turn: int, emit: Emit
    ) -> list[ToolResult]:
        """单独执行一批 calls 并发送进度，按调用顺序返回结果。取消时等待同步工具退出。"""
        outcomes = await self._batch(calls, tools, turn, emit, None)
        return [item.result for item in outcomes]

    async def submit(
        self,
        calls: list[ToolCall],
        tools: dict[str, Tool],
        turn: int,
        emit: Emit,
        commit: Commit,
    ) -> bool:
        """向本轮历史按序提交回执，返回是否需要自动回访模型。取消和提交错误向上传递。"""
        outcomes = await self._batch(calls, tools, turn, emit, commit)
        return any(not item.terminate for item in outcomes)

    async def _prepare(
        self, call: ToolCall, tools: dict[str, Tool]
    ) -> tuple[ToolCall, Tool] | Outcome:
        try:
            prepare = getattr(tools.get(call.name), "prepare_arguments", None)
            if prepare is not None:
                call = replace(call, arguments=prepare(call.arguments))
            tool = validate_call(tools, call.name, call.arguments)
            # 只把副本交给策略，否则已校验的路径可能在执行前被改写。
            reason = self.before(deepcopy(call)) if self.before else None
            if inspect.isawaitable(reason):
                reason = await reason
            if reason:
                block = reason if isinstance(reason, Block) else Block(reason)
                return Outcome(ToolResult(call.id, block.reason, True), block.terminate)
            return call, tool
        except ValueError as exc:
            return Outcome(ToolResult(call.id, str(exc), True))
        except Exception as exc:
            return Outcome(ToolResult(call.id, f"预检失败：{type(exc).__name__}", True))

    async def _finalize(self, call: ToolCall, result: ToolResult) -> Outcome:
        if not self.after:
            return Outcome(result)
        try:
            changed = self.after(deepcopy(call), result)
            if inspect.isawaitable(changed):
                changed = await changed
            outcome = changed if isinstance(changed, Outcome) else Outcome(changed)
            if not isinstance(outcome.result, ToolResult) or outcome.result.call_id != call.id:
                raise ValueError("结果 ID 与调用不匹配。")
            return outcome
        except Exception as exc:
            return Outcome(ToolResult(call.id, f"结果处理失败：{type(exc).__name__}", True))

    async def _batch(
        self,
        calls: list[ToolCall],
        tools: dict[str, Tool],
        turn: int,
        emit: Emit,
        commit: Commit | None,
    ) -> list[Outcome]:
        if len({call.id for call in calls}) != len(calls):
            raise ValueError("同批调用 ID 不能重复。")
        concurrent = self.parallel and all(
            call.name in tools and tools[call.name].parallel_safe for call in calls
        )
        mode = "parallel" if concurrent else "sequential"
        finished: dict[str, Outcome] = {}
        submitted = 0

        async def finish(call: ToolCall, outcome: Outcome) -> None:
            finished[call.id] = outcome
            await emit(
                Event(
                    "tool_execution_end", turn, message=outcome.result, call=call, status=mode
                )
            )

        async def submit_one(call: ToolCall) -> None:
            nonlocal submitted
            if commit is not None:
                await commit(finished[call.id].result)
            submitted += 1

        async def run(call: ToolCall, tool: Tool) -> None:
            async def on_cancel(result: ToolResult) -> None:
                await finish(call, await self._finalize(call, result))

            if tool.stream is None:
                result = await run_sync(call, {call.name: tool}, on_cancel)
            else:
                result = await _stream(call, tool, turn, emit)
            await finish(call, await self._finalize(call, result))

        ready = []
        started = set()
        try:
            for original in calls:
                call = deepcopy(original)
                started.add(call.id)
                await emit(
                    Event("tool_execution_start", turn, call=deepcopy(call), status=mode)
                )
                await asyncio.sleep(0)
                prepared = await self._prepare(call, tools)
                # 允许预检钩子触发的取消在启动文件操作前生效。
                await asyncio.sleep(0)
                if isinstance(prepared, Outcome):
                    await finish(call, prepared)
                elif concurrent:
                    ready.append(prepared)
                else:
                    await run(*prepared)
                if not concurrent:
                    await submit_one(call)

            if concurrent:
                # 预检全部结束后才创建任务。任务完成可以乱序，提交必须有序。
                async with asyncio.TaskGroup() as group:
                    for call, tool in ready:
                        group.create_task(run(call, tool))
                for call in calls:
                    await submit_one(call)
        except asyncio.CancelledError:
            # TaskGroup 已等待工作线程。优先保留确知的结果，不重放未完成的操作。
            for call in calls[submitted:]:
                if call.id not in finished:
                    missing = ToolResult(call.id, "执行中断，结果未知。请核对工作区。", True)
                    if call.id in started:
                        await finish(call, Outcome(missing))
                    else:
                        finished[call.id] = Outcome(missing)
                await submit_one(call)
            raise
        return [finished[call.id] for call in calls]


async def _stream(call: ToolCall, tool: Tool, turn: int, emit: Emit) -> ToolResult:
    try:
        chunks = []
        async with aclosing(tool.stream(**call.arguments)) as stream:
            async for delta in stream:
                chunks.append(delta)
                await emit(Event("tool_execution_update", turn, call=call, delta=delta))
        return ToolResult(call.id, "".join(chunks))
    except ValueError as exc:
        return ToolResult(call.id, str(exc), True)
    except Exception as exc:
        return ToolResult(call.id, f"工具异常：{type(exc).__name__}", True)
