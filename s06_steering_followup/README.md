# S06 · 插话与追问

[课程首页](../README.md)　/　[05 有状态 Agent](../s05_stateful_agent/README.md)　/　**06 插话与追问**　/　[07 工具执行引擎](../s07_tool_execution/README.md)

**Agent 还在工作，用户又发来一句话。什么时候把它交给模型，才能既改变下一步，又保留已经发生的事实？**

[输入队列](queues.py) · [调度逻辑](code.py) · [交互入口](../src/mini_pi/core/console.py) · [测试](../tests/test_agent_core.py)

## 1. 输入到达的时间，和它应该生效的时间

一个只能等到回答结束才接受输入的 Agent，会错过很多及时纠正方向的机会。然而直接在运行中再调用一次 `prompt()`，会让两个循环争用同一份历史。S05 已经禁止这种重入。

能否把新文字直接追加到 `messages`？已经发出的模型请求看不到它。更麻烦的是，新文字可能正好落在一条助手调用与它的工具结果之间，破坏 S03 的消息配对。

Pi 的做法是先接收意图，再由当前循环选择插入位置。用户可以要求尽快调整当前任务，也可以把新工作留到当前任务完成以后。**队列决定何时进入历史，进入历史后两者都是普通用户消息。**

[本章的 `Agent`](code.py) 继承 [S05](../s05_stateful_agent/code.py) 的活动任务、监听器和取消逻辑。先看 `_drive` 怎样把 `self.inbox` 交给新的 `run_loop`，再看双层循环。模型请求和工具提交仍由 [S04 的 `run_turn`](../s04_streaming_events/code.py) 完成。

## 2. 两个队列和一条独立的取消路径

![运行时输入进入插话或追问队列。两者分别在轮次边界和自然停止点加入模型历史。取消直接作用于活动任务。](images/queues.svg)

| 用户意图 | 接口 | 最早生效位置 | 需要下一次模型请求吗 |
|---|---|---|---|
| 插话（steering） | `agent.steer(text)` | 本轮结束后、下一轮开始前 | 需要 |
| 追问（follow-up） | `agent.follow_up(text)` | 当前任务本来可以结束时 | 需要 |
| 取消（abort） | `agent.abort()` | 任务处理取消请求时 | 不需要 |

这里的**自然停止点**指助手已经给出无工具调用的回复，且插话队列为空。超限、取消和网络错误都不属于自然停止。新消息能否被模型理解，还取决于模型本身。程序只能保证在约定的轮次发送它。

## 3. 队列只处理优先级和先后关系

[`Inbox`](queues.py) 用两个 `deque` 保存尚未交给模型的 `UserMessage`。每个队列从右侧添加、从左侧取出，同类输入按先进先出处理。

```python
def drain(self, *, idle: bool) -> list[tuple[UserMessage, str]]:
    if self.steering:
        queue, kind, mode = self.steering, "steer", self.steering_mode
    elif idle and self.follow_ups:
        queue, kind, mode = self.follow_ups, "follow_up", self.follow_up_mode
    else:
        return []
    count = len(queue) if mode == "all" else 1
    return [(queue.popleft(), kind) for _ in range(count)]
```

这里的 `idle=True` 表示**当前任务已到自然停止点，可以取追问**。此时 Agent 仍持有运行权，`state.running` 仍然为真。只有队列也空了，才会走到 S05 的收尾阶段。

为什么不把所有消息装进一个先进先出队列？假设先收到「做完后写个摘要」，后收到「请把范围缩小到一个模块」。若严格按到达顺序消费，摘要就会挡住范围调整。分开存放使得两个队列都可以只看队首。

## 4. 在循环里放两个检查点

[`run_loop()`](code.py) 把 S04 的单层循环改为内外两层。内层处理当前任务和插话，外层在自然停止点检查追问。下面展示一次正常轮次完成后的决策，图中的「有工具调用」指刚结束的助手回复曾请求工具，此时本批工具结果已经写入历史。

```mermaid
flowchart TD
    T["提交本轮回复及全部工具结果"] --> S{"有插话吗？"}
    S -->|有| A["按模式选择插话"]
    S -->|无| C{"本轮有工具调用吗？"}
    C -->|有| R["带着工具结果继续"]
    C -->|无| F{"有追问吗？"}
    F -->|有| Q["按模式选择追问"]
    F -->|无| E["自然结束"]
    A --> B{"还有轮数预算吗？"}
    R --> B
    Q --> B
    B -->|无| X["保留队列，报告超限"]
    B -->|有| N["如有选中消息，出队并追加到历史"]
    N --> L["请求 LLM 并执行本轮工具"]
    L --> T
```

下面摘出 [调度循环](code.py) 的主要分支，暂时省略 `finish_turn` 和错误处理。`more` 表示这批工具等待模型处理结果。本章的 `serial` 只要执行了工具就返回真。

