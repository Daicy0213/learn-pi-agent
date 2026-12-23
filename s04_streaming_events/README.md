# S04 · 流式响应与事件

[课程首页](../README.md)　/　[03 模型抽象](../s03_llm_abstraction/README.md)　/　**04 流式响应**　/　[05 有状态 Agent](../s05_stateful_agent/README.md)

**模型还在生成时，哪些信息可以马上显示，哪些信息足以驱动一次真实操作？**

[单轮与循环](code.py) · [流式适配器](streaming.py) · [事件类型](events.py) · [事件显示](view.py) · [测试](../tests/test_streaming.py)

## 1. 当一次请求开始占用时间

S03 的 `complete()` 把一次请求看成一个函数调用。调用前有历史，返回后有助手消息。对于只关心最终回答的程序，这个接口足够清楚。但在交互式 Agent 里，用户还需要知道系统正在等模型、执行工具，还是已经停在某一轮。

直接在模型适配器里打印文本，能让终端更早显示内容，却回答不了「工具是否真的开始了」。反过来，如果把收到的每个片段都当作消息，下一次请求就可能带上一串没有结束的助手回复。

这一章把**观察进度**与**提交消息**分开。前者允许随时更新，后者必须等到程序可以验证整条回复。

先读 [code.py](code.py) 的 `run_loop`。对照 S03，这里仍然只有一个循环，模型提出工具调用时，再带着回执发起请求。`run_turn` 把这一次请求涉及的用户输入、回复和工具结果组织为一轮。

```python
while turn < max_turns:
    turn += 1
    reply, more = await run_turn(provider, messages, tools, turn, inputs, emit)
    inputs = []
    if not more:
        status = "ok"
        return reply.text
```

`inputs` 是这一轮要通知观察者的新输入。清空它以后，原问题还在 `messages` 中，第二轮依旧能看见问题，但不会重复发布用户消息事件。`serial` 按序调度 S02 的 `dispatch`，`commit` 把每条工具回执写回历史。

## 2. 同一条流的两个出口

![流式适配器连接 LLM。Agent Loop 把临时增量交给事件订阅者，只有完整回复才能进入消息历史和工具执行器。](images/events.svg)

| 层次 | 输入 | 输出 | 它不知道什么 |
|---|---|---|---|
| 流式适配器 | 服务端发送的协议片段 | 文本、参数增量和最终助手消息 | 界面如何渲染，工具能否执行 |
| Agent Loop | 适配器的输出、本轮工具结果 | 事件、消息历史、最终回答 | 终端颜色或进度条的样式 |
| 事件消费者 | `Event` | 可见文本、日志或统计 | 服务端的分片格式 |

S04 直接把一个异步消费者 `emit` 传给循环。[终端视图](view.py) 可以换成只记录事件的函数，无需修改循环。S05 再让多个订阅者共用这条路径。

## 3. 一个异步生成器，两个承诺

对照 S03 的 `Provider.complete`，新的 [StreamProvider](streaming.py) 只改变结果交付方式。模型看到的历史和工具声明保持一致。

```python
type OutputStream = AsyncGenerator[str | ToolDelta | AssistantMessage, None]


class StreamProvider(Protocol):
    def stream(self, messages: list[Message], tools: list[ToolSpec]) -> OutputStream: ...
```

- 每个字符串只含本次新增的文字。一个片段可能是半个词，也可能是一整句。只请求工具时，允许没有文本增量。
- `ToolDelta(index, fragment)` 标记工具参数所属的块及本次新增的字符串。同一索引可以出现多次。命令行只展示索引和长度，片段可能含文件内容。
- 成功的流在末尾恰好给出一个 `AssistantMessage`，里面包含完整文本和全部调用。它仍须通过 S03 的 `checked_message()` 检查。

接口方法写成 `def`，因为调用方要直接取得可迭代的对象。具体实现用带 `yield` 的 `async def`。消费方通过 `async for` 等待下一个片段，在等待期间事件循环还可以接收其他输入。

## 4. 怎样知道工具参数已经收齐

两个 SDK 都会处理 HTTP 上的 Server-Sent Events（SSE）。从网络到 Python 迭代器有三种不同的边界。网络可以把一个事件拆开传输，SDK 把事件还原为协议对象，适配器再把多个对象组合成一条助手消息。一个 SSE 事件不保证恰好对应一个 Token，也不保证参数可以解析。

设想同一条助手回复有两个调用。下面是对 Chat Completions 分片的简化，保留了拼接所需的信息。

| 到达顺序 | 调用索引 | 调用 ID | 参数片段 |
|---|---|---|---|
| 1 | 0 | `a` | `{"path":"a` |
| 2 | 1 | `b` | `{"path":"b` |
| 3 | 1 | 省略 | `.txt"}` |
| 4 | 0 | 省略 | `.txt"}` |

