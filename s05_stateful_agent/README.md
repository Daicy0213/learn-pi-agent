# S05 · 有状态 Agent

[课程首页](../README.md)　/　[04 流式响应](../s04_streaming_events/README.md)　/　**05 有状态 Agent**　/　[06 插话与追问](../s06_steering_followup/README.md)

**一次调用可以中途结束。怎样让会话留住已经取得的证据，又把这次运行占用的资源释放干净？**

[Agent、状态与恢复实验](code.py) · [循环](../s04_streaming_events/code.py) · [交互入口](../src/mini_pi/core/console.py) · [测试](../tests/test_agent_core.py)

## 1. 函数返回以后，谁还记得发生过什么

S04 给循环传入一份历史，再等待它返回答案。只要每次都顺利结束，调用方很容易决定保留哪些消息。一旦用户能在模型生成途中取消，终端、循环与工具就会对「进行到哪一步」有不同的观察。

例如，终端还在显示一段草稿，上一轮的工具可能已经修改了文件。抹掉整段历史会丢失操作证据，保留草稿又会使下次请求误以为回答已经完成。

**Agent 持有会话，Agent Loop 推进一次运行。** 我们保留 S04 的循环，让同一个对象负责运行互斥、消息历史、取消和通知。这个对象可以在一次运行失败后继续服务。

## 2. 按生命周期划分状态

![Agent 在会话内持有历史、工具与订阅者。活动任务连接 LLM 和工具，更新临时状态并通知界面。](images/state.svg)

| 生命周期 | 由谁保存 | 哪些值属于这里 | 何时清理 |
|---|---|---|---|
| 会话 | `Agent` 及其 `state` | 模型提供方、注册表、订阅者、消息历史 | `reset()` 清除历史，进程退出释放对象 |
| 一次运行 | `_task`、`_idle` 和 `state.running` | 活动任务、收尾信号、互斥状态 | 运行的 `finally` |
| 正在生成的回复 | `state.partial`、`state.streaming_message` | 文字与当前助手草稿 | 完整消息提交或运行结束 |
| 一批工具 | `state.pending` | 已经开始但尚未收到完成通知的调用 ID | 每次完成移除，运行结束兜底清空 |

`state.status` 表示最近一次运行的结果，`state.turn` 保留最后一轮的编号。它们方便任务结束后检查。`state.running` 则回答此刻能否接收新任务。这两个问题在收尾过程中会得到不同答案。

## 3. 为什么同一会话只允许一个活动任务

设想两个请求同时基于历史 H 发出。第二个先完成，把自己的工具结果加入 H。第一个回来后继续写入，它看到的前提已经与自己的请求不同。即使 Python 从未同时修改一个列表，历史也会混入两条互不知情的决策路径。

[`Agent.prompt()`](code.py) 先检查空闲状态，随后追加用户消息并启动一次运行。队列的处理在 S06 展开。

```python
async def prompt(self, text: str) -> str:
    self._require_idle()
    self.state.messages.append(user_message(text))
    return await self._run()
```

`_run()` 在第一次挂起前将 `running` 置为真。只要在同一事件循环中调用，另一份提交就会先看到这个标志。这里没有提供跨线程同步。要同时处理两条独立任务，可以分别创建 Agent，并给它们分配独立的工作区。

沿着 [`Agent._run`](code.py) 往下读。`_drive` 只是把当前的模型、工具、历史和 `_emit` 交给上一章的 `run_loop`。状态管理集中在创建任务前和等待任务后的两个位置。下面省略错误状态赋值和临时字段清理。

```python
self._idle.clear()
self.state.running = True
self._task = asyncio.create_task(self._drive(resume))
try:
    return await self._task
finally:
    self._task = None
    self.state.running = False
    self._idle.set()
```

`_task` 给 `abort()` 一个可以取消的目标。`_idle` 让外部等待整个运行结束。二者分开保存，等待者不必接管模型回答或捕获另一个任务的异常。

## 4. 用事件更新状态，再让界面读取

[`_emit()`](code.py) 接收 S04 的事件。下面是更新逻辑的一部分。

```python
if event.type == "message_update":
    state.partial += event.delta
elif event.type == "message_end":
    state.partial = ""
    state.streaming_message = None
elif event.type == "tool_execution_start" and event.call:
    state.pending.add(event.call.id)
elif event.type == "tool_execution_end" and event.call:
    state.pending.discard(event.call.id)
```