```python
while True:
    while True:
        turn += 1
        reply, more = await run_turn(provider, messages, tools, turn, inputs, notify, execute)
        inputs.clear()
        if not more and not inbox.steering:
            break
        accept(idle=False)

    if not inbox.follow_ups:
        return reply.text
    accept(idle=True)
```

这里可以推导出两个容易忽略的行为。

1. 一轮同时有工具结果和插话，只触发**一次**新请求。插话追加在最后一条结果之后。
2. 一轮没有工具调用，只要有插话，循环仍会继续。这修正了 S01 里的简化停止条件。

`accept` 取出消息并记入历史，同时保存待通知的输入。外层使用 `accept(idle=True)`。取出的追问先追加到历史，再走一次内层循环。追问也可能触发工具，届时依然允许用户插话。

## 5. 调整方向、停止工作和禁止写入的区别

假设助手在同一条回复里请求先读文件再写报告。读文件时，用户补充「只分析，不要写文件」。这一句何时能保护文件？

| 选择 | 对当前批次有什么影响 |
|---|---|
| `/steer 只分析，不要写文件` | 等当前批次完成后才送给模型，写入可能已经发生 |
| `/abort` | 请求取消，尚未提交给工作线程的调用可以被阻止，已发生的操作仍然保留 |
| 启动 S07 时加 `--read-only` | 本地执行前钩子在调用写入工具之前拒绝操作 |

> [!IMPORTANT]
> 希望当前任务改变方向时用插话。必须禁止某类文件操作时，在执行层设置策略。等待模型读到新文字不能提供权限保证。

## 6. 离线实验 · 故意让追问先到

```bash
uv run python s06_steering_followup/code.py --demo --events
```

[演示脚本](code.py) 订阅了读取工具的开始事件。同一个回调先发追问，再发插话，避免靠人工输入速度制造时机。

```python
def on_read(event: Event) -> None:
    if event.type == "tool_execution_start":
        agent.follow_up("最后列出回归测试")
        agent.steer("只分析，不修改")
```

| 请求 | 模型看到的用户输入 | 此时仍在等待 |
|---|---|---|
| 1 | 检查实现 | 请求发出时队列还是空的 |
| 2 | 检查实现、只分析，不修改 | 最后列出回归测试 |
| 3 | 检查实现、只分析，不修改、最后列出回归测试 | 无 |

对照 `--events` 中的轮次。`steer` 的消息开始和结束出现在第 2 轮，`follow_up` 出现在第 3 轮。它们都属于真正接收输入的那一轮。在上一轮结束时就把输入记作上一轮的消息，会使读者误以为上一轮的模型已经看到了它。[Pi 对待处理消息的通知](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L199-L210) 也发生在下一轮开始之后。

为什么查看请求快照？[Scripted](../s04_streaming_events/replay.py) 的回答预先写好，无法证明模型理解了输入。它在每次 `stream()` 开始时复制历史列表。比较三份请求，才能验证循环确实按预期投递了消息。第二份快照里还包含第一次读取的真实结果，命令只筛选了用户输入用于显示。

## 7. 真实交互 · 在 Agent 忙时提交输入

```bash
uv run python s06_steering_followup/code.py --workspace examples/workspace --read-only --events
```

依次输入以下内容。第一行发起任务，后面三行要在出现 `[空闲]` 之前提交。

```text
请读 shipping.py，分析边界问题并解释测试方法，暂不修改。
/follow 最后再给出测试用例名称
/steer 把分析限制在整数订单金额
/status
```

`/status` 中的数字表示**尚未投递**的消息数。某条插话已经打印为 `[steer]` 时，队列长度可能已经变为零。任务执行很快时，命令也可能落在空闲期，此时直接输入新问题即可。

- 忙时输入普通文本，终端按追问排队。空闲时输入普通文本，启动一次新运行。
- `/steer` 和 `/follow` 仅在运行中接收非空文字。`exit` 等待活动任务结束后退出，需要尽快停止可先用 `/abort`。
- `uv run python s06_steering_followup/code.py --prompt` 单次使用本章案例，不读取后续键盘输入。要观察精确时机，用 `--demo` 或通过 Python 的订阅回调提交。

## 8. 限制连续工作的长度

一次运行中的工具请求、插话和追问共享 8 轮预算。第 8 轮已给出最终回答且队列为空时正常结束。只有还需要第 9 轮时才报告超限。代码先查预算，再调用 `popleft()`，因此不会取走一条没有机会处理的消息。

取消与超限都保留尚未消费的队列。`/continue` 会根据历史末尾选择下一步。末尾是工具结果时优先带上插话，先让模型处理已有证据。末尾是最终助手回答时，可以直接取插话或追问重启。新发 `prompt` 也会带上先前未投递的一条插话。要丢弃原任务和队列，可用 `/reset`，它会同时清除历史。

