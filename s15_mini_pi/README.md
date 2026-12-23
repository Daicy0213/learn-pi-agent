# S15 · 组装 Mini Pi 与四种运行模式

[课程首页](../README.md)　/　第五阶段 · 完整系统与架构设计　/　**S15**

> **当终端、自动化脚本和编辑器共用一个 Agent，谁拥有会话，谁决定一次请求何时完成？**

[装配入口](code.py) · [事件编码](events.py) · [RPC 服务](rpc.py) · [客户端](rpc_client.py) · [协议测试](../tests/test_modes.py)

## 1. 组装一个系统时先决定谁拥有状态

一个能运行的循环只需要模型、工具和历史。真正长期使用时，终端可能关闭，模型客户端可能需要替换，同一会话可能切到另一条分支。到底哪些对象应当重新创建，哪些信息需要沿用？

本章将对象放到各自的生命周期里。任务结束，可以继续复用会话。进程结束，连接和订阅随之释放。下一次启动，根据日志恢复已提交的消息和扩展状态，重新创建能够操作当前环境的对象。

先想象三个调用者。人希望边看边追问，脚本只想拿到结果，编辑器需要在回答尚未生成时发送取消。它们可以共享一次工具调用的全部语义，差别落在输入是否持续开放、输出包含哪些记录、谁负责等待上。

## 2. 从装配图看依赖方向

![Mini Pi 的应用入口装配会话、核心和执行器，外部接入模型、日志、资源、终端和真实文件。](images/assembly.svg)

| 生命周期 | 代表对象 | 由谁创建或恢复 |
|---|---|---|
| 一次启动 | 模型客户端、工具实现、扩展回调、终端 | `create_mini_pi` 和 `compose` |
| 一条会话路径 | 消息、工具结果、系统状态、扩展记录、检查点 | S09–S11 的 `SessionManager` |
| 一次运行 | 当前任务、轮数、队列与取消信号 | S05–S06 的 `Agent` |
| 一次工具调用 | 参数、审批等待者、执行结果 | S07 执行器和 S14 扩展 |

模型配置能写入会话，凭据由环境重新取得。工具声明能写入系统快照，执行函数由本次程序重新注册。**打开旧日志时要按本次权限重新选择工具。**

## 3. 从入口跟到第一个模型请求

[code.py](code.py) 公开了一个异步上下文管理器。下面保留对象关系，连接建立与清理见完整实现。

```python
manager = manager or workspace(args)
config = None if backend is not None else model_config(args, manager)
async with connection as provider:
    app = assemble(
        args,
        manager,
        wrap(provider) if wrap else provider,
        config,
        subscribe_console=args.interactive,
    )
    try:
        pi = compose(app)
        if on_bind:
            on_bind(pi)
        yield app
    finally:
        await app.close()
```

1. `workspace` 先选择会话。恢复文件可能带来不同的工作目录，所以要先知道目录，才能创建工具。
2. `model_config` 使用显式模型选择，缺省时尝试恢复日志中的服务和模型名。协议仍由本次配置决定，密钥从环境读取。
3. [assemble](../s12_skills/cli.py) 创建工作区工具、执行器、压缩预算、会话和事件订阅。此时还没有请求 LLM。
4. `compose` 装载资源、绑定策略、恢复扩展状态。离开 `async with` 时结束待审批请求、取消尚未完成的任务，最后关闭应用自己创建的客户端。

给 `backend` 传入测试提供方时，调用者保留对它的所有权。`wrap` 能观测模型请求，`on_bind` 能订阅已装配的扩展。下一章会同时用到它们。

## 4. 同一组工具为什么有三个集合

```python
install_skills(app)
pi = Extensions(app)
review(pi)
policies(pi)
load(pi, app.args.extension)
select_tools(pi, app.args.tools)
pi.bind()
```

假设安装后有 `read、write、edit、bash、search、outline、subagent` 七项。启动时加上 `--tools read,outline,write`，再进入计划模式。

