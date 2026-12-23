# S16 · 架构剖析 · 从调用到证据

[课程首页](../README.md)　/　第五阶段 · 完整系统与架构设计　/　**S16**

> **一次工具调用已经完成，怎样证明结果被正确提交，并且确实进入了下一次模型请求？**

[追踪实现](code.py) · [Mini Pi 装配](../s15_mini_pi/code.py) · [事件与执行顺序](../s06_steering_followup/code.py) · [协议测试](../tests/test_mini_pi.py)

## 1. 从一个可验证的架构问题开始

终端提示“读取完成”，模型却回答“没有看到文件”。先不要凭直觉判断是哪一层出错。文件可能读对了但只返回第一页，也可能记录到另一条分支，还可能被请求级的上下文变换排除。甚至在全部链路正确时，模型也可能没有使用证据。

要区分这些情况，需要把问题拆开。**环境发生了什么，应用保存了什么，模型实际收到了什么？** 三个问题分别对应工具完成事件、已提交的日志、经过投影的请求。

## 2. 三个观察位置共享什么标识

![一次回复含两个调用。工具可以逆序完成，会话依请求顺序提交，下一次请求通过相同调用 ID 引用两份结果。](images/trace.svg)

图中展示一种可能的完成顺序，真实调度也可能先完成 `a`。一个工具名可以被调用两次，一条助手消息又可以提出两个调用。可靠的核对方式是结合会话、运行、轮次和调用 ID。单独的 `a` 并不保证在下一次运行中仍然唯一。

## 3. 逆向阅读整个系统

| 从哪个问题开始 | 第一处阅读位置 | 由它负责 | 它无需了解 |
|---|---|---|---|
| 怎样启动或恢复 | [S15 组合入口](../s15_mini_pi/code.py) | 生命周期和资源选择 | 每种协议的内容块格式 |
| 哪些动作可用 | [S13 注册表](../s13_extension_system/code.py) · [S14 策略](../s14_building_extensions/code.py) | 钩子、活动工具、授权 | HTTP 分片 |
| 这轮能看到哪些历史 | [会话层](../s11_context_compaction/code.py) | 活动路径、系统补丁、压缩与投影 | 终端颜色和排版 |
| 是否应当继续 | [Agent Core](../s06_steering_followup/code.py) | 工具反馈、插话、追问与运行上限 | 工作区的具体业务 |
| 字段怎样发送 | [流式适配器](../s04_streaming_events/streaming.py) | 协议转换、增量与完成条件 | 哪一项操作要审批 |
| 文件如何改变 | [工具实现](../s02_tool_use/code.py) | 校验、读取与写入 | 模型选型 |

这是职责分层。运行时同一对象也可能扮演两种角色。例如 `AgentSession` 持有后端，同时实现循环要求的 `stream` 方法，得以在每次模型请求之前重建上下文。依赖方向要看调用者知道的接口，不能只看函数调用的先后次序。

## 4. 完整生命周期中的两个循环

```mermaid
sequenceDiagram
    actor U as 用户
    participant A as AgentSession
    participant J as 会话日志
    participant C as Agent Core
    participant M as Provider
    participant T as 执行器
    U->>A: 提交任务
    A->>C: 开始运行
    C->>A: 用户消息提交事件
    A->>J: 追加用户消息
    loop 有工具结果或待处理输入
        C->>A: 请求下一轮
        A->>J: 从活动路径重建历史
        A->>M: 投影后的消息和工具声明
        M-->>C: 经会话层返回完整助手消息
        C->>A: 提交助手消息
        A->>J: 追加调用或文本
        opt 含工具请求
            C->>T: 校验、审批、调度
            T-->>C: 工具完成事件
            C->>A: 按序提交工具回执
            A->>J: 追加结果
        end
    end
    A-->>U: 最终回答或停止原因
```

内层循环在工具结果提交后继续，也会在轮次边界接收插话。外层在自然停止点检查追问队列。图中省略了增量消费、摘要请求和中断恢复。若模型没有提出工具调用，运行仍可能因为队列里有新输入而继续。

## 5. 在两处挂接观察者

S15 的 `wrap` 位于真正的后端边界。S05 的 `subscribe` 位于运行时事件边界。两者分别提供请求和执行证据。

```python
trace = Trace()
async with create_mini_pi(args, wrap=trace.wrap) as app:
    remove = app.agent.subscribe(trace.observe)
    try:
        await app.serve()
    finally:
        remove()
        print(trace.report())
```

[Observed.stream](code.py) 在调用前记录消息角色、工具名和回执 ID。每个文本增量、最终消息都原样 `yield` 给上层。使用 `aclosing` 确保取消时关闭上游流。`finally` 记录请求耗时、调用 ID 和厂商返回的 Token 用量。离线回放没有用量，显示 `None`。

[Trace.observe](code.py) 将 `tool_execution_end` 与 `message_end(ToolResult)` 分开记录。后者在 [ContextAgent._emit](../s08_context_engineering/code.py) 提交后才被普通监听器看到。S16 的离线实验还直接读取 `manager.messages()`，第三份证据来自日志投影。

> 结构追踪不保存原文、工具参数或密钥。普通终端仍会显示文本，S09 的明文日志也仍然存在。`--no-session` 可以关闭普通对话的磁盘记录。追踪元数据保留到当前进程退出，长时间运行需要考虑采样和保留上限。

## 6. 实验 · 两次调用，一次失败

```bash
uv run python s16_architecture/code.py --demo --events
uv run python s16_architecture/code.py --demo --serial
```

离线脚本在第一轮同时请求 `read(shipping.py)` 与 `read(missing.py)`。后一项必然失败。第二轮模型收到一条成功回执、一条失败回执，然后给出回答。对照以下预期。

