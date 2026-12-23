# S07 · 工具执行引擎

[课程首页](../README.md)　/　[06 插话与追问](../s06_steering_followup/README.md)　/　**07 工具执行引擎**

**模型一次请求多个工具时，谁来决定哪些可以同时执行，哪些必须等待，哪些应该直接拒绝？**

[本章实验](code.py) · [搜索工具](workspace_tools.py) · [执行器](executor.py) · [注册表](../s02_tool_use/code.py) · [结果写入](../s04_streaming_events/code.py) · [测试](../tests/test_executor.py)

## 1. 一条助手回复，三种顺序

S02 在 `for` 循环里逐一执行工具。先提出的调用先开始，也先完成，历史顺序自然与调用顺序相同。若第一个工具很慢，后面所有独立读取都得排队。

把所有调用一起启动又有另一个问题。读取可以依赖同一批中的写入，后一个调用也可能需要看到前一个操作的结果。即使工具独立，界面也需要尽快显示进度，而复查历史的人希望按模型提出调用的次序阅读。

| 顺序 | 由谁决定 | 本章规则 |
|---|---|---|
| 预检顺序 | 执行器 | 按助手请求次序校验参数并检查策略 |
| 完成顺序 | 实际执行和耗时 | 完成一项就发出一条 `tool_execution_end` |
| 写入历史的顺序 | 循环与执行器 | 按助手声明的顺序返回全部 `ToolResult` |

调用 ID 把这三种顺序联系起来。**每个有效的调用 ID 最终都有一个结果，包括被拒绝的调用。**

## 2. 执行策略放在哪里

![工具执行器在批次内处理预检、串行或并发执行和结果归集。订阅者接收实时进度，历史按 LLM 调用顺序提交。](images/execution.svg)

从 [本章 Agent](code.py) 的 `self.execute = self.executor.submit` 开始。此前三章使用 S04 的 `serial`。S07 把同一个位置换成 [`ToolExecutor.submit`](executor.py)，沿用 [S06 的双层循环](../s06_steering_followup/code.py)。`submit` 接受本轮调用、注册表、轮次和两个回调。

- `emit` 让观察者尽早知道哪一项开始或结束。
- `commit` 把一条回执交给 S04 的 `run_turn`，写入历史并发出消息事件。

要独立测试策略，可以直接调用 `executor.execute`，仅取回有序的结果列表。它和 `submit` 共用 `_batch`。具体的搜索注册和权限策略在 [`setup`](workspace_tools.py) 中。

```python
return ToolExecutor(parallel=not args.serial, before=before, after=after)
```

`parallel` 决定是否允许并发。`before` 可以拒绝某次操作，`after` 可以加工已经产生的结果。参数校验、策略拒绝、调用失败都发生在这个局部边界内，循环仍能用统一的结果格式继续。

## 3. 判断一整批能否并发

下面三个本地 `Tool` 字段分别控制并发、进度和取消。它们都不会出现在发给 LLM 的 `ToolSpec` 中。

| 字段 | 默认值 | 用途 |
|---|---|---|
| `parallel_safe` | `False` | 只有显式标记过的工具才有资格并发 |
| `stream` | `None` | 可选的异步生成器，逐段交付工具结果 |
| `cancellable` | `False` | 同步工具可以在各块之间检查宿主的取消信号 |

执行器先根据批次中的工具名选模式，再按该模式进行预检与执行。

```python
concurrent = self.parallel and all(
    call.name in tools and tools[call.name].parallel_safe for call in calls
)
```

`read`、`search` 和本课程严格限制的只读 `bash` 允许并发。`write`、`edit` 以及未知工具会让整批回到串行。对于新加入的工具，作者要显式判断它能否与其他已标记的工具同时运行。

这个规则偏保守。写 `a.txt` 和读 `b.txt` 通常互不影响，但判断两个路径是否共享同一资源还涉及链接、工作目录和工具内部行为。小型教学执行器采用整批策略，牺牲一部分可并发的机会，换来容易推导的顺序。