如果只有一个字符串缓冲区，两个文件名会混在一起。若每个片段都要求带 ID，第三个片段又会被误判为无主数据。[`chat_chunks()`](streaming.py) 按 `index` 收集片段，保留最初收到的 ID，最后按索引恢复声明顺序。

```python
call = calls.setdefault(part.index, _CallParts())
if part.function:
    call.name += part.function.name or ""
    call.arguments += part.function.arguments or ""
```

**索引负责本次响应内的拼接，ID 负责跨消息配对。** 即使第四个片段已经构成合法 JSON，也要等整个响应正常结束。若服务报告长度截断，程序放弃本批调用，避免只执行一个看起来完整的前缀。字段和操作权限仍由工具层负责。

| 适配器 | 分片来源 | 本章的完成检查 |
|---|---|---|
| [Chat Completions](https://api-docs.deepseek.com/zh-cn/guides/tool_calls/) | `delta.content` 和 `delta.tool_calls` | 检查 `finish_reason`、索引连续性、参数 JSON 和 ID |
| [Messages](https://platform.claude.com/docs/en/build-with-claude/streaming) | `text_delta` 与 `input_json_delta` | 等待 `message_stop`，核对原始 JSON 与 SDK 最终内容块，复用 S03 的解码器 |

## 5. 从模型事件到 Agent 事件

[`stream_reply()`](code.py) 负责消费流。这里以最后一项的类型为准，示例省略对未知类型的防御性检查。

```python
draft = ""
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
if final is None:
    raise RuntimeError("流中断，未收到完整消息。")
return final
```

`aclosing` 让提前退出也能关闭生成器。`list(messages)` 固定了本轮的消息序列。循环等流耗尽才提交 `final`，因此「发过完整消息又继续发片段」也会被发现。

```mermaid
sequenceDiagram
    participant P as 流式适配器
    participant A as Agent Loop
    participant V as 事件消费者
    participant H as 消息历史
    A->>V: 用户消息的 message_start 和 message_end
    A->>V: 助手消息的 message_start
    loop 零个或多个增量
        P-->>A: 文本或工具参数片段
        A->>V: message_update
    end
    alt 正常结束且校验通过
        P-->>A: AssistantMessage
        A->>H: 追加一条助手消息
        A->>V: message_end
        opt 有工具调用
            A->>V: tool_execution_start 和 end
            A->>V: 工具结果的 message_start
            A->>H: 追加工具结果
            A->>V: 工具结果的 message_end
        end
    else 流中断
        A->>V: turn_end 和 agent_end 标为 error
    end
```

正常路径还有包在消息外的 `turn_start / turn_end`，以及包在所有轮次外的 `agent_start / agent_end`。事件里的 `turn` 是本次运行的轮次，从 1 开始，`agent_start` 的 0 表示首轮尚未开始。用户输入、助手回复和工具结果各有自己的 `message_start` 与 `message_end`。只有助手流在两者之间发出 `message_update`。工具内部读取多个文件块并不会产生多条消息，[S07](../s07_tool_execution/README.md) 的工具进度也有自己独立的事件类型。

以一次 `read` 为例。[Pi 的工具结果通知](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L887-L891) 在执行结束后发出消息开始与结束事件。订阅者想统计执行耗时，可以观察 `tool_execution_start / tool_execution_end`。想统计进入历史的读取结果，应先记下 `read` 的调用 ID，再按 ID 筛选 `message_end` 中的 `ToolResult`，并排除失败结果。运行 `--events` 时，终端会显示消息类型和工具结果的调用 ID。

### 用哪个事件回答问题

| 要验证的事实 | 读取的字段 | 容易混淆的地方 |
|---|---|---|
| 当前屏幕应显示什么 | `message_update.delta` 追加文字，`message` 是截至此刻的文本快照 | 把快照反复拼接会得到重复内容 |
| 哪个调用的参数在生成 | `message_update.tool_delta.index` | 块索引只在本条回复内有效。回执靠调用 ID 关联 |
| 本轮交付了哪些结果 | `turn_end.message` 与 `turn_end.tool_results` | 一条助手消息可以对应多条回执 |
| 本次运行增加了哪些消息 | `agent_end.messages` | 多次提问时，先前运行的历史不重复计入 |

## 6. 两次实验，检查同一条提交规则

在项目根目录完成 [uv 安装与配置](../README.md#快速开始)。先用离线实验制造一次中断。

```bash
uv run python s04_streaming_events/code.py --demo --events
```

[实验脚本](code.py) 第一次发出文字和半段工具参数就断开，第二次用 [Scripted](replay.py) 指定模型回复，再让本地 `read` 真实读取练习副本。对照下面四个时刻。

| 时刻 | 屏幕可见的变化 | 本次实验的历史长度 |
|---|---|---|
| 第一次流中断 | 有 `message_update`，没有对应的助手 `message_end` | 1，只有用户输入 |
| 重新运行并提交读取请求 | 助手消息结束，工具开始 | 2 |
| 工具执行完成并提交 | 调用 `r1` 有结果 | 3 |
| 第二轮文本回答结束 | 两段增量只构成一条消息 | 4 |

再使用环境中配置的模型。下列命令依次运行本章案例、切换协议并单次提问、进入自由交互。

```bash
uv run python s04_streaming_events/code.py --events --prompt
uv run python s04_streaming_events/code.py --workspace examples/workspace --read-only --protocol messages --prompt "读 shipping.py，解释边界条件"
uv run python s04_streaming_events/code.py
```

普通模式直接拼接文本。`--events` 将每段文本和事件名一起输出，方便核对顺序。模型可能在首次调用前不输出解释。输入 `exit` 退出交互。

## 7. 一条事件应该有多少个消费者

把下面的函数传给 `run_loop` 的第四个参数，就能统计每轮首次可见文本到来的时刻。记录时间用单调时钟，避免本地系统时间调整影响差值。

```python
from time import monotonic

started = {}


async def measure(event):
    if event.type == "turn_start":
        started[event.turn] = monotonic()
    elif event.type == "message_update" and event.delta and event.turn in started:
        print(event.turn, monotonic() - started.pop(event.turn))
```

只发起工具调用的轮次可能没有可见文本。测量「首次反馈」时还应记录 `tool_execution_start`。这两个度量对应不同的用户体验，不能把没有文本的请求统计成零延迟。

## 8. 付出的代价

`await emit(...)` 让消费者能够按顺序处理事件。慢速日志服务也会拖慢流的消费，这就是背压。这里的终端只打印少量信息。若增加远程日志，可以用有界队列隔离慢操作，并明确队列满时哪些进度可以合并。

S04 交互入口只在整次运行成功后保留本次新增历史。一次写入成功、随后网络断开时，文件仍然存在，交互历史却可能没有这条结果。S05 会把完整消息交给长期存活的对象保存。

## 9. 深入 Pi 源码 · 谁能看到半条消息

[Pi v1.10.0 的流消费逻辑](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L395-L443) 在处理更新事件时用新的部分消息覆盖当前槽位。

```typescript
context.messages[context.messages.length - 1] = partialMessage;
```

这里的下标很重要。Pi 在流开始时为本轮助手消息占一个位置，此后不断替换该位置。调用参数和文字可以在同一条消息中逐渐成形。结束时，它取得最终结果，更新这个位置并通知观察者。

对照 Python 版的两步操作。到达这里时流已经结束，观察者在收到结束事件时可以查到完整消息。

```python
messages.append(reply)
calls = reply.tool_calls
await emit(Event("message_end", turn, message=reply))
```

对照 [Agent 的状态处理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent.ts#L543-L581)，流中的临时消息和已经结束的历史消息由不同字段承载。不能根据循环内部有一条临时消息，就推断下一次请求一定带着半成品。

Python 版把临时文本快照放在事件中，参数片段用 `ToolDelta` 表示。Pi 的 [事件定义](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/types.ts#L490-L514) 还区分思考内容和各类块的开始、结束。教程只建模当前两种协议实际使用的文本与工具增量。

### 主动报告截断与意外断流

假设服务声明输出已达上限，第一项 `write` 看似完整，第二项只剩半个 JSON。第一项也可能缺少后续内容。[Pi 的截断处理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L250-L261) 在进入执行器前就做决定。下面省略调用参数。

```typescript
message.stopReason === "length"
    ? await failToolCallsFromTruncatedMessage(toolCalls, emit)
    : await executeToolCalls(currentContext, message, config, signal)
```

[`fail_truncated`](code.py) 对应第一条路径。能定位所有调用时，按 ID 逐条发布失败回执，下一轮模型可以重新发出完整调用。Python 对无法解析的参数只留下空对象作为失败记录，绝不拿它执行。普通断流、缺少可靠 ID、纯文本超限则报错退出。可以运行 `uv run pytest -q tests/test_runtime_progression.py -k truncation`，检查两个协议下的实际写入次数都为零。

## 10. 动手练习

让 [离线脚本](code.py) 在产出完整助手消息后再发一段文字。然后让两个不同索引的工具调用共用同一个 ID。哪一层应该拒绝它们？

<details>
<summary>查看验证方法</summary>

第一种违反流的终止约定，由 `stream_reply` 拒绝。第二种破坏结果配对，由 `checked_message` 拒绝。两种情况都不能触发真实写入。运行 `uv run pytest -q tests/test_streaming.py`，对照断流与交错片段的测试。

</details>

## 11. 本章总结

流式适配器重建完整语义，循环决定何时提交，事件让界面提前观察进度。接下来要处理的问题是，用户中途取消时，谁负责保存已完成的工作？

[上一章 · 模型抽象](../s03_llm_abstraction/README.md)　·　[返回目录](../README.md)　·　[下一章 · 有状态 Agent](../s05_stateful_agent/README.md)
