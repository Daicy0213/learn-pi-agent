# S08 · 上下文工程

[课程首页](../README.md)　/　[07 工具执行引擎](../s07_tool_execution/README.md)　/　**08 上下文工程**

**同一份运行历史，怎样为不同请求选出足够的证据，同时保留继续工作所需的原始信息？**

[事件与循环](code.py) · [消息类型](messages.py) · [请求构建](pipeline.py) · [系统消息](system.py) · [资源发现](resources.py) · [模板](templates.py) · [跨层测试](../tests/test_context_progression.py)

## 1. 一次运行为什么需要三种视图

Agent 的界面要立即显示进度，用户希望下次还能查到原始证据，LLM 却只有有限的上下文窗口。若共用一份不断改写的列表，刷新一次进度可能多出一条历史，给模型缩短一次工具结果也可能永久丢掉证据。

![运行中的草稿与工具进度、已提交的应用历史、当前模型请求，以及本地工具执行边界](images/pipeline.svg)

| 视图 | 生命周期 | 如何读取 | 能回答的问题 |
|---|---|---|---|
| 事件流 | 从 `agent_start` 到 `agent_end` | `agent.subscribe(observer)` | 现在正在生成什么，哪个工具刚完成？ |
| 应用历史 | 跨多次 `prompt`，S09 起可落盘 | `agent.history` | 用户说过什么，工具实际返回了什么，规则何时改变？ |
| 请求上下文 | 每次调用 LLM 重新构造 | 离线模型的 `requests[i]` | 这次让模型看到了什么？ |

**事件描述变化，应用消息保存事实，模型消息表达本次请求。** 从一份历史中选取并组织特定用途的视图，称为投影。同一次 `prompt` 可能触发多次模型请求，因此请求上下文的生命周期比一次运行还短。

### 从一次工具调用看提交时机

```mermaid
sequenceDiagram
    participant A as Agent 事件流
    participant V as 界面
    participant H as 已提交历史
    participant P as 下一次请求
    A->>V: message_update 文字或参数增量
    A->>H: message_end 助手提出调用 r
    A->>V: tool_execution_end 调用 r 执行完成
    Note over V,H: 此时已知执行结果，历史末尾仍是助手调用
    A->>H: message_end 工具回执 r
    A->>H: 下一轮规则发生变化才提交系统补丁
    H->>P: 取包含调用与回执的快照
```

S07 允许多个工具并发完成。若每次 `tool_execution_end` 就追加结果，完成顺序会改变历史顺序。本章的 [`ContextAgent._emit`](code.py) 暂存已完成结果，正常路径只在 `message_end` 调用 `_commit`。本教程先提交，再通知普通观察者，所以回调可以直接读取最新历史。Pi 的公共会话监听器与日志写入顺序见 [S09](../s09_session_persistence/README.md)。异常结束时，已提交的调用优先配回已知结果，其余标记为“结果未知”。S09 还要处理来不及收到 `agent_end` 的进程中断。

```python
def observe(event):
    if event.type in {"message_update", "tool_execution_end", "message_end"}:
        print(event.type, [m["role"] for m in agent.history])


agent.subscribe(observe)  # 在 await agent.prompt(...) 之前注册
```

这里有三种容易混淆的事件。S04 的 Provider 产生响应增量，Agent 把它们组织成带轮次和消息边界的事件。Pi 还向扩展暴露 `pi.events`，供扩展通过自定义频道通信。这个 EventBus 与 `Agent.subscribe` 各有用途。这里只用后者，扩展生命周期见 [S13](../s13_extension_system/README.md)。

## 2. 双层消息管道在哪里分界

`AgentMessage` 能表示应用自己的角色。`Message` 是模型层的通用消息，尚未编码成任何厂商的 HTTP 请求。以一条分支摘要为例，应用能根据 `branchSummary` 决定隐藏它。转换后它与用户输入都可能是 `UserMessage`，再去识别只能猜文字前缀。

```mermaid
flowchart TD
    H["已提交的 AgentMessage 数组"] --> T["transformContext · 变换独立副本"]
    T --> F["可选的强制系统指令"]
    F --> C["convertToLlm · 逐条映射为 Message"]
    C --> N["normalizeContext · 接纳单独提供的初始指令与工具"]
    N --> R{"resolveTranscript · 协议允许中途系统消息吗"}
    R -->|允许| K["保留原位补丁"]
    R -->|不允许| M["回放补丁，得到一份当前系统状态"]
    K --> P["Provider 编码"]
    M --> P
    P --> L["LLM"]
```