| 指标 | 默认并发 | `--serial` |
|---|---|---|
| Agent 运行次数 | 1 | 1 |
| 本实验的轮次与模型请求 | 各 2 | 各 2 |
| 工具结束事件 | `a, b` 或 `b, a` | `a, b` |
| 提交顺序与第二次请求的 `results` | `a, b` | `a, b` |
| 第二次请求前新增的对话消息 | 1 条助手消息和 2 条回执 | 相同 |

代码实际比较日志中的 `toolCallId` 与第二次请求中的 `results`。这里检查的是统一消息接口。[S03](../s03_llm_abstraction/README.md) 展示了 Messages 协议如何将两个结果放入同一条用户消息，因此线上请求的消息条数还可能变化。

## 7. 实验 · 真实模型和额外请求

```bash
uv run python s16_architecture/code.py --read-only --prompt
uv run python s16_architecture/code.py --read-only --protocol messages --prompt
uv run python s16_architecture/code.py --workspace examples/workspace --read-only --keep-recent-tokens 1 --no-auto-compact
```

第三条进入交互。请模型先读取文件，再补充两个边界测试。等待空闲后执行 `/tokens` 和 `/compact 保留比较符和测试输入`，最后输入 `exit` 打印报告。压缩请求经过同一后端，也会被计数。它们不一定对应新的 `turn_start`，记录上的轮次只表示最近观察到的现场。

子进程拥有独立后端，父进程的 `Trace` 看不到其中的请求。追踪数字不能直接当作账户总费用。观察位置还在 SDK 之外，适配器编码后的原始 HTTP 报文并未被捕获。

## 8. 用证据缩小排查范围

| 已看到 | 仍需核对 | 优先定位 |
|---|---|---|
| 有调用，未执行 | 是否截断、参数错误、预检拒绝或取消 | 协议适配器与执行器 |
| 工具完成但缺提交 | 进程是否中断，日志写入是否失败 | 消息提交与存储 |
| 日志有结果，模型请求中没有 | 当前叶、压缩点、上下文 Hook | 路径投影和请求转换 |
| 请求有 ID，回答仍缺信息 | 内容是否分页、截断、报错，相关事实是否可见 | 文件工具与回答质量 |

调用 ID 证明关联关系，不能证明文件内容正确。工具写入成功也不能证明程序行为正确。需要哪一种证据，取决于用户要求验证的结论。

## 9. 对照 Pi、Learn Claude Code 与 Claude Code

### 模型边界为何位于上下文转换之后

[Pi 的 streamAssistantResponse](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L362-L387) 先允许应用转换上下文，再构造模型消息。以下两句摘自不同位置。

```typescript
messages = await config.transformContext(messages, signal);
const llmMessages = await config.convertToLlm(messages);
```

如果把观察者挂到这两步之前，可以检查应用是否保存了某条记录，却无法知道扩展会不会在发送前把它过滤掉。S16 的包装器选择了转换之后、具体 API 编码之前的位置。这使同一观察者能对照两种协议，但无法检查某个厂商最后的 JSON 编码。

### 为什么完成顺序和历史顺序不同

[Pi 的并发执行器](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L551-L615)先收集可运行项，等待整批结果，再按序构造消息。下面把相关处理缩写成两步。

```typescript
const ordered = await Promise.all(jobs);
for (const item of ordered) await commit(item);
```

`Promise.all` 按输入顺序给出对应值，较早结束的任务仍可先发完成事件。课程的 [ToolExecutor](../s07_tool_execution/executor.py) 用调用 ID 收集结果，最后按原调用列表取回。慢任务会延迟整批提交，收益是并发时仍能得到可重放的历史顺序。

### 子任务边界的三种实现视角

[Learn Claude Code 的 S04](https://github.com/shareAI-lab/learn-claude-code/blob/main/agents/s04_subagent.py) 从一份新的消息列表开始执行子任务。

```python
sub_messages = [{"role": "user", "content": prompt}]
```

这行代码已经能隔开历史。它适合用来学习上下文隔离。[Pi 的官方子任务扩展示例](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/subagent/index.ts#L340-L475)进一步启动进程，必须处理序列化、进程退出与回收。S14 复现了这一层生命周期，角色和可用工具更少。

[Claude Code 的公开 Subagents 文档](https://code.claude.com/docs/en/sub-agents)将自定义系统指令、独立上下文、工具访问范围与权限规则作为产品接口。可由此比较配置粒度。仅凭公开行为无法推断它内部如何创建或调度进程。

## 10. 动手练习

设想一次运行中先完成两个并行读取，再执行一次压缩，最后回答。若运行只有两个普通轮次，报告中出现三次模型请求，能否断定出现了重试？

<details>
<summary>核对每一层的计数单位</summary>

不能。第三次可能是摘要生成。重试也会增加请求数。结合 `failed`、`response`、请求中的工具声明、`/tree` 检查点和 `turn_start` 排查。再试一次 `--no-auto-compact` 对照。子进程请求仍需单独记录。

</details>

## 11. 五个阶段回顾

从 S01 的一次调用出发，现在可以沿着一个问题走完整条链路。模型请求什么，工具被允许做什么，反馈何时成为历史，哪些信息会参与下一次决策，什么能力可以交给扩展，以及如何在系统边界验证这些判断。

下一次设计新功能时，可以先写下一条能被实验推翻的判断。例如“用户拒绝后，目标文件的字节完全不变，下一次请求能看到拒绝原因”。这条判断同时给出了检查位置、预期结果和应当保留的证据。

[上一章 · 组装 Mini Pi](../s15_mini_pi/README.md)　·　[课程首页](../README.md)　·　[源码导读](../docs/pi-source-map.md)