| 层次 | 当前范围 | 谁能改变它 |
|---|---|---|
| 已注册 | 七项 | 资源装配和可信扩展 |
| 本次允许 | `read、outline、write` | 启动时的显式选择，形成 `pi.available` |
| 当前活动 | `read、outline` | 计划模式从允许集合中选择 |

退出计划模式只会恢复三项。如果再传 `--read-only`，写工具即使出现在声明中也会被执行器拒绝。`--tools` 限制顶层模型工具，允许运行 `subagent` 也就允许它用自己的只读工具获取资料。对不希望委派的任务，直接不选它。

```bash
uv run mini-pi --tools read,outline,write --plan --show-context --no-context-files
uv run mini-pi --tools read,outline,write --show-context --no-context-files
```

对照两次输出中的工具列表和系统指令。若只选择 `outline`，应用会移除依赖 `read` 的自动技能提示。用户显式展开技能仍是一次输入操作。

## 5. 四种前端如何共用两条返回路径

![四种前端共用一个 AgentSession，最终文本和事件各走一条路径，RPC 还要处理命令响应。](images/modes.svg)

| 前端 | 输入 | stdout | 何时结束 |
|---|---|---|---|
| Interactive · 默认 | 终端连续输入 | 状态、工具进度与增量文本 | `exit` 等待在途任务 |
| Print · `-p` 或 `--mode print` | 一个问题或管道文本 | 最终回答 | 请求返回后退出 |
| JSON · `--mode json` | 同 Print | 首行 `session`，随后每个事件一行 | 单次操作后退出 |
| RPC · `--mode rpc` | 持续读入 JSONL 命令 | 响应与事件交错，无会话头 | stdin 到达 EOF 后等待在途任务 |

[serve](code.py) 是阅读起点。终端复用 S12 的 `App.serve`。Print 等待 `answer = await app.agent.prompt(text)`。JSON 和 RPC 用 `app.agent.subscribe(lines.observe)` 接收同一条事件流，并在退出前退订。把 `print` 理解为消费返回值，把 `json` 理解为消费事件，就能解释为什么一个流式模型也能只输出最后一句。

### 一次请求的两条返回路径

```mermaid
flowchart TD
    A["终端或嵌入调用"] --> B["AgentSession"]
    B --> C["活动分支和系统补丁"]
    C --> D["上下文变换与协议适配"]
    D --> E["LLM"]
    E --> F{"完整助手消息"}
    F -->|有调用| G["参数检查、扩展和工具执行"]
    G --> H["提交回执到会话树"]
    H --> C
    F -->|无调用且无待办| I["返回最终回答"]
    E -.-> J["增量与生命周期事件"]
    G -.-> J
    J -.-> K["终端或观测者"]
```

增量文本先到终端，完整消息才进入提交路径。中途断流时，屏幕上可能出现过半句话，下一次打开日志未必有这半句话。工具还多一个边界，真实文件变化发生在回执提交之前。异常恢复不能靠重新执行全部工具完成。

### 事件流、磁盘记录和命令响应

[JsonLines.observe](events.py) 将 S04 的 `Event` 转成外部记录。`message_update` 只发这一个增量，`message_end` 给出完整消息。`turn_end.toolResults` 与 `agent_end.messages` 会再次引用已提交的消息。把四类记录都当成新消息追加，客户端就会重复显示回答、重复计算用量。用 `toolCallId` 关联同一轮的工具开始、执行结束与提交。

S09 的磁盘 JSONL 包含 `id` 和 `parentId`，可以重建分支。JSON 模式的同名 `session` 头后面跟着运行事件，可能包括未提交的增量。RPC 的 `response.id` 则属于客户端命令。**三者的文件分隔方式相同，记录语义各自独立。**

