"""S01、S02 的离线实验。只替换 SDK 的响应，真实执行工具并检查每次回填。"""

import json
from collections.abc import Callable
from unittest.mock import Mock

from openai.types.chat import ChatCompletion

from mini_pi.config import Settings
from s01_agent_loop.code import chat_loop


def _response(index: int, name: str | None = None, args: dict | None = None) -> ChatCompletion:
    message = {"role": "assistant", "content": "回放结束，请核对工具回执。"}
    if name:
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": f"call_{index}",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(args, ensure_ascii=False),
                    },
                }
            ],
        }
    return ChatCompletion(
        id="offline",
        model="demo",
        object="chat.completion",
        created=0,
        choices=[
            {"index": 0, "finish_reason": "tool_calls" if name else "stop", "message": message}
        ],
    )


def replay(
    prompt: str,
    declarations: list[dict],
    execute: Callable[[str, dict], str],
    calls: list[tuple[str, dict]],
) -> None:
    """以 calls 驱动 prompt 和本地工具，打印请求及回执。调用 ID 不匹配时抛出异常。"""
    history = [{"role": "user", "content": prompt}]
    client = Mock()
    client.chat.completions.create.side_effect = [
        *(_response(i, name, args) for i, (name, args) in enumerate(calls, 1)),
        _response(len(calls) + 1),
    ]
    config = Settings("offline", "chat", "demo", "", "")
    print(chat_loop(client, config, history, declarations, execute))
    for index in range(1, len(history) - 1, 2):
        call = history[index]["tool_calls"][0]
        result = history[index + 1]
        if call["id"] != result["tool_call_id"]:
            raise RuntimeError("调用与工具结果没有配对。")
        print(call["id"], call["function"]["name"], call["function"]["arguments"])
        print(result["content"])