从 [`ContextAgent.stream`](code.py) 进入 [`prepare_request`](pipeline.py)，再读 [`convert_to_llm`](messages.py) 与 [`resolve_transcript`](system.py)。主路径只有三步。

```python
visible = await prepare_request(
    self._request_history(), self.transform, force=self.instructions.forced
)
request = resolve_transcript(visible)
async with aclosing(self.backend.stream(request.messages, request.tools)) as stream:
    async for item in stream:
        yield item
```

1. **在应用层选取。** `prepare_request` 深复制历史，把副本交给同步或异步 `transform`。可以在副本里缩短嵌套的工具结果，下一次仍能选回原文。
2. **在模型层表达。** `convert_to_llm` 按角色转换并检查工具配对，系统消息保留原位置。`normalize_context` 仅在另有独立的初始指令或工具时补一条头部消息。本章已经把它们记入历史，正常路径不会再补一次。
3. **在协议边界适配。** `resolve_transcript` 计算有效工具。课程的两个文本适配器都使用合并后的系统指令。`mid_system=True` 可单独观察保留补丁的中间结果，不会自动给后端增加新能力。

为复用 S05–S07 的循环，Python 用带 `role` 的 `TypedDict` 表示应用记录，用数据类表示模型消息。`state.messages` 仍服务于继续运行、队列和工具控制。**本章构造请求的依据是 `history`**，读者无需从循环视图猜测哪些系统补丁已经生效。

## 3. 系统指令是怎样组装的

系统指令有多个来源。给每部分一个名字，后面就能只记录发生变化的部分。

| 分节 | 来源 | 影响 |
|---|---|---|
| `preamble` | 内置定位或自定义基础指令 | 设定任务范围 |
| `tools`、`rules` | 当前工具的用途和使用规则 | 帮助模型选工具、理解限制 |
| `addendum` | 附加系统指令 | 补充本次要求 |
| `project_context` | 带路径标记的项目说明 | 传递目录特有约束，保留来源 |
| `model`、`cwd` | 当前配置和工作目录 | 交代执行环境 |

有三种常被混用的控制方式。`--system-prompt` 替换默认基础段，同时跳过默认工具说明和规则段，仍可带项目说明、附加段等。`--append-system-prompt` 只提供附加段。`--force-system-prompt` 在请求变换后强制使用指定的系统文本，工具声明依然由注册表提供。

**系统文本与调用权限是两条路径。** 描述里写明“更新前检查原文”可以改变模型的选择。参数能否通过校验、写入是否真的允许，最终由 S07 执行器判断。`--read-only` 在本教程里拦截写工具，模型仍能看到它们的声明。

![系统指令、应用消息和工具注册表各自提供哪些信息](images/context.svg)

## 4. 项目说明和 Prompt 模板从哪里来

把工作目录设为某个子项目后，Pi 先读取全局目录，再按文件系统根目录到当前目录的顺序组装说明。每层按以下优先级选一个可读文件。

1. `AGENTS.override.md`
2. `AGENTS.md`、`AGENTS.MD`
3. `CLAUDE.md`、`CLAUDE.MD`

`override` 只影响**同一目录内**的选择。不同层的说明共同出现，冲突文本不会自动按键覆盖。真实路径相同的文件去重。嵌套 Git worktree 中，若当前工作树根有同名说明，还需避免把主仓库的同名副本再注入一次。

例如，顶层 `AGENTS.md` 写“引用原始证据”，子目录 `AGENTS.override.md` 写“列出临界值”。对 `shipping.py` 的回答就应同时给出表达式 `subtotal > 100` 和数值 `100`。只读取子目录会丢失第一项要求。

> **先检查指令来源。** 默认全局目录是本项目的 `.work/agent/`，可用 `--agent-dir` 更改。祖先目录可能在工作区之外。`--no-context-files` 禁用上面这类说明文件。另有 `SYSTEM.md` 和 `APPEND_SYSTEM.md` 两个独立来源，默认查全局目录，`--trust-project` 才允许各自优先取工作目录的 `.pi/` 文件。命令行显式指定的文本优先。

### 模板改变用户输入，项目说明改变系统分节

[`templates.py`](templates.py) 读取全局 `<agent-dir>/prompts/*.md` 和受信任的 `<cwd>/.pi/prompts/*.md`，然后加载 `--prompt-template` 指定的文件或目录。目录只查直接子文件，同名保留先发现者并警告。`--no-prompt-templates` 关闭默认目录，仍可显式指定路径。显式路径相对于工作目录解析，请先审阅文件。