历史由 `run_loop` 就地更新，`_emit` 只维护运行现场。若又在订阅者里追加一次 `event.message`，下一轮就会得到重复的助手回复和工具结果。

观察者可以是同步或异步函数。`subscribe` 返回一个退订函数。下面的代码放在已有 `agent` 的异步函数内即可使用。

```python
def inspect_progress(event):
    if event.type == "message_update":
        print("草稿长度", len(agent.state.partial))


remove = agent.subscribe(inspect_progress)
try:
    await agent.prompt("简要说明你能使用哪些工具。")
finally:
    remove()
```

如果模型先给出「先」，再给出「读」，第二次通知时 `event.delta` 是「读」，`state.streaming_message.text` 已经是「先读」。此刻历史里还没有这条助手消息。运行 `uv run pytest -q tests/test_runtime_progression.py -k draft`，可以看到测试同时检查了两次运行的草稿和消息范围。

同一事件的监听器按注册顺序执行。普通监听器异常只记录日志，不会改变工具结果。若要阻止执行，应该使用 S07 的执行前钩子。

## 5. 取消请求和空闲通知之间还有一段时间

```mermaid
stateDiagram-v2
    state "空闲" as Idle
    state "运行中" as Running
    state "取消已请求" as Cancelling
    state "等待收尾" as Finishing
    [*] --> Idle
    Idle --> Running: prompt 或 continue_
    Running --> Cancelling: abort
    Running --> Finishing: 正常回答或异常
    Cancelling --> Finishing: 流关闭并处理未完成调用
    Finishing --> Idle: 监听器完成并释放活动任务
```

这是控制流程的四个阶段。代码用任务句柄和标志表示其中的过渡，并没有定义四个同名枚举值。

| 操作 | 调用者可以依赖的结果 |
|---|---|
| `agent.abort()` | 首次发出取消请求时返回 `True`，重复请求或当前无运行返回 `False` |
| `await agent.wait_for_idle()` | 等待已启动的任务及其监听器收尾。当前已经空闲则直接返回 |
| `await agent.continue_()` | 从完整历史继续，重置运行轮数，不重复提交原问题 |
| `agent.reset()` | 仅空闲时允许，清空历史，保留工具、订阅与磁盘文件 |

> [!WARNING]
> `agent_end` 的监听器本身也属于收尾工作。在这个回调内等待 `wait_for_idle()` 会让任务等待自己。应当从外部控制协程等待，或让调用 `prompt()` 的协程处理返回和取消。

## 6. 继续运行前，先读历史末尾

Python 的 `continue` 是关键字，教学版把 Pi 同名方法写成 `continue_()`。判断能否继续的依据是最后一条已提交消息。本章只允许在空闲时提交新任务。

| 历史末尾 | 可能刚刚发生的事 | 继续时的选择 |
|---|---|---|
| 没有消息 | 尚未开始或刚重置 | 请先提交任务 |
| `UserMessage` | 第一轮中断 | 直接再次请求模型 |
| `ToolResult` | 工具已完成，归纳答案时中断 | 带着结果请求模型 |
| 最终助手回答 | 已自然结束 | 等待新的用户问题 |

还有一个危险时刻。助手消息已经提交，第二个工具尚未执行完。如果此时中止，[`run_turn()`](../s04_streaming_events/code.py) 会按调用顺序保留已知结果，并为没有结果的调用写入带原 ID 的失败结果。这样下一次请求仍有完整配对。失败文本提示重新核对工作区，模型也可能根据它发起新调用。

取消不能撤销已经发生的文件写入。已提交给线程的同步工具会先等到返回，再记录实际结果。`read` 能在两块之间主动停止，已开始的文件写入则需要等它完成。`continue_()` 恢复的是模型决策过程，网络连接和过往的调用都不会被自动重放。

### 大文件扫描怎样收到取消请求

[`run_sync`](../s04_streaming_events/code.py) 在提交同步工具时创建 `threading.Event`，将 `stop.is_set` 作为回调传入。收到取消请求后调用 `stop.set()`。文件扫描器在每次拉取下一块之前检查它。

```python
if cancelled and cancelled():
    raise ValueError("读取已取消。")
```