[output_stream](code.py) 先保存原始 stdout 的二进制流。机器模式关闭终端监听，并把普通 `print` 重定向到 stderr，包括扩展和 S16 的报告。编码器写 UTF-8 后补一个 LF 并刷新，读端使用二进制 `readline`。字符串中允许 U+2028 和 U+2029，`str.splitlines()` 会错误地把它们也切开。扩展若直接向文件描述符 1 写字节，仍能破坏协议，只应加载可信代码。

## 6. 在自己的程序中嵌入 Mini Pi

下面的完整示例可在项目根目录用 `uv run python` 执行，不需要密钥。`options` 解析当前进程参数，适合这个独立示例。宿主已有参数解析器时可以直接提供同形的配置对象。

```python
import asyncio
from mini_pi.ai import Text, ToolCall
from mini_pi.application import cli_options, create_mini_pi
from mini_pi.core.replay import Scripted
from mini_pi.session.manager import SessionManager
from mini_pi.skills import options
from mini_pi.workspace import new_workspace


async def example():
    args = options("检查示例", cli_options)
    args.no_context_files = True
    log = SessionManager(new_workspace())
    model = Scripted(
        [ToolCall("loc", "outline", {"path": "shipping.py"})],
        [Text("已获取函数位置。")],
    )
    async with create_mini_pi(args, backend=model, manager=log) as app:
        await app.agent.prompt("定位函数")
        assert model.requests[1][-1].call_id == "loc"
        assert "shipping_fee" in model.requests[1][-1].text


asyncio.run(example())
```

回放器只决定何时调用 `outline`，函数名称由 AST 解析器产生。直接调用 Agent 会跳过命令和输入钩子。要模拟机器前端，先用 `await prepare(app, text)`，返回 `None` 代表输入已被消费，其他结果再交给 Agent。需要隔离进程、让另一种语言驱动 Agent 时，继续看下面的 RPC。

### RPC 为什么需要后台任务

`stdin` 上每行是一个命令对象。`type` 必填，可选的字符串 `id` 由调用方分配。没有 JSON-RPC 2.0 的 `method` 和 `params` 包装。以下两行分属输入和输出。

```json
{"id":"p","type":"prompt","message":"检查运费函数"}
```

```json
{"id":"p","type":"response","command":"prompt","success":true,"data":{"disposition":"started"}}
```

```mermaid
flowchart TD
    A["prompt 进入预处理"] --> B{"命令或输入钩子消费了吗"}
    B -->|已消费| H["handled · 不会启动新运行"]
    B -->|未消费| C{"Agent 正在运行吗"}
    C -->|空闲| D["started · 创建后台任务"]
    C -->|忙且指定策略| Q["queued · 投递到 S06 队列"]
    C -->|忙且无策略| E["失败响应 · 当前任务继续"]
    D --> R["执行轮次与工具"]
    Q -.-> R
    R --> F["agent_end · 一次底层运行结束"]
    F --> G["agent_settled · 自动工作已结束"]
```

在 [Rpc.dispatch](rpc.py) 里，`asyncio.create_task` 让命令读取器可以继续工作。如果在读取器里直接等待完整回答，`abort` 只能在回答结束后才被读取。每条命令得到一次响应，运行事件属于会话，不能按命令 ID 过滤所有事件。

| 命令 | 处理规则 |
|---|---|
| `prompt` | 空闲时启动。运行中指定 `"streamingBehavior":"steer"` 或 `"followUp"`。扩展命令如 `/focus` 可直接返回 `handled` |
| `steer`、`follow_up` | 分别在轮次边界、任务自然停止时消费。空闲时可预先排队，等待下一次启动。扩展命令不能排队 |
| `get_state`、`clear_queue` | 查看 `isStreaming` 和 `pendingMessageCount`，或取回并清空还没投递的两条队列 |
| `abort` | 请求取消并等待收尾，不回滚文件。要丢弃尚未投递的输入可另发 `clear_queue` |
| `get_messages`、`get_session_stats` | 分别查看当前路径的应用消息和整棵树的累计统计 |

