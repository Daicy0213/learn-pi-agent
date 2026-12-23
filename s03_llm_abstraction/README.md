# S03 · 模型抽象与消息协议

[课程首页](../README.md)　/　[01 循环](../s01_agent_loop/README.md)　/　[02 工具](../s02_tool_use/README.md)　/　**03 模型抽象**

> **同一个 Agent Loop 能否在不同 LLM 服务之间切换，同时保持工具调用与结果的含义不变？**

[Provider、循环与装配](code.py) · [内部消息](model.py) · [Chat](chat.py) · [Messages](messages.py) · [离线回放](replay.py)

## 1. 当模型接口改变时，哪些代码需要跟着变

前两章默认使用 [S01 的 `chat_loop`](../s01_agent_loop/code.py)。把它和本章的 [`agent_loop`](code.py) 并排看，先忽略打印和错误处理。

```diff
- response = client.chat.completions.create(model=config.model, messages=messages, tools=tools)
- assistant, calls = unpack(response)
- messages.append(assistant)
+ reply = provider.complete(messages, specs)
+ messages.append(reply)
+ calls = reply.tool_calls
```

以前循环知道 SDK 的请求方法，历史是带 `role` 的字典，回执使用 `tool_call_id`。如果现在改用另一种接口，直接把请求方法换掉够吗？

同样是「读取两个文件」，一种 API 用一个数组描述多个函数调用，参数存成 JSON 字符串。另一种 API 允许在文本之间插入调用块，参数已经是对象。它们对工具结果该放在哪条消息里也有不同要求。

如果循环自己访问 `call.function.arguments`，每接入一个协议都可能改动调度逻辑。要让模型接口独立演化，先找出循环真正需要的信息。

- 哪些内容是回答文本？
- 需要执行哪些调用，调用名、ID 和参数是什么？
- 工具完成后，结果属于哪次调用，是否失败？

只要这些语义稳定，模型协议的字段变化就可以留在循环之外。

## 2. 服务、协议和适配器

![Agent Loop 只依赖 Provider 接口。Chat Completions 与 Messages 分别连接模型服务，Replay 在本地提供固定决策。](images/adapter.svg)

图中实线表示调用或数据交换，虚线表示实现同一个接口。可以按下表区分三种替换。

| 改变 | 例子 | 应该动哪一层 |
|---|---|---|
| 同一协议，换服务 | 两个都接受 Chat Completions 的服务 | 模型、地址、凭据及服务特有选项 |
| 同一服务，换协议 | 从 Chat Completions 换成 Messages | 请求编码、响应解码、协议客户端 |
| 整个模型替换成本地脚本 | 用回放器重现一次读取 | 实现同一个 `Provider` 接口 |

**模型服务**决定请求发给谁。**API 协议**规定怎样表达调用和返回结果。**适配器**在内部对象与协议格式之间做转换。本教程的 `Provider` 是循环看到的 Python 接口。命令行的 `--provider` 选择服务配置，两者通过 [open_provider()](code.py) 连接。

## 3. 定义足够小的接口

[code.py](code.py) 使用 Python 的 `Protocol` 描述约定。

```python
class Provider(Protocol):
    def complete(self, messages: list[Message], tools: list[ToolSpec]) -> AssistantMessage: ...
```

参数 `tools` 只含可序列化的声明。它不包含 `Tool.execute`，模型适配器也不需要知道文件目录、修改策略和权限检查。返回类型始终是一条完整的助手消息。

`Protocol` 允许具备兼容方法的类直接使用这份接口，无需继承共同的基类。类型提示描述调用约定，外部数据仍需在解码时检查。[checked_message()](model.py) 会拒绝空回复、重复 ID 和非对象参数。

### 接口怎样接回真实请求

从 `main` 跟到 `open_provider`。它处理会话级的事情，包括选客户端、传递密钥、设置超时和关闭连接。下面是实际装配逻辑的节选，`options` 包含地址、超时和重试配置。