这是协作式取消，已经发出的那一次磁盘读取仍需返回。回调由宿主注入，不会列入给 LLM 的 JSON Schema。取消后继续时，已有工具调用仍保留带相同 ID 的结果。观察 `/status` 时还要区分原问题和新增输入，`continue_()` 不会为同一个原问题重复发出消息事件。

## 7. 实验 · 用一次取消区分三次请求

```bash
uv run python s05_stateful_agent/code.py --demo --events
```

[本章脚本](code.py) 给 Agent 订阅了两个观察者。终端负责输出，另一个观察者在第一次 `message_update` 时调用 `abort()`。离线模型的第一轮只要求读取 `shipping.py`，所以真正触发取消的是第二轮。

| 模型请求 | 进入请求时的历史 | 本次结果 |
|---|---|---|
| 1 | 一个用户问题 | 提交助手调用和 `read` 结果 |
| 2 | 问题、调用、结果 | 出现草稿，取消时不提交 |
| 3 | 与请求 2 相同 | 新一次运行正常完成 |

观察最后一行，应该只提交了 **1 个用户问题，发出了 3 次模型请求**。第三次请求的事件轮次重新从 1 开始。脚本在继续前退订了取消监听器，否则新的草稿还会触发中断。

## 8. 在终端里控制真实任务

```bash
uv run python s05_stateful_agent/code.py --workspace examples/workspace --read-only
uv run python s05_stateful_agent/code.py --workspace examples/workspace --read-only --prompt "读 shipping.py，设计三个边界测试"
```

第一条进入交互模式。输入「读 shipping.py，详细说明每个边界条件的影响」，运行中输入 `/status`，再输入 `/abort`。等待 `[空闲]` 后输入 `/continue`，最后可用 `/reset` 清空会话，`exit` 退出。第二条只执行一次。

[交互入口](../src/mini_pi/core/console.py) 把阻塞的 `input` 交给工作线程，把模型请求留在事件循环里。输入提示符与输出可能交错。模型已经结束时，取消会提示没有活动任务。若希望确定在某个片段中断，使用上一节的离线实验。S05 在忙时拒绝第二个普通问题，S06 会把它送入追问队列。

## 9. 深入 Pi 源码 · 为什么同时需要任务和状态

[Pi 的运行管理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent.ts#L494-L510) 将几个对象放到同一个活动记录里。

```typescript
this.activeRun = { promise, resolve: resolvePromise, abortController };
this._state.isStreaming = true;
```

`promise` 提供一个能从外面等待的结束信号，`resolve` 由收尾逻辑持有，`abortController` 管理取消意图。只靠 `isStreaming`，外部需要轮询，而且无法表达「这次运行何时完全结束」。

[取消入口](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent.ts#L331-L341) 只有一行核心操作。

```typescript
this.activeRun?.abortController.abort();
```

这行代码只传递取消信号。[`finishRun()` 与 `processEvents()`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent.ts#L529-L581) 负责清理运行状态、解除等待和通知订阅者。教学版分别用 `asyncio.Task.cancel()`、`finally` 和 `asyncio.Event` 实现。Python 的取消通过协程挂起点传播，不能强制停止另一个线程的同步文件操作。

还有一处重要差异。[Pi 的失败处理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent.ts#L512-L528) 可以构造携带停止原因的助手消息。这里将错误放在 `state.status` 和异常里，保留最后一条可再次请求的历史。这个选择简化了上面的继续规则，但只看历史无法还原每次失败原因。

## 10. 动手练习

给 `agent_end` 注册一个会等待外部 `asyncio.Event` 的异步监听器。在放行之前尝试提交新问题，并从另外一个协程等待空闲。哪一步会被拒绝？

<details>
<summary>查看验证方法</summary>

新的 `prompt` 会抛出 `RuntimeError`。等待空闲的协程会一直等到监听器返回。运行 `uv run pytest -q tests/test_agent_core.py -k "state_and_subscription or cancel_draft"`，再查看[对应测试](../tests/test_agent_core.py)怎样用事件控制时机。

</details>

## 11. 本章总结

一次运行拥有任务、草稿和待完成工具。会话拥有完整历史以及启动下一次运行的能力。用户在运行中还可能想调整目标，让 Agent 继续做下去。下一章讨论这种输入应该在哪一轮生效。

[上一章 · 流式响应与事件](../s04_streaming_events/README.md)　·　[返回目录](../README.md)　·　[下一章 · 插话与追问](../s06_steering_followup/README.md)