打开 [`review.md`](examples/review.md)。文件名决定命令 `/review`，头部的 `description` 与 `argument-hint` 供 `/prompts` 展示。实际参与替换的是正文。

```markdown
请用 read 阅读 ${1:-shipping.py}，重点检查${2:-边界条件}。引用一行源码作为依据，不修改文件。
```

| 输入或占位符 | 结果 |
|---|---|
| `/review` | 使用两个默认值，检查 `shipping.py` 的边界条件 |
| `/review "orders v2.py" 免运费` | 引号中的文件名占一个参数，第二项为“免运费” |
| `$1`、`$@`、`$ARGUMENTS` | 第一个参数、全部参数、全部参数 |
| `${@:2:2}` | 从第 2 个参数起，最多取 2 项 |

替换只扫描一次模板正文。参数值中出现 `$1` 会按字面保留。交互时由用户输入的 `/reset` 是控制命令，模板正文展开成 `/reset` 则作为文本提交。展开后的用户消息进入事件流，S09 保存这次实际发送的任务文本。与 [S12 的 Skills](../s12_skills/README.md) 相比，模板在输入时直接展开，Skill 还允许模型先看到描述，再自行读取正文。

## 5. 一条记录消失了，意味着什么

```python
from s08_context_engineering.messages import convert_to_llm

records = [
    {"role": "custom", "display": False, "content": "测试只用临时目录"},
    {"role": "bashExecution", "command": "pwd", "output": "/tmp", "excludeFromContext": True},
]
print(convert_to_llm(records))
# [UserMessage(text='测试只用临时目录')]
```

`display` 控制界面展示。`excludeFromContext` 控制命令记录是否送入上下文。把终端里看不见的内容视为私密数据会造成误判。这里的 `bashExecution` 指应用记录的命令，S02 的 `bash` 工具调用仍以 `toolCall` 和 `toolResult` 配对出现。

筛选还有一个约束。假设助手同时发出调用 `a` 和 `b`，只删除 `a` 的结果会让请求留下一个缺口。教程在协议转换前拒绝这样的输入。若要缩短结果，可以改写结果的文本，保留 `toolCallId`、错误状态和必要证据。

## 6. SystemMessage 如何表达持续变化的系统状态

S03 只需要一段系统文本。长会话还会遇到工具更新、项目规则改变、临时附加要求被撤销。Pi 将这些变化放进消息序列，`SystemMessage` 属于 `Message`，并通过应用管道保留。它可以只含一项变更。`timestamp` 记录时间，**回放按消息出现顺序进行**。

| 字段 | 本次回放的动作 | 省略时 |
|---|---|---|
| `content` | 非空正文按顺序追加，各段之间空一行 | 不追加 |
| `sections` | 按名字更新，`null` 删除该分节 | 其他分节保留 |
| `toolsRemoved` | 先按名称移除声明 | 保持 |
| `toolsAdded` | 再按名称新增或替换声明 | 保持 |

试着在 `uv run python` 中回放两条系统消息，中间夹着用户问题。

```python
from s08_context_engineering.messages import convert_to_llm
from s08_context_engineering.system import resolve_transcript, system_state

rows = [
    {
        "role": "system",
        "content": "甲",
        "sections": {"rules": "旧", "note": "提醒"},
        "toolsAdded": [{"name": "read", "description": "分页读取", "parameters": {}}],
    },
    {"role": "user", "content": "检查边界"},
    {
        "role": "system",
        "content": "乙",
        "sections": {"rules": "新", "note": None},
        "toolsRemoved": [{"name": "read"}],
    },
]
visible = convert_to_llm(rows)
assert len(visible) == 3
assert system_state(rows)["sections"] == {"rules": "新"}
assert resolve_transcript(visible, mid_system=True).messages == visible
request = resolve_transcript(visible)
assert request.messages[0].text == "甲\n\n乙\n\n新"
assert len(request.messages) == 2 and request.tools == []
```

**为什么把易变的基础指令放进 `preamble`？** 如果把“新规则”直接写入正文，旧规则仍在，两者可能冲突。分节可以显式替换或删除。`ContextAgent._sync_system` 在每轮开始时，用 `system_state(history)` 重建旧状态，再与 `Prompt.state(specs)` 比较。首轮记录快照，后续 `system_patch` 只发差异，没有变化就不发消息。`--force-system-prompt` 最后作用于请求副本，保留有效工具，下一次恢复会话时仍能读到原规则。