已经 `started` 后出现的后端错误由课程事件 `run_error` 表示，不会再发第二次命令响应。`agent_settled.aborted` 区分取消。`handled` 没有新的运行可等，`queued` 也不保证单独产生一次 `agent_settled`。完整双向示例见 [rpc_client.py](rpc_client.py)。

## 7. 从离线协议到真实会话

### A · 关闭应用后恢复

```bash
uv sync --locked
uv run mini-pi --demo
```

第一份应用保存审查重点，调用 `outline` 与 `read`。关闭后，第二份应用从 JSONL 重新装配，使用全新的回放器。检查 `恢复的回执 ID` 是否为 `locate`、`evidence`，`/focus` 是否还能读到“边界值”。这次回放在独立副本下留下可检查的日志。如果同时指定 `--no-session`，两次装配会复用同一个内存管理器，不写日志。

### B · 让真实模型完成一项任务

```bash
uv run mini-pi --prompt
uv run python s15_mini_pi/code.py --protocol messages --prompt
```

两个入口都会在新副本中运行内置案例。分别打开终端显示的目录，检查 `review.md` 是否存在、是否解释 100 元的实际运费，并对照写入后的最后一次读取。模型可能改变调用顺序。

### C · 对同一目录跨进程工作

```bash
uv run mini-pi --workspace examples/workspace --tools read,outline --prompt "用 outline 和 read 核对临界值。"
uv run mini-pi --workspace examples/workspace --tools read,outline --continue
```

第二条进入交互。用 `/tree` 查看节点，再问「上次读到哪个比较符？」。`--continue` 查找这个目录最近的会话，若需要复现实验中的精确路径，使用 `--session 文件路径`。输入 `exit` 退出。

### D · 对照同一任务的三种机器输出

```bash
uv run mini-pi --demo -p
uv run mini-pi --demo --mode json
uv run python -m s15_mini_pi.rpc_client
uv run pytest -q tests/test_modes.py
```

前两条使用相同的离线脚本，实际执行一次 `read`。第三条启动 `--demo --mode rpc` 子进程，先运行任务，收到 `agent_settled` 再取统计。预期看到 1 条用户消息、2 条助手消息、1 次调用和 1 条工具结果。`totalMessages` 还计入系统消息。离线提供方仅预置这一项任务，输入文字不会改变脚本。交互式 `--demo` 仍运行 A 的跨会话实验。

改用真实模型时去掉 `--demo`。下例只开放读取，使用环境中配置的服务，调用会产生用量。

```bash
uv run mini-pi --mode json --no-session --workspace examples/workspace --tools read --prompt "读 shipping.py，返回运费条件。"
uv run mini-pi --mode rpc --no-session --workspace examples/workspace --tools read
```

在第二个进程里逐行输入以下命令。先看 `get_state` 的会话 ID。第二行提交后可立即再次查询状态，等 `agent_settled` 出现后再输入第三行。结束时关闭 stdin。

```jsonl
{"id":"state","type":"get_state"}
{"id":"read","type":"prompt","message":"请用 read 查看 shipping.py。"}
{"id":"history","type":"get_messages"}
```

## 8. 故障属于哪个生命周期

| 现象 | 第一处检查 | 不能直接推断的事情 |
|---|---|---|
| 提示目录与预期不同 | `--session` 的文件头、`--workspace` 与启动方式 | 日志中的相对路径现在仍指向相同内容 |
| 恢复后没有看到旧工具 | 本次工具选择和当前计划阶段 | 曾经使用过的工具现在仍然获准 |
| 屏幕显示写入成功，随后进程中断 | 文件、调用 ID、JSONL 最后一个完整条目 | 缺回执意味着没有写入 |
| 直接输入问题就发出额外的模型请求 | 工具轮次、压缩、委派、队列 | 一个用户问题只需一次请求 |