## 4. 预检和执行为何分开

串行模式每次只处理一个调用。预检通过后立即执行，完成后才处理下一个。并发模式先走完所有预检，再统一启动获准的调用。以下是[执行器](executor.py)的并发分支。

```python
ready = []
for call in calls:
    # 省略开始通知、取消检查和串行分支
    prepared = await self._prepare(call, tools)
    if isinstance(prepared, Outcome):
        await finish(call, prepared)
    else:
        ready.append(prepared)

async with asyncio.TaskGroup() as group:
    for call, tool in ready:
        group.create_task(run(call, tool))
```

`_batch` 先发布 `tool_execution_start`。`_prepare` 再依次做参数规范化、S02 的 `validate_call` 校验和 `before` 策略检查。预检失败立即得到 `Outcome`，后续不会运行工具和 `after`。开始事件只表示执行器已经接手。

例如，老版本工具使用 `file`，新版本使用 `path`。工具可定义 `prepare_arguments` 把 `{"file":"a.txt"}` 转成 `{"path":"a.txt"}`，再交给校验和权限检查。规范化只改调用副本，历史仍能还原原始请求。`before` 也拿到副本，避免检查通过后悄悄更换执行路径。参见[参数迁移测试](../tests/test_runtime_progression.py)。

S02–S06 的 `--read-only` 会在注册时移除写工具。本章的[只读策略](workspace_tools.py) 保留声明，在写入前检查工具名。这个钩子可以拒绝字段完全合法的调用。

```python
def before(call: ToolCall) -> str | None:
    if args.read_only and call.name in {"write", "edit"}:
        return "只读模式禁止写入，请改为说明修改建议。"
    return None
```

S01 只向模型提供 `read`。S07 的 `--read-only` 则保留写工具声明，让读者看到模型尝试调用、执行器拒绝、结果进入上下文的完整过程。这个策略只覆盖课程内置的写操作。添加新工具时也要检查它的副作用。

## 5. 进度、结果与错误

如果直接搜索 `read` 返回的文字，会漏掉第 2,001 行以后的命中，还可能匹配到 `offset=` 这样的页尾提示。[`search`](workspace_tools.py) 只复用路径检查和底层的 [`text_chunks`](../s01_agent_loop/read.py)，在原文件上按行做字面量匹配。

当一个搜索词横跨两个文件块时，前一块末尾最多需要保留「搜索词长度减一」个字符。以搜索 `subtotal` 为例，上一块以 `subt` 结束，下一块以 `otal` 开始。单独查找任意一块都会漏掉这次匹配。下面是扫描同一行时的更新逻辑。

```python
overlap = len(query) - 1
combined = suffix + part
matched = query in combined
suffix = combined[-overlap:] if overlap else ""
```

换行后清空 `suffix`，防止把两行拼成一个词。即使匹配出现在超长行的末尾，也会报告行号并注明预览截断。默认最多返回 100 条匹配，可用 `limit` 调整。每行预览 500 个字符，结果正文最多 50 KiB。刚好找到 100 条时，还需看到第 101 条才有证据提示省略。

工作线程每次推进到下一个命中或块边界。终端能在后续文件块尚未读取时收到 `tool_execution_update`，没有命中的块只让出执行权。执行器按顺序拼接增量，`after` 再去掉结果末尾空白，完整文本只作为一条工具结果提交。

| 发生什么 | 结果如何处理 |
|---|---|
| 未知工具、字段错误或策略拒绝 | 跳过工具函数，直接形成失败结果 |
| 已启动的工具报告预期错误 | 保留便于修正的原因，例如「文件不存在」 |
| 工具或钩子发生意外异常 | 局部转成失败结果，隐藏原始异常内容 |
| `after` 意外改掉调用 ID | 拒绝替换，用原 ID 报告结果处理错误 |
| 整次运行取消 | 停止后续调度，保留已知结果，为没有结果的调用补齐失败记录 |