```python
if config.protocol == "chat":
    with openai.OpenAI(api_key=config.api_key, **options) as client:
        yield ChatCompletions(client, config.model, disable_thinking=deepseek)
else:
    auth = {"auth_token" if deepseek else "api_key": config.api_key}
    with anthropic.Anthropic(**auth, **options) as client:
        yield Messages(client, config.model, disable_thinking=deepseek)
```

`open_provider` 用 `@contextmanager` 管理客户端生命周期。同一会话的多轮请求共用一个客户端。退出 `with` 时释放连接，即使工具调用或协议解码抛出异常也一样。S01 和 S02 的可选 `--protocol messages` 路径到这里就可以完全读懂了。

两个适配器都实现 `complete`。`ChatCompletions` 把工具声明放入 `function`，`Messages` 把参数约束放入 `input_schema`。两者都要把响应变成同一个 `AssistantMessage`，下一步由循环调用 S02 的 `dispatch`。

## 4. 一条消息为什么要有多个内容块

下面两件事可以同时出现。助手告诉用户「我先确认实现」，同时要求调用 `read`。如果把回复定义成「字符串或工具调用」的二选一类型，就必须丢掉一部分信息。

```python
reply = AssistantMessage(
    (
        Text("我先确认实现。"),
        ToolCall("r1", "read", {"path": "main.py"}),
    )
)
```

这是一条助手消息，其中有两个**内容块**。循环从中筛出所有 `ToolCall`。只要存在调用，本轮就进入工具执行阶段。文本块仍留在历史里，下一轮可以一起发送。

| 类型 | 字段 | 在本章中的用途 |
|---|---|---|
| `UserMessage` | `text` | 表达用户任务 |
| `AssistantMessage` | `content` | 保存一轮回复中的多个内容块 |
| `Text` | `text` | 保存一段助手文本 |
| `ToolCall` | `id, name, arguments` | 表达一个待执行的调用 |
| `ToolResult` | `call_id, text, is_error` | 保存一次执行的结果和成功状态 |

`ToolCall` 嵌在助手消息里。`ToolResult` 是独立消息，因为它是在助手回复结束后由运行环境产生的。调用与结果共享一个 ID，即使两次调用的工具名都叫 `read` 也能配对。

### 用同一份历史检查两个编码器

在项目根目录运行 `uv run python`，输入以下代码。这次实验不会访问网络。

```python
from s03_llm_abstraction import chat, messages
from s03_llm_abstraction.model import AssistantMessage, ToolCall, ToolResult, UserMessage

history = [
    UserMessage("检查两个文件"),
    AssistantMessage(
        (
            ToolCall("a", "read", {"path": "main.py"}),
            ToolCall("b", "read", {"path": "test.py"}),
        )
    ),
    ToolResult("a", "第一份正文"),
    ToolResult("b", "文件不存在", is_error=True),
]
wire_chat = [chat.encode(m) for m in history]
wire_messages = messages.encode(history)
assert len(wire_chat) == 4
assert len(wire_messages) == 3
assert wire_chat[-1]["tool_call_id"] == wire_messages[-1]["content"][1]["tool_use_id"]
print(wire_chat[-1])
print(wire_messages[-1])
```

两份请求的长度不同，但最后一条回执都指向 `b`。下一节逐项对照转换结果。这里的 `messages` 是协议模块名，`history` 才是本次实验的消息列表。

## 5. 同一批工具调用，怎样通过两种协议表达

假设模型要求读取 `a.txt` 和 `b.txt`。第一个文件存在，第二个不存在。给这两次调用分配 ID `a` 和 `b`。下面四个对象是两种适配器共同看到的内部历史。

```python
history = [
    UserMessage("读取两个文件"),
    AssistantMessage(
        (
            Text("我来检查。"),
            ToolCall("a", "read", {"path": "a.txt"}),
            ToolCall("b", "read", {"path": "b.txt"}),
        )
    ),
    ToolResult("a", "hello"),
    ToolResult("b", "文件不存在", is_error=True),
]
```