教程保留受限文件名、写入预算和命令集合，适合以小目录为单位练习。`--read-only` 不会阻止内容发送给模型，也不禁止会话日志写入。需要内存会话时用 `--no-session`。

## 9. 对照 Pi 源码 · SDK 在哪里完成组合

在 [createAgentSession](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/sdk.ts#L182-L199) 中，调用者可以注入会话管理器。省略时 SDK 根据工作目录创建默认实例。

```typescript
const sessionManager = options.sessionManager ?? SessionManager.create(cwd, getDefaultSessionDir(cwd, agentDir));
```

向下读[创建 Agent](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/sdk.ts#L382-L407)和[创建 AgentSession](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/sdk.ts#L432-L449)。前者初始化模型、历史、消息转换和流式函数，后者获得 Agent、会话管理器、资源加载器与工具范围。下面保留关键依赖，省略其余参数。

```typescript
const session = new AgentSession({
    agent, sessionManager, resourceLoader, initialActiveToolNames, allowedToolNames
});
```

官方以组合方式把 Agent 交给 AgentSession。课程沿用 S09 的继承写法，在 `_emit` 上连接日志，并用独立的 `App` 装配外部资源。继承使教学代码较短，但读者需要同时理解基类和子类的提交顺序。若一个应用需要在运行中替换整个 Agent 对象，官方的组合方式更容易单独管理生命周期。

### 模式选择和运行完成由不同层决定

[main.ts](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/main.ts#L109-L125) 优先检查 RPC、JSON，接下来才看终端类型。以下是决定 Print 的分支。

```typescript
if (parsed.print || !stdinIsTTY || !stdoutIsTTY) {
    return "print";
}
```

Pi 会在重定向时自动选 Print。课程保留早期章节的默认交互和 `--prompt` 单次终端输出，脚本请显式加 `-p` 或 `--mode`。对照 [print-mode.ts](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/modes/print-mode.ts#L77-L144)，JSON 在绑定扩展前先写会话头并订阅，普通文本等待最终回答。课程在装配完成后才监听 Agent，启动钩子的通知不在流内。

[rpc-mode.ts](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/modes/rpc/rpc-mode.ts#L409-L449) 将回复放在预检回调中。下面摘取该回调中的一句。

```typescript
output(success(id, "prompt", { disposition }));
```

结合 [AgentSession.prompt](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L2228-L2350) 看，命令被消费、输入排队、任务启动是三个独立出口。Pi 还在[会话层](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L1150-L1177)发出 `agent_settled`。课程把 S11 的溢出重试和压缩放在一次底层运行内，因此 `willRetry` 为 `false`，等 `agent.prompt` 收尾后才发空闲事件。

> **实现范围**　这是固定版本[文本协议](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/docs/rpc.md)的八条命令子集。未复现图片、扩展 UI 往返、切换会话、完整重试与队列事件，也没有全部厂商增量字段、价格和耗时。课程用同步写入施加背压，客户端要持续读 stdout。JSON 和 RPC 会暴露消息及工具参数，不应直接作为脱敏日志。

## 10. 动手练习

用 `--tools read,outline` 运行 `--prompt`。为什么任务文本仍然要求生成报告，模型却无法写文件？若日志恰好来自曾经允许写入的进程，结果会改变吗？

<details>
<summary>按装配顺序检查</summary>

模型目标来自输入，执行能力来自本次注册表。历史里的系统补丁描述之前的工具，新请求会同步当前集合。即使模型提出 `write`，当前查表也会拒绝。可运行 `uv run pytest -q tests/test_mini_pi.py -k plan_branch` 验证。

</details>

## 11. 本章总结

装配层决定每个对象的来源、作用范围和释放时刻。下一章将给同一个应用增加两个观测位置，检查一条用户输入究竟触发了多少请求，以及哪些证据真正回到了模型。

[上一章 · 编写扩展](../s14_building_extensions/README.md)　·　[课程首页](../README.md)　·　[下一章 · 架构剖析](../s16_architecture/README.md)