以 S07 的 [`search`](../s07_tool_execution/workspace_tools.py) 为例，系统中的自然语言说明帮助模型理解预览限制，结构化声明给出参数类型。真正的执行函数留在本地。即使历史里声明了一个新工具，也不能凭空获得它的执行权限。

## 7. 离线实验 · 观察最后一次请求

```bash
uv run python s08_context_engineering/code.py --demo --events
uv run python s08_context_engineering/code.py --show-context --workspace examples/workspace
uv run python s08_context_engineering/code.py --show-context --force-system-prompt "只分析证据"
```

第一条命令在独立副本写入项目说明，展开 `/review`，用离线模型触发真实 `read`。事件订阅者在工具完成时修改附加指令。比较同一次运行中的四个观察点。

| 观察位置 | 预期 |
|---|---|
| `message_update` | 可见输出增量，历史还没有这条最终答案 |
| 历史第一条 | `custom` 临时备注仍在，只有本次变换剔除了它 |
| 第二轮转换后 | `SystemMessage`、`UserMessage`、`AssistantMessage`、`ToolResult`、`SystemMessage` |
| 第二轮实际请求 | 仅剩一个头部 `SystemMessage`，包含新规则，仍有调用和结果，`请求含临时备注 False` |

第二轮的最后一条系统消息正是新补丁。删掉 [演示](code.py) 里对 `instructions.sections["addendum"]` 的赋值再运行，第二条系统消息应消失。后两条命令只做预览，无需密钥。未指定 `--model` 时预览用 `LLM` 代称。

## 8. 真实模型 · 改变一条约束

```bash
uv run python s08_context_engineering/code.py --prompt --read-only
uv run python s08_context_engineering/code.py --append-system-prompt "回答分成证据和结论两段" --prompt
uv run python s08_context_engineering/code.py --workspace examples/workspace --prompt-template ../../s08_context_engineering/examples/review.md --read-only --prompt '/review shipping.py "免运费条件"'
uv run python s08_context_engineering/code.py --workspace examples/workspace --protocol messages --read-only --prompt-template ../../s08_context_engineering/examples
```

最后一条进入交互。先用 `/prompts` 检查模板来源，再输入 `/review`，追问“为什么 100 元还要收运费？”再输入 `exit`。默认使用环境中的 DeepSeek 配置。Chat 适配器把系统指令放进消息数组，Messages 适配器提取为顶层 `system`。比较请求结构比比较措辞更可靠。

## 9. 深入 Pi 源码 · 沿一次请求追踪消息

### Agent 事件与 EventBus 有什么区别

[`agent-loop.ts`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L201-L211) 对准备好的消息和队列输入逐一发出下面这对事件，再进入 `prepareRequest`。

```typescript
await emit({ type: "message_start", message });
await emit({ type: "message_end", message });
```

这里的类型、顺序和消息边界由循环定义。对照 [`EventBus` 接口](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/event-bus.ts)与[扩展 API 的 `events` 字段](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/types.ts)，扩展可以自己决定频道和载荷。比如扩展 A 用 `pi.events.emit("review:ready", { files: 2 })`，扩展 B 用 `pi.events.on("review:ready", handler)` 接收。这个通知不会自动成为应用消息，也不会自动进入模型上下文。本章只讲两者的边界，完整的 Python 示例在 [S13 的 EventBus](../s13_extension_system/events.py)。

### 谁决定这次请求读取哪份历史

[`AgentSession.prepareRequest` 的装配](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L876-L895)将两种来源并列放进上下文。以下为对象中的字段节选。

```typescript
messages: projection.messages,
tools: this.agent.state.tools.slice(),
```

`projection.messages` 携带声明和对话，`state.tools` 保存可执行实现。即使界面刚显示了输出，下一次请求仍要按当前路径重新构造。S08 的 `_request_history` 提供内存快照，S09 覆盖该方法读取日志投影。两章共享同一条后续管道。

再看 [`declareToolChanges`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L310-L345)。Pi 把待提交消息里最后一个系统补丁的工具字段暂时拿掉，用其余记录回放已声明集合，再与本地可执行集合比较。若已有待提交的系统消息，差异附在上面。若只有工具变化，就在本轮普通输入前插入系统消息。

本章的用户队列只携带文本，每轮由 `_sync_system` 生成至多一条系统补丁，分节和工具差异可一次算完。已经声明 `read` 的会话换到空注册表后，下一条系统补丁包含 `toolsRemoved: [{"name": "read"}]`。后续工具集合不变，就不会反复写同一条删除记录。S07 的 `--read-only` 保留工具声明，执行时拦截，两种行为可分别验证。

