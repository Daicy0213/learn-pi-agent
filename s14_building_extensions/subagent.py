"""S14 · 一个工具连接多种调度方式，每个任务在单独的 Python 进程中运行。"""

import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator
from uuid import uuid4

from mini_pi.extensions import Extensions
from mini_pi.tools import Tool
from s14_building_extensions.worker import ROLES

MAX_TASKS = 4
CONCURRENCY = 2


def unpack(arguments: object) -> tuple[str, list[dict]]:
    """检查单项、并行和链式调用的互斥关系及每个任务，错误时不启动子进程。"""
    if not isinstance(arguments, dict):
        raise ValueError("参数必须是对象。")
    if arguments.keys() == {"agent", "task"}:
        mode, jobs = "single", [arguments]
    elif arguments.keys() in ({"tasks"}, {"chain"}):
        mode, jobs = next(iter(arguments.items()))
    else:
        raise ValueError("只选一种模式：agent 和 task、tasks 或 chain。")
    if not isinstance(jobs, list) or not 1 <= len(jobs) <= MAX_TASKS:
        raise ValueError(f"一次需要 1 至 {MAX_TASKS} 个任务。")
    for job in jobs:
        if not isinstance(job, dict) or job.keys() != {"agent", "task"}:
            raise ValueError("任务只接受 agent 和 task。")
        if not isinstance(job["agent"], str) or job["agent"] not in ROLES:
            raise ValueError("未知角色。")
        task = job["task"]
        if not isinstance(task, str) or not task.strip() or len(task) > 4000:
            raise ValueError("任务需要 1 至 4000 个字符。")
    return mode, jobs


class SubagentTool(Tool):
    """替换 S02 的平面字段描述和校验，让宿主能在任何进程启动前检查整组嵌套输入。"""

    def parameters(self) -> dict:
        """返回支持单项、并行数组与串行数组的 JSON Schema。"""
        fields = {
            "agent": {"type": "string", "enum": list(ROLES)},
            "task": {"type": "string", "minLength": 1, "maxLength": 4000},
        }
        job = {
            "type": "object",
            "properties": fields,
            "required": list(fields),
            "additionalProperties": False,
        }
        many = {"type": "array", "items": job, "minItems": 1, "maxItems": MAX_TASKS}
        return {
            "type": "object",
            "properties": {**fields, "tasks": many, "chain": many},
            "additionalProperties": False,
        }

    def validate(self, name: str, arguments: object) -> None:
        """在宿主端验证 name 的嵌套参数。模式冲突和无效任务会抛出 ValueError。"""
        unpack(arguments)


async def read_events(pi: Extensions, agent: str, stream: asyncio.StreamReader) -> str:
    """按行消费子角色 agent 的事件，报告进度并返回有序摘要。缺失终态或协议损坏时拒绝。"""
    job = uuid4().hex[:8]
    tools = []
    turns = tokens = 0
    answer = None
    while line := await stream.readline():
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError) as exc:
            raise ValueError("子进程返回了无效 JSONL。") from exc
        if not isinstance(event, dict) or answer is not None:
            raise ValueError("子任务事件顺序错误。")
        if event.get("type") == "result":
            answer = event.get("answer")
            if not isinstance(answer, str) or not answer.strip() or len(answer) > 4000:
                raise ValueError("子任务结论为空或超过 4000 个字符。")
            continue
        if event.get("type") == "error":
            raise ValueError(f"子任务 {agent} 执行失败。")
        if event.get("type") != "message_end":
            continue
        message = event.get("message")
        if not isinstance(message, dict) or message.get("role") not in (
            "assistant",
            "toolResult",
        ):
            raise ValueError("无效的子任务消息。")
        if message["role"] == "assistant":
            names, usage = message.get("tools"), message.get("usage")
            count = usage.get("totalTokens") if isinstance(usage, dict) else None
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise ValueError("子任务的工具记录无效。")
            if type(count) is not int or count < 0:
                raise ValueError("子任务的用量记录无效。")
            turns += 1
            tools.extend(names)
            tokens += count
        pi.events.emit(
            "subagent:progress",
            {
                "job": job,
                "agent": agent,
                "role": message["role"],
                "turns": turns,
                "tokens": tokens,
            },
        )
    if answer is None or not turns:
        raise ValueError("子任务未产生完整的回答。")
    return f"{agent} · {turns} 轮 · 工具 {tools} · {tokens} Token\n{answer}"


async def child(pi: Extensions, agent: str, task: str) -> str:
    """向独立进程传递 agent、task 和模型配置，返回摘要。取消或超时时终止并回收进程。"""
    if len(task) > 12000:
        raise ValueError("展开前一步结果后的任务过长。")
    config = pi.app.config
    request = {
        "cwd": str(pi.app.agent.manager.cwd),
        "agent": agent,
        "task": task,
        "offline": pi.app.args.demo,
    }
    env = {
        k: os.environ[k]
        for k in (
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "HOME",
            "USERPROFILE",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "HTTPS_PROXY",
            "NO_PROXY",
        )
        if k in os.environ
    }
    if config:
        request["model"] = {
            "provider": config.provider,
            "model": config.model,
            "protocol": config.protocol,
            "base_url": config.base_url,
        }
        env["MINI_PI_WORKER_KEY"] = config.api_key
    elif not request["offline"]:
        raise ValueError("子任务需要模型配置。")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-m",
        "s14_building_extensions.worker",
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(90):
            process.stdin.write(json.dumps(request).encode())
            await process.stdin.drain()
            process.stdin.close()
            # 先排空 stdout 再等待退出，避免子进程被填满的管道阻塞。
            result = await read_events(pi, agent, process.stdout)
            await process.wait()
    except TimeoutError:
        raise ValueError("子任务超过 90 秒。") from None
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
    if process.returncode:
        raise ValueError(f"子任务 {agent} 失败，退出码 {process.returncode}。")
    return result


async def schedule(pi: Extensions, arguments: dict) -> list[str]:
    """按模式调度 arguments。并行保留输入顺序，串行替换占位符，失败回收同组进程。"""
    mode, jobs = unpack(arguments)
    if mode == "tasks":
        limit = asyncio.Semaphore(CONCURRENCY)

        async def one(job):
            async with limit:
                return await child(pi, **job)

        try:
            async with asyncio.TaskGroup() as group:
                pending = [group.create_task(one(job)) for job in jobs]
        except ExceptionGroup as exc:
            raise ValueError("并行子任务失败，已停止同组其他任务。") from exc
        return [item.result() for item in pending]
    results = []
    for job in jobs:
        task = job["task"]
        if mode == "chain":
            task = task.replace("{previous}", results[-1] if results else "")
        results.append(await child(pi, job["agent"], task))
    return results


def register(pi: Extensions) -> None:
    """给 pi 注册异步子任务工具。仅在 S07 执行器内使用，不能被同步分发器直接调用。"""

    if pi.app.args.events:
        pi.events.on("subagent:progress", lambda row: print("子任务进度", row, flush=True))

    async def run(**arguments) -> AsyncIterator[str]:
        results = await schedule(pi, arguments)
        for index, text in enumerate(results, 1):
            yield f"[{index}] {text}\n"

    def sync(**arguments):
        raise ValueError("子任务需要异步执行器。")

    pi.register_tool(
        "subagent",
        SubagentTool(
            "委派只读子任务。单个用 agent 和 task，并行用 tasks，串行用 chain，"
            "可引用 {previous}。"
            "scout 定位代码，reviewer 复核结论。只返回摘要。",
            {},
            sync,
            stream=run,
        ),
        read_only=True,
    )