执行后钩子改变的是交给模型的结果。即使钩子返回失败，已经创建的文件也仍然存在。若要禁止某个操作，必须在执行前处理。

## 6. 让较晚提交的调用先完成

设同一批有慢速搜索 `s` 和快速读取 `r`。下面是一种可能的执行次序，两条工具调用的开始事件都早于实际并发执行。

```mermaid
sequenceDiagram
    participant E as 执行器
    participant S as 搜索 s
    participant R as 读取 r
    participant V as 事件订阅者
    participant H as 消息历史
    E->>V: 依次报告 s 和 r 开始
    Note over E,R: 两个调用都通过预检
    par 搜索分段输出
        E->>S: 执行搜索
        S-->>V: 更新 s 的匹配行
    and 独立读取
        E->>R: 读取文件
        R-->>E: r 已完成
        E->>V: 报告 r 完成
    end
    S-->>E: 最后一行已交付
    E->>V: 报告 s 完成
    E->>H: 按声明顺序提交 s、r
```

执行器在 `finish` 里先用 `finished[call.id]` 保存结果，再通知订阅者。等待所有任务结束后，按原调用列表取值。

```python
for call in calls:
    await submit_one(call)
return [finished[call.id] for call in calls]
```

如果使用 `list(finished.values())`，读取先完成时 `r` 会排在前面。S03 的协议还能靠 ID 配对，但不同运行会产生不同的历史次序。按原列表重建让日志、测试和后续请求更容易复查。另一项代价是下一次模型请求必须等本批最慢的工具完成。

## 7. 实验 · 对同一批请求更换策略

```bash
uv run python s07_tool_execution/code.py --demo --events
uv run python s07_tool_execution/code.py --demo --serial
uv run python s07_tool_execution/code.py --demo --read-only
```

每条命令都使用独立副本和相同的模型回放。第一批在 `shipping.py` 里检索 `subtotal` 并读取文件。第二批创建 `notes.md`，随后读取这个新文件。回放器即使遇到失败也会照常请求后续读取，便于检查实际效果。

| 启动方式 | 第一批 `s, r` | 第二批 `w, v` |
|---|---|---|
| 默认 | 允许并发。搜索报告匹配行，读取可能先完成 | 含写入，整批串行。读到「检查边界」 |
| `--serial` | 搜索完全结束后才开始读取 | 同样先写后读 |
| `--read-only` | 仍可并发读取 | 拒绝创建文件，后续读取报告文件不存在 |

三次输出最后一行的结果顺序都应为 `['s', 'r', 'w', 'v']`。真实耗时会波动，无法仅凭某一次日志证明两个工具确实重叠运行。[并发测试](../tests/test_executor.py) 让第一个工具等待第二个工具发出完成事件。若代码退回串行，测试会因等待超时失败。

## 8. 回到真实模型

```bash
uv run python s07_tool_execution/code.py --read-only --events --prompt
uv run python s07_tool_execution/code.py --serial --prompt "新建 notes.md，写入一行内容，再读回核对"
uv run python s07_tool_execution/code.py --read-only
```

第一条请求模型在同一轮里读取并搜索，模型也可能选择两轮。此时两个 `turn_start` 表示调度单位已经分开，即使允许并发也不会跨轮执行。第二条会在当前目录新建 `notes.md`，请在可供练习的目录中运行，或用 `--workspace` 指定目录。第三条进入交互，继续支持 S05 和 S06 的控制命令。

如果给程序传入 `--workspace`，就会直接访问指定目录。只读模式仍会把读取结果发给选择的模型服务，请只使用可以分享的文件。

## 9. 深入 Pi 源码 · 为什么先存函数，最后才调用

在 [Pi 的批次分支](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L482-L497) 中，原版先检查工具自己的 `executionMode`，再结合全局配置选择路径。

```typescript
if (config.toolExecution === "sequential" || hasSequentialToolCall) {
```

一个显式要求串行的工具会改变整批的模式。教学版保留整批决策，但默认只信任显式声明可并发的工具。如果新增工具时忘记配置，教学版倾向于少并发。