### 为什么转换之后还要规范化

[`agent-loop.ts`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L369-L385) 先运行 `transformContext`，再调用 `convertToLlm`，随后才规范化。对照以下节选，可以看到两个函数处理的元素类型在何处发生变化。

```typescript
if (config.transformContext) {
    messages = await config.transformContext(messages, signal);
}
const llmMessages = await config.convertToLlm(messages);
const llmContext = normalizeContext({ messages: llmMessages });
```

[`normalizeContext`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/ai/src/utils/transcript.ts#L30-L34) 中的关键选择如下。

```typescript
const messages = initialMessage ? [initialMessage, ...context.messages] : context.messages;
```

这一步只处理额外的头部输入。联系 [`SystemMessage` 定义](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/ai/src/types.ts#L562-L578) 和 [`resolveTranscript`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/ai/src/utils/transcript.ts#L105-L120)，是否折叠中途补丁取决于协议能力。若在 `convertToLlm` 提前合并，支持中途更新的后端也拿不到变化发生的位置了。

[回放实现](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/ai/src/utils/transcript.ts#L58-L96) 用数组收集正文，用 Map 保存分节和工具。同一条补丁若先删除 `read` 再添加新版声明，最终仍有一个新版 `read`。顺序反过来就会失去该工具。[跨层测试](../tests/test_context_progression.py) 同时检查此顺序和强制指令保留工具的行为。

### 资源加载和角色转换怎样配合

[`prompt-templates.ts`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/prompt-templates.ts#L24-L121) 先解析引号再单次替换，避免把用户参数重新当成模板。[输入处理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L2303-L2307) 先展开 Skill 命令，再展开模板。这也解释了 S12 为何复用本章的输入步骤。

[`resource-loader.ts` 的目录查找](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/resource-loader.ts#L214-L230)与[跨目录组装](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/resource-loader.ts#L262-L309)分开完成。前者找到一个文件即返回，后者向上走并把已找到的记录放到数组前面。

```typescript
ancestorContextFiles.unshift(contextFile);
```

因此发现顺序与最终注入顺序相反。Python 用 `reversed(cwd.parents)` 正向装配，先插入全局说明，再走到当前目录。[系统文件的信任判断](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/resource-loader.ts#L1259-L1284)位于另一组函数，不能拿这个判断推断普通 `AGENTS.md` 也被禁用。

再看 [`messages.ts` 的转换分支](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/messages.ts#L157-L197)。

```typescript
if (m.excludeFromContext) {
    return undefined;
}
```

这段判断只出现在命令记录分支。Pi 对 `user`、`assistant` 和 `toolResult` 直接透传。Python 需要还原 S03 的数据类，转换时额外跳过失败或取消的助手消息，并拒绝无法无损复原的内容块。`custom`、`branchSummary`、`compactionSummary` 分别转成用户内容。Pi 和本章都在此处保留 `system` 消息。[`agent-session.ts`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L1932-L1945) 还会在原变换之后处理强制系统指令，避免后续合并重新带回旧分节。

[Pi 的系统指令构建器](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/system-prompt.ts#L146-L196)分别接受工具短描述、规则和隐藏声明。这里使用已有注册表中的描述和一组内置规则，保留分节与补丁机制，范围限于已实现的文本工具。没有移植扩展加载、隐藏工具和多模态内容块。

## 10. 动手练习

让 `transform` 只把工具结果中超过 200 字符的部分改成“省略”，不要删除整个结果。如何验证原始历史仍在？

<details>
<summary>展开检查方法</summary>

在副本里定位 `role == "toolResult"` 的记录，仅替换 `content` 文本块。按 `toolCallId` 与 `call_id` 关联 `agent.history` 和 `model.requests[-1]`，比较同一个工具结果的长度。再删除整条结果，确认 [配对测试](../tests/test_context.py) 报错。长度限制仍需保留分页线索，避免丢失下一次读取所需的 `offset`。

</details>

## 11. 小结

应用层负责记住一条消息为什么出现，转换层决定这次请求应如何表达它。现在关闭进程，变换策略还在代码里，消息却随内存消失了。下一章把已经提交的事实保存下来。

[上一章 · 工具执行引擎](../s07_tool_execution/README.md)　·　[下一章 · 会话持久化](../s09_session_persistence/README.md)
