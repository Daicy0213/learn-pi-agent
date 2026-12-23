# S15 · 组装 Mini Pi

[课程首页](../README.md)　/　第五阶段 · 完整系统与架构设计　/　**S15**

> **如何将一个可复用的 Agent 核心组合成可交互、可恢复、可测试的编程助手？**

[装配入口](code.py) · [终端与资源](../s12_skills/cli.py) · [会话运行时](../s11_context_compaction/code.py) · [端到端测试](../tests/test_mini_pi.py)

## 1. 组装一个系统时先决定谁拥有状态

一个能运行的循环只需要模型、工具和历史。真正长期使用时，终端可能关闭，模型客户端可能需要替换，同一会话可能切到另一条分支。到底哪些对象应当重新创建，哪些信息需要沿用？

本章将对象放到各自的生命周期里。任务结束，可以继续复用会话。进程结束，连接和订阅随之释放。下一次启动，根据日志恢复已提交的消息和扩展状态，重新创建能够操作当前环境的对象。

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
    app = assemble(args, manager, wrap(provider) if wrap else provider, config)
    compose(app)
    yield app
```

1. `workspace` 先选择会话。恢复文件可能带来不同的工作目录，所以要先知道目录，才能创建工具。
2. `model_config` 使用显式模型选择，缺省时尝试恢复日志中的服务和模型名。协议仍由本次配置决定，密钥从环境读取。
3. [assemble](../s12_skills/cli.py) 创建工作区工具、执行器、压缩预算、会话和事件订阅。此时还没有请求 LLM。
4. `compose` 装载资源、绑定策略、恢复扩展状态。离开 `async with` 时结束待审批请求、取消尚未完成的任务，最后关闭应用自己创建的客户端。

给 `backend` 传入测试提供方时，调用者保留对它的所有权。额外的 `wrap` 可以观测模型请求，下一章会真正用到它。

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

## 5. 一次请求的两条返回路径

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

回放器只决定何时调用 `outline`，函数名称由 AST 解析器产生。若要测试显式技能输入，调用 `await app.agent.prompt(app.expand(text))`。直接传给 Agent 的文本已经处在命令行展开之后的层次。

## 7. 三组可重复的端到端实验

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

## 10. 动手练习

用 `--tools read,outline` 运行 `--prompt`。为什么任务文本仍然要求生成报告，模型却无法写文件？若日志恰好来自曾经允许写入的进程，结果会改变吗？

<details>
<summary>按装配顺序检查</summary>

模型目标来自输入，执行能力来自本次注册表。历史里的系统补丁描述之前的工具，新请求会同步当前集合。即使模型提出 `write`，当前查表也会拒绝。可运行 `uv run pytest -q tests/test_mini_pi.py -k plan_branch` 验证。

</details>

## 11. 本章总结

装配层决定每个对象的来源、作用范围和释放时刻。下一章将给同一个应用增加两个观测位置，检查一条用户输入究竟触发了多少请求，以及哪些证据真正回到了模型。

[上一章 · 编写扩展](../s14_building_extensions/README.md)　·　[课程首页](../README.md)　·　[下一章 · 架构剖析](../s16_architecture/README.md)