再看 [Pi 的并发实现](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L551-L614)，下面先摘出保存函数的位置，再把最后的批量等待改写成两步，方便检查何时启动调用。

```typescript
finalizedCalls.push(async () => {
    // 此处省略调用、结果处理和完成通知
});
```

```typescript
const tasks = finalizedCalls.map(item => {
    if (typeof item === "function") return item();
    return Promise.resolve(item);
});
const ordered = await Promise.all(tasks);
```

第一段保存的是一个尚未调用的异步函数。假如预检时就调用它，前一个工具可能在后一个策略检查前已经启动。原版允许数组里同时存在预检失败的现成结果和获准执行的函数。第二段遍历数组时才调用函数。`Promise.all` 等待全部结果，并保留输入顺序。工具自身发出的完成通知仍可以乱序到达。

Python 版用 `ready` 存放获准的调用，用 `finished` 存放已完成结果，再由 `TaskGroup` 管理任务生命周期。[Pi 的串行分支](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L505-L547) 逐项发出结果消息，Python 版也在每个串行调用结束时提交一次。并发分支要等整批完成后按原序提交。对照 [`test_tool_messages_follow_execution_policy`](../tests/test_executor.py) 可以看到同一批调用在两种模式下各有几条消息，何时可见。

### 哪些结果可以省掉一次模型请求

[Pi 的整批停止判断](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L640-L652) 对非空批次检查 `every`。Python 从反方向问「是否还有结果需要模型处理」。

```python
return any(not item.terminate for item in outcomes)
```

例如，`before` 拒绝写入并返回 `Block("已交给人工处理", terminate=True)`。同批还有一项读取成功。如果这条读取返回普通结果，模型仍会收到全部回执。若 `after` 也将读取结果包装成 `Outcome(result, terminate=True)`，才会省去自动请求。S06 的插话、追问和显式继续仍可启动下一轮。

`terminate` 只影响调度。模型历史中仍然只有 `ToolResult`。Pi 还允许工具自身提出停止建议，课程沿用 S02 的文本工具接口，由钩子表达建议。运行 `uv run pytest -q tests/test_runtime_progression.py -k termination`，比较两种情况下模型收到的请求数。

### 搜索和命令为什么采取不同的截断方向

[Pi 的 grep](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/grep.ts#L80-L105) 用匹配数量和输出字节数限制结果。[Pi 的 Bash](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/bash.ts#L270-L301) 则优先保留末尾，因为失败原因经常在最后几行。教程的 `search` 只处理指定文本文件的字面量匹配，未实现跨目录正则搜索。受限 `bash` 使用临时文件取得输出尾部，返回后关闭并清理，不保留原版的完整日志文件。

## 10. 动手练习

将 `after` 暂时改成对成功搜索返回错误的 `call_id`。再让 `before` 拒绝另一个调用。观察两次失败分别有没有产生进度事件，检查其余读取能否完成。

<details>
<summary>查看验证方法</summary>

经过 `after` 的搜索已经执行，可以有更新事件。预检拒绝只有开始与完成事件。两者最终都应以原 ID 记录失败。运行 `uv run pytest -q tests/test_executor.py`，对照 `test_hook_failures_are_local` 和 `test_abort_resolves_every_call`。还可以把 `--serial` 加到第一条实验命令，观察开始事件何时变化。

</details>

## 11. 第二阶段回顾

S04 用事件区分进度与完整消息。S05 让会话跨越多次运行。S06 在明确的轮次边界接收用户意图。S07 把批量执行、安全检查和结果顺序放在同一个执行器里。

回看一次运行，可以分别追踪三条证据。订阅者收到了哪些事件，下一轮模型读到了哪些消息，工作区实际发生了哪些改变。三者相互关联，各自回答不同的问题。

[上一章 · 插话与追问](../s06_steering_followup/README.md)　·　[返回课程首页](../README.md)　·　[下一章 · 上下文工程](../s08_context_engineering/README.md)
