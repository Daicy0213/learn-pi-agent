"""S16 · 在模型接口和事件接口分别观测同一轮请求，核对执行结果与提交顺序。"""

import argparse
import asyncio
import sys
import time
from collections import Counter
from contextlib import aclosing, nullcontext, redirect_stdout
from dataclasses import dataclass, field
from typing import BinaryIO

from mini_pi.ai import AssistantMessage, Message, Text, ToolCall, ToolResult, ToolSpec, Usage
from mini_pi.ai.streaming import OutputStream, StreamProvider
from mini_pi.application import cli_options, create_mini_pi, output_stream, serve
from mini_pi.core.events import Event
from mini_pi.core.replay import Scripted
from mini_pi.extensions import Extensions
from mini_pi.skills import App, options, run

PROMPT = (
    "请分别调用 outline 和 read，检查 shipping.py 的函数名和临界值。"
    "尽量在同一轮提交两个调用。不得修改文件，只回答函数名、比较条件和 100 元的实际运费。"
)


@dataclass
class Trace:
    """本进程的一组结构化观测记录。只保留角色、数量、调用 ID、耗时和状态。"""

    rows: list[dict] = field(default_factory=list)
    requests: int = 0
    runs: int = 0
    turn: int = 0
    children: dict[str, int] = field(default_factory=dict)

    def bind(self, pi: Extensions) -> None:
        """订阅 pi 的子任务频道。应用关闭时由 S13 释放此订阅。"""
        pi.events.on("subagent:progress", self.progress)

    def progress(self, row: dict) -> None:
        """保留每个 job 最近上报的累计 Token，工具回执重复携带的值无需再次相加。"""
        if row["role"] == "assistant":
            self.children[row["job"]] = row["tokens"]

    def usage(self) -> dict:
        """返回本次进程的已知用量和缺失次数。总数使用服务给出的值，子任务另外列出。"""
        responses = [row for row in self.rows if row["kind"] == "response"]
        known = [row for row in responses if row["tokens"] is not None]
        return {
            **{
                key: sum(row[key] for row in known)
                for key in ("input", "output", "cacheRead", "cacheWrite")
            },
            "total": sum(row["tokens"] for row in known) if known else None,
            "missing": len(responses) - len(known),
            "childJobs": len(self.children),
            "childTokens": sum(self.children.values()),
        }

    def record(self, kind: str, **fields) -> None:
        """记录 kind 及白名单字段 fields，不保留消息正文或模型配置。"""
        self.rows.append({"run": self.runs, "turn": self.turn, "kind": kind, **fields})

    def observe(self, event: Event) -> None:
        """接收 Agent 事件，分开记录回执完成与消息提交。增量文本不进入观测日志。"""
        if event.type == "agent_start":
            self.runs += 1
        self.turn = event.turn
        if event.type in {"message_update", "tool_execution_update", "message_start"}:
            return
        if event.type == "message_end" and isinstance(event.message, ToolResult):
            self.record("commit", id=event.message.call_id, failed=event.message.is_error)
        elif event.call:
            self.record(event.type, id=event.call.id, name=event.call.name, status=event.status)
        else:
            self.record(event.type, status=event.status, role=type(event.message).__name__)

    def wrap(self, backend: StreamProvider) -> "Observed":
        """返回透明的模型包装，保留原始 backend 的增量和异常。"""
        return Observed(backend, self)

    def report(self) -> str:
        """汇总实际调用与提交顺序。取消时可能只存在补齐的失败回执，不假定二者必然相等。"""
        counts = Counter(row["kind"] for row in self.rows)
        finished = [r["id"] for r in self.rows if r["kind"] == "tool_execution_end"]
        committed = [r["id"] for r in self.rows if r["kind"] == "commit"]
        lines = [
            f"运行 {self.runs} · 轮次 {counts['turn_start']} · 模型请求 {self.requests}",
            f"本进程用量与子任务上报值 {self.usage()}",
            f"工具完成顺序 {finished} · 回执提交顺序 {committed}",
        ]
        for row in self.rows:
            if row["kind"] in {"request", "response", "failed", "aborted", "closed"}:
                lines.append(str(row))
        return "\n".join(lines)