严格优先级意味着持续到达的插话会推迟追问。每轮只取一条容易观察每个输入的影响，代价是更多模型请求。可以分别配置两个队列。下面让插话整批送达，追问仍逐条处理。

```bash
uv run python s06_steering_followup/code.py --steering-mode all --follow-up-mode one-at-a-time --read-only --events
```

假设第一轮结束前已按顺序排入「追 1、插 1、追 2、插 2」，此后每轮都只给出文字回答。两种模式产生以下差别。

| 模式 | 第 2 轮新增 | 第 3 轮新增 | 第 4 轮新增 | 第 5 轮新增 |
|---|---|---|---|---|
| 两者默认 | 插 1 | 插 2 | 追 1 | 追 2 |
| 仅插话 `all` | 插 1、插 2 | 追 1 | 追 2 | 已结束 |
| 仅追问 `all` | 插 1 | 插 2 | 追 1、追 2 | 已结束 |

`all` 只取当前队列中的消息，不会把两个队列拼在一起。用 `uv run pytest -q tests/test_runtime_progression.py -k delivery_modes` 可稳定复现后两行。

## 9. 深入 Pi 源码 · 两个循环各自守住什么

[Pi 的内层条件](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L171-L179) 把两种「现在还有工作」写在一起。

```typescript
while (hasMoreToolCalls || pendingMessages.length > 0) {
```

`hasMoreToolCalls` 表示工具反馈还要交给模型，`pendingMessages` 表示已经取出、等待交给下一轮的消息。Pi 在进入循环之前也会读取一次插话，所以在首次请求前到达的输入有机会一起发送。

再看 [本轮结束时的判断](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L274-L305)。为突出两处读取的位置，下面用 TypeScript 等价改写，假定两个回调都已提供。

```typescript
const steering = await config.getSteeringMessages();
if (steering.length || hasMoreToolCalls) {
    // 留在内层，将工具结果和插话一起交给下一轮
    continue;
}
// 离开内层才需要做下面的检查
const followUps = await config.getFollowUpMessages();
```

这里由配置提供「如何取消息」，由循环决定「何时取消息」。同一个循环可以接入不同输入来源。教学版把队列固定为 `Inbox`，采用 [Pi 默认的逐条投递方式](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent.ts#L240-L249)，也允许为任一队列选择 `all`。

### 宿主也能决定继续或结束

[Pi 的 `finishTurn`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/README.md#L120-L130) 在工具回执全部就绪后、对外发出 `turn_end` 前运行。教程在 `notify` 中先等待 `agent.finish_turn(event)`，再通知订阅者。下面的代码可加到 `demo` 中，在 `agent.prompt` 之前安装。

```python
async def finish(event):
    if event.status == "ok" and event.turn == 1:
        return "continue"


agent.finish_turn = finish
```

实验里第一轮已有读取结果和插话，它们本来就会触发第二轮。加上 `continue` 仍然只发三次请求。若工具、插话、追问都没有安排下一轮，`continue` 会用现有历史再请求一次。每轮都返回它会耗尽预算。

换成 `"end"` 则会在第一轮结束后立即返回，队列保留。模型失败或任务取消会结束运行，回调的返回值不会使它们自动重试。Python 传入的事件只包含本轮摘要信息，宿主还可以从 `agent.state` 查看完整历史。

再对照 [Pi 的 `continue()`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent.ts#L370-L396)。当历史以助手回复结束，它先尝试插话，再尝试追问。取出插话重新启动时还会跳过首次插话检查，避免一次恢复连续取两批。教学版由 `continue_()` 检查是否有工作可做，再让 `run_loop(resume=True)` 在首轮前只取一次队列。原问题留在历史中，只有新取出的输入才会触发用户消息事件。

## 10. 动手练习

把离线脚本改成先排两条追问，再排两条插话。设置 `max_turns=1`，让每次继续都只能发出一轮请求。增加足够的 `Scripted` 回复。每次超限后检查历史和两个队列的长度。

<details>
<summary>查看预期结果</summary>

第一轮结束后还剩两条插话和两条追问。如果后续回答都不再请求工具，此后四次继续应依次处理插话 1、插话 2、追问 1、追问 2。运行 `uv run pytest -q tests/test_agent_core.py -k "queue or budget or steering"`，查看[已有测试](../tests/test_agent_core.py)如何验证同类顺序和恢复。

</details>

## 11. 本章总结

插话改变最近一次可用的决策，追问延伸当前任务的自然停止点，取消作用于活动任务。三者的区别取决于控制权交给谁、何时交出。下一章继续拆开「本轮工具全部完成」这句话。

[上一章 · 有状态 Agent](../s05_stateful_agent/README.md)　·　[返回目录](../README.md)　·　[下一章 · 工具执行引擎](../s07_tool_execution/README.md)