下图只展开最后两条工具结果。沿着 `b` 追踪失败信息。外层消息数量从两条变成一条，调用与结果的配对仍然完整。

```mermaid
flowchart TB
    H["内部历史 · 两个 ToolResult"] --> C["Chat Completions"]
    H --> M["Messages"]
    C --> A["tool 消息 a · hello"]
    C --> B["tool 消息 b · 带错误前缀"]
    M --> U["同一条 user 消息"]
    U --> X["tool_result 块 a · hello"]
    U --> Y["tool_result 块 b · is_error 为真"]
```

### 5.1 参数在哪一层解析

| 语义 | Chat Completions | Messages |
|---|---|---|
| 声明参数结构 | `function.parameters` | `input_schema` |
| 从回复中取得调用 | `message.tool_calls` | `content` 中的 `tool_use` 块 |
| 参数 | `function.arguments` 是 JSON 字符串 | `input` 是对象 |
| 配对结果 | `tool_call_id` | `tool_use_id` |
| 失败 | 教学版在结果文本中加错误前缀 | `tool_result.is_error` |

[Chat Completions 适配器](chat.py) 解码时要先处理一层 JSON。

```python
arguments = json.loads(call.function.arguments)
blocks.append(ToolCall(call.id, call.function.name, arguments))
```

[Messages 适配器](messages.py) 则直接读取块中的对象。

```python
blocks.append(ToolCall(block.id, block.name, block.input))
```

循环拿到的都是 `ToolCall`。如果在分发器里才调用 `json.loads`，第二种协议就会对已解码的字典重复解析。把这项工作留在适配器里，还能先解码整批响应，再执行任何具有副作用的操作。

现在给读取请求加上 `offset=101` 和 `limit=50`。在 Chat Completions 中，整个 `arguments` 是 JSON 字符串，解码后的两个字段必须是整数。在 Messages 中，`input` 对象直接包含两个整数。以下两条路径最终交给同一个分发器。

```python
chat_args = '{"path":"main.py","offset":101,"limit":50}'
messages_input = {"path": "main.py", "offset": 101, "limit": 50}
assert json.loads(chat_args) == messages_input
```

即便传输层的 JSON 完全合法，`"limit": "50"` 仍会在本地工具校验时被拒绝。[两种协议的在线测试](../tests/test_streaming_live.py) 还检查了模型收到的结果中没有夹带前后两行。

### 5.2 结果需要多少条消息