@dataclass
class Observed:
    """在 StreamProvider 层统计请求。inner 负责实际模型调用，trace 只持有摘要信息。"""

    inner: StreamProvider
    trace: Trace

    async def stream(self, messages: list[Message], tools: list[ToolSpec]) -> OutputStream:
        """记录每次请求的角色、回执引用和响应元数据，透传流并在中断时关闭上游。"""
        self.trace.requests += 1
        number = self.trace.requests
        self.trace.record(
            "request",
            request=number,
            roles=[type(m).__name__ for m in messages],
            results=[m.call_id for m in messages if isinstance(m, ToolResult)],
            tools=[tool.name for tool in tools],
        )
        start = time.perf_counter()
        status, ids = "closed", []
        usage: Usage | None = None
        try:
            async with aclosing(self.inner.stream(messages, tools)) as stream:
                async for item in stream:
                    if isinstance(item, AssistantMessage):
                        status = "response"
                        ids = [c.id for c in item.tool_calls]
                        usage = item.usage
                    yield item
        except asyncio.CancelledError:
            status = "aborted"
            raise
        except Exception:
            status = "failed"
            raise
        finally:
            self.trace.record(
                status,
                request=number,
                calls=ids,
                tokens=usage.total if usage else None,
                input=usage.input if usage else None,
                output=usage.output if usage else None,
                cacheRead=usage.cacheRead if usage else None,
                cacheWrite=usage.cacheWrite if usage else None,
                ms=round((time.perf_counter() - start) * 1000, 1),
            )


def replay() -> Scripted:
    """让同一轮包含两个读调用，其中一个文件不存在，下一轮基于两份回执作答。"""
    return Scripted(
        [
            ToolCall("a", "read", {"path": "shipping.py", "offset": 6}),
            ToolCall("b", "read", {"path": "missing.py"}),
        ],
        [Text("只核实了第一份源码，第二个文件不存在。")],
    )


async def demo(app: App, trace: Trace) -> None:
    """比较会话日志投影和第二次模型输入，检测回执遗漏或重排，不比较回答措辞。"""
    if "read" not in app.agent.tools:
        raise ValueError("本章回放需要 read，请检查 --tools。")
    await app.agent.prompt("请检查这两个文件。")
    committed = [
        m["toolCallId"] for m in app.agent.manager.messages() if m["role"] == "toolResult"
    ]
    requests = [r for r in trace.rows if r["kind"] == "request"]
    if len(requests) != 2 or requests[-1]["results"] != committed or committed != ["a", "b"]:
        raise RuntimeError("日志和请求中的工具回执不一致。")
    outcomes = [(r["id"], r["failed"]) for r in trace.rows if r["kind"] == "commit"]
    if outcomes != [("a", False), ("b", True)]:
        raise RuntimeError("预期第一项读取成功、第二项读取失败。")
    print("已核对日志与下一轮请求", committed)


async def inspect_run(args: argparse.Namespace, output: BinaryIO | None = None) -> None:
    """挂接请求、事件和子任务观察点，保留前端输出 output。退出时打印统计，异常向上传递。"""
    trace = Trace()
    async with create_mini_pi(
        args, backend=replay() if args.demo else None, wrap=trace.wrap, on_bind=trace.bind
    ) as app:
        remove = app.agent.subscribe(trace.observe)
        try:
            if args.demo and output is None:
                await demo(app, trace)
            else:
                await serve(app, output)
        finally:
            remove()
            print(trace.report())


def main() -> None:
    """运行有观测记录的 Mini Pi，命令行与 S15 相同，失败时非零退出。"""
    args = options(PROMPT, cli_options)
    output = output_stream(args)
    with redirect_stdout(sys.stderr) if output is not None else nullcontext():
        run(lambda: inspect_run(args, output))


if __name__ == "__main__":
    main()