[Chat Completions](https://api-docs.deepseek.com/zh-cn/guides/tool_calls/) 用独立的工具消息回传结果。只看刚才历史末尾两项，发送时会得到以下结构。

```json
[
  {"role": "tool", "tool_call_id": "a", "content": "hello"},
  {"role": "tool", "tool_call_id": "b", "content": "错误：文件不存在"}
]
```

[Messages](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls) 使用 `user` 消息里的结果块。这里的 `user` 表示协议传入侧，真正的操作者仍然是本地工具。课程把同批结果放进同一条消息。

```json
[
  {
    "role": "user",
    "content": [
      {"type": "tool_result", "tool_use_id": "a", "content": "hello", "is_error": false},
      {"type": "tool_result", "tool_use_id": "b", "content": "文件不存在", "is_error": true}
    ]
  }
]
```

这解释了两段看似不对称的 Python 代码。Chat 适配器可以逐条调用 `encode(message)`，Messages 适配器需要 `encode(messages)` 查看相邻消息，才能把多个结果归到同一组。**内部有四条消息，编码后的请求可以有四条，也可以有三条。调用数量和关联关系不应改变。**

<details>
<summary>为什么不能假设这两种表示可以无损往返？</summary>

内部可以按顺序保存「文字 A、调用、文字 B」。Messages 可以保持这组内容块的交错顺序。当前 Chat 适配器会合并文本为「AB」，把调用单独放入数组。原先交错的位置无法恢复。

类似地，错误前缀不能完整代替布尔型 `is_error`。本章只要求本地保留错误状态、模型能收到错误反馈。如果产品还依赖原始签名、图像、思考字段或逐块回显，就需要扩大协议并增加相应测试。

</details>

## 6. 在哪里发现错误，就在哪里决定能否继续

| 情况 | 发现位置 | 本章的处理 |
|---|---|---|
| 输出被截断或调用 ID 重复 | 适配器及共用响应检查 | 执行前拒绝整批，避免部分写入 |
| 参数字符串是损坏的 JSON | Chat 解码器 | 不能构造内部消息，停止当前任务 |
| 参数对象缺少 `path` | 工具分发器 | 生成失败的 `ToolResult`，模型仍能修正 |
| 工具找不到文件 | 文件工具 | 将失败原因交给下一轮 |
| 服务拒绝请求、连接超时 | 客户端与命令行入口 | 报告失败，隐藏原始请求和凭据信息 |

要区分「调用本身无法还原」与「一个合法调用在环境中失败」。前者可能连 ID 都无法可靠取得，后者可以正常配对并形成反馈。

> [!NOTE]
> 本章处理文本和客户端工具调用，使用 DeepSeek 时显式关闭思考模式。思考模式下需要保留额外的历史内容，见 [DeepSeek 思考模式说明](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)。这项服务特有选项不应被复制到其他厂商的请求中。

## 7. 三个实验 · 分别改变一个条件

### 实验 A · 用同一个模型检查两种协议

[DeepSeek 同时支持 Messages 接口](https://api-docs.deepseek.com/zh-cn/guides/anthropic_api/)，因此只用一份 `DEEPSEEK_API_KEY` 就能比较协议。完成[配置](../README.md#快速开始)后运行。

```bash
uv run python s03_llm_abstraction/code.py --provider deepseek --protocol chat --prompt
uv run python s03_llm_abstraction/code.py --provider deepseek --protocol messages --prompt
```

每次会获得一个新副本。默认任务要求读取未修改的运费函数，写出 `report.md` 后重新读取。对照两份报告，检查它们是否都能解释以下差异。

| 金额 | 按规则应收 | 原代码实收 | 揭示边界错误 |
|---:|---:|---:|---|
| 99 元 | 8 元 | 8 元 | 否 |
| **100 元** | **0 元** | **8 元** | **是** |
| 101 元 | 0 元 | 0 元 | 否 |

[TraceProvider](code.py) 包装了选定的提供方。它显示内部消息数量、工具数量和返回的内容块类型。如果前三轮各调用一次工具，请求时的内部历史长度依次为 `1、3、5、7`。每次都多一条助手消息和一条结果。两种协议的操作顺序可能不同，验收时看报告和证据，无需逐字匹配。

### 实验 B · 换掉整个模型

```bash
uv run python s03_llm_abstraction/code.py --demo
# 原来的模块入口仍可用
uv run python -m s03_llm_abstraction.replay
uv run pytest -q tests/test_lessons.py -k s03
uv run pytest -q tests/test_providers.py
```

[章节入口](code.py) 将本地 [Replay](replay.py) 传给同一个 `trace_loop`。第一次返回固定的读取请求，第二次检查真实工具结果里有没有 `subtotal > 100`。初始文件应得到 `True`。这个回放器只请求一页，若结果带有自动截断提示且本页没有匹配，就会说明尚未检查后续内容。测试把条件改成 `>=`，同一个回放器应得到 `False`。

这种实验能检查执行链和信息传递，却不能衡量模型的判断质量。因此还需要实际模型测试。

### 实验 C · 在一段对话里检查历史

```bash
uv run python s03_llm_abstraction/code.py
```

这条命令使用当前目录。请在可写的练习目录操作，也可以通过 `--workspace` 指定一个已有目录。先输入「请把两个单词写入 words.txt」，再问「读取刚才的文件，把两个单词倒过来告诉我」。观察第二次提问时的消息数量。它会从已完成任务的历史继续，`TraceProvider` 无需自己存储历史。

## 8. 抽象的收益与成本

S01 的循环直接读取 Chat 响应。到了 S03，排查一条缺失的工具结果需要检查循环、内部表示和请求编码。为这份额外的阅读成本，我们换来了可单独验证的边界。

| 变化 | 首先检查 | 可以保留 |
|---|---|---|
| 切换同一服务的模型 | [配置解析](../src/mini_pi/config.py) | 工具和循环 |
| 新增一个兼容服务 | [服务配置](../src/mini_pi/config.py) 与 [装配代码](code.py) | 现有协议转换 |
| 引入一种全新的调用格式 | [Chat](chat.py) 与 [Messages](messages.py) 的适配器 | 内部语义相同时可复用整个循环 |
| 要求边生成边展示 | `Provider.complete` 的返回方式 | 本地工具的参数与路径验证 |

最后一种变化会直接触及接口。当前方法等待整条助手消息生成完成，无法把中间片段实时交给界面。只改变 SDK 的请求参数还不够。

## 9. 深入 Pi 源码 · 两次转换各自改变什么

打开 Pi v1.10.0 的 [streamAssistantResponse](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L358-L391)。下面是请求前的两个关键语句，省略了条件分支和其他处理。

```typescript
messages = await config.transformContext(messages, signal);
const llmMessages = await config.convertToLlm(messages);
```

第一行是**可选**步骤，输入和输出仍然是应用层消息。它可以在本次请求前筛选旧消息，或加入当前任务需要的外部信息。第二行把筛选结果转换为模型层理解的消息。Pi 接下来还会整理上下文，交给具体的流式模型函数。

假设应用里保存了一条「界面折叠了工具输出」的记录，以及一条真正的工具结果。应用可能需要前者来恢复界面，但模型只需要后者。再假设这项工具读取了非常长的日志，模型只需要最后一部分。这样就出现了三个能独立回答的问题。

| 问题 | 对应职责 | 本章做法 |
|---|---|---|
| 本次请求需要多少日志？ | `transformContext` 可以决定发送范围 | 直接使用已保存的全部历史 |
| 界面事件可以发给模型吗？ | `convertToLlm` 处理应用层与模型层的类型差异 | 内部 `Message` 尚未引入界面事件 |
| 工具结果放在哪个字段？ | 具体服务的协议编码 | 使用 Chat 或 Messages 的 `encode` |

[Pi 的应用消息类型](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/types.ts#L324-L352) 与 [模型消息类型](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/ai/src/types.ts) 分开定义，为这种职责划分提供了基础。教学版保留了协议适配，暂时合并了前两层的消息表示。[S04](../s04_streaming_events/README.md) 增加独立的界面事件，避免让各个厂商适配器都认识终端显示状态。

## 10. 动手练习

让 `Replay` 首轮故意请求 `missing.py`，第二轮收到错误后改读 `shipping.py`，第三轮报告结果。循环与工具都不许修改。

<details>
<summary>查看解题思路与验收条件</summary>

第一轮使用调用 ID `r1`。第二轮检查 `messages[-1].is_error`，为新的读取请求分配 `r2`。第三轮核对结果关联 `r2`，随后返回文本块。第二轮的失败结果应保留在历史中。

若代码不得不访问 `call.function.arguments` 或手写 `role="tool"`，说明模拟提供方越过了本章划出的协议边界。若要防止重复失败，遇到 `r2` 也失败时应返回说明或抛出异常。

</details>

## 11. 三章回顾

S01 把观察结果放回下一次决策。S02 让注册表承载工具变化。S03 用公共消息协议隔离模型服务的差异。可以分别替换一个文件工具，换一种 API 格式，再让程序在一次运行中少请求一轮，检验这些边界是否成立。它们应分别落在工具层、适配器和循环策略中。

如果模型还没答完，界面就需要显示进度，`complete()` 的返回值还能满足要求吗？第二阶段从这条接口开始改。

[上一章 · 工具调用与注册表](../s02_tool_use/README.md)　·　[返回课程首页](../README.md)　·　[下一章 · 流式响应与事件](../s04_streaming_events/README.md)
