# S01 · Agent Loop

[课程首页](../README.md)　/　**01 循环**　/　[02 工具](../s02_tool_use/README.md)　/　[03 模型抽象](../s03_llm_abstraction/README.md)

> **一次模型请求只能利用已有的信息。如何让 LLM 自主获取新证据，再决定下一步？**

[本章代码](code.py) · [读取与路径检查](read.py) · [离线实验](demo.py) · [入口测试](../tests/test_progression.py) · [Pi 源码](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L159-L306)

## 1. 为什么需要一个循环

假设你向 LLM 提交任务「找出项目里导致测试失败的改动」。如果没有源码和测试结果，模型只能给出排查建议。即使你把整个仓库都塞进一次请求，它也看不到尚未执行的测试会输出什么。

这类任务的难点在于，**后一次决策需要的信息，常常由前一次行动产生**。失败日志可以指向某个函数，读到函数后可能又需要查调用者。事先写死操作顺序，很难兼顾这些分支。

把其中一个环节交给程序。让模型用结构化的方式描述想做的操作，由程序执行，再把观察结果加入下一次请求。反复做这件事，就是最小的 Agent Loop。

## 2. 划分职责

![Agent Loop 在中间读取和更新历史，右接 LLM，下接工具执行器与环境，左侧连接交互入口。](images/loop.svg)

从中央的 **Agent Loop** 看出去，图里有三条不同的联系。

| 联系 | 循环交出去什么 | 拿回来什么 |
|---|---|---|
| 与 LLM 交互 | 消息历史、可用工具声明 | 一条助手消息，可能含文本与多个调用 |
| 与工具执行器交互 | 工具名、参数、调用 ID | 对应该 ID 的观察结果，成功或失败 |
| 与消息历史交互 | 本轮产生的新消息 | 下一轮决策可用的信息 |

支撑模型工作的运行环境通常称为 **Agent Harness**。本章先实现它最小的一部分。LLM 判断还缺哪些信息，程序限定它能执行哪些动作，并决定本次运行何时必须停止。

图中只有工具执行器直接接触文件。声明一个名为 `read` 的工具并不会自动读取文件，模型也无法通过给出一个看似合理的答案来证明自己读过文件。可以检查对应工具结果是否真的出现。

## 3. 区分会话、运行和轮次

这三个量会影响状态保存的位置，也决定你在账单上会看到多少次请求。

| 单位 | 从何处开始 | 在哪里结束 |
|---|---|---|
| 会话（session） | 打开交互入口，准备历史和工作区 | 输入退出命令或结束进程 |
| 一次运行（run） | 提交一个用户任务 | 获得回答，或因异常和轮数限制停止 |
| 一轮（turn） | 发起一次模型请求 | 记录该回复和它触发的所有工具结果 |

一次会话能接受多个任务。一次任务能产生多轮模型请求。**同一条回复里请求两个工具，仍然只算一轮。**

下面展开一个只需读取一次文件的任务。注意两次请求之间，用户没有再输入任何内容。第二次请求多出来的证据由循环提供。

```mermaid
sequenceDiagram
    actor U as 用户
    participant A as Agent Loop
    participant M as LLM
    participant T as 工具
    U->>A: 提交一个任务
    Note over A,T: 第 1 轮
    A->>M: 问题与工具声明
    M-->>A: 请求读取文件
    A->>T: 校验并执行读取
    T-->>A: 文件内容
    Note over A,T: 第 2 轮
    A->>M: 带上调用和结果重新请求
    M-->>A: 给出回答，无新调用
    A-->>U: 本次运行结束
```

<details>
<summary>两个循环分别做什么？</summary>

外层的交互循环等待下一次用户输入。内层的 Agent Loop 无需用户逐步确认每次读取，能在一次任务内自主继续。

[run_chat()](code.py) 的主要逻辑如下。省略退出命令和异常处理。

```python
history = []
while True:
    prompt = input("> ").strip()
    messages = [*history, {"role": "user", "content": prompt}]
    answer = chat_loop(client, config, messages, declarations, execute)
    history = messages
    print(answer)
```

把 `history = []` 放进 `while` 里，用户追问时就会丢失上文。反过来，若把每次任务的轮数计数也放进会话状态，所有提问就会错误地共享同一份轮数预算。

程序在任务完成时才接纳新的历史。出现协议错误时，下一次任务仍从上次完整对话继续。这里没有自动撤销文件操作的机制。

</details>

## 4. 从一个工具到完整的 Agent Loop

打开 [code.py](code.py)，按 `main → run_chat → chat_loop → execute_read` 的顺序追一次调用。默认路径直接使用 Chat Completions SDK。本章只要能读懂两个字典和一个函数就能开始。`main` 中可选的 Messages 分支保留给已在使用另一种协议的读者，等 [S03](../s03_llm_abstraction/README.md) 再看。

### 4.1 谁把 read 注册给模型

先想一个问题。模型既不知道工作目录，也拿不到本地 Python 函数，它怎么提出一次读取？

程序在 [`READ`](code.py) 中把可用参数写成 JSON Schema。下面省略说明文字，保留约束。

```python
READ = {
    "name": "read",
    "description": "按行读取 UTF-8 文件",
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "offset": {"type": "integer", "minimum": 1},
            "limit": {"type": "integer", "minimum": 0},
        },
        "required": ["path"],
        "additionalProperties": False,
    },
}
```

注册有两个动作。`main` 选中唯一声明，同时把本地工作目录固定在执行函数上。

```python
execute = partial(execute_read, folder)
run_chat(config, args.prompt, [READ], execute)
```

`partial` 来自 Python 标准库。后面调用 `execute("read", {"path": "main.py"})` 就等价于 `execute_read(folder, "read", {"path": "main.py"})`。模型没有机会指定 `folder`。只有一个工具时，无需先造一张通用注册表。

### 4.2 一次请求送出什么

[`run_chat`](code.py) 用环境中的配置创建一次 `OpenAI` 客户端。这里的客户端名指 SDK，默认服务由 `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL` 等配置决定。配置优先级见[课程首页](../README.md#选择模型服务)。

```python
tools = [{"type": "function", "function": item} for item in declarations]
response = client.chat.completions.create(
    model=config.model,
    messages=messages,
    tools=tools,
    extra_body={"thinking": {"type": "disabled"}} if config.provider == "deepseek" else None,
)
```

`messages` 保存已经发生的事情，`tools` 告诉模型现在能请求哪些动作。上面的调用不会执行 `read`。它只返回一条可能含有工具请求的助手消息。

### 4.3 先解码整批调用，再执行其中任何一项

`unpack` 检查结束原因、调用类型和 ID，再对每个 `call.function.arguments` 执行 `json.loads`。它交回两份数据。

| 数据 | 例子 | 用途 |
|---|---|---|
| `assistant` | 含 `tool_calls` 的消息字典 | 放进下一次请求，保留原始参数字符串和 ID |
| `calls` | `[("r1", "read", {"path": "main.py"})]` | 让程序以已解码的参数调用本地工具 |

若第二项的 JSON 只生成了一半，整批都不执行。S02 引入写操作后，你会看到这一步如何避免在发现协议错误前就写入文件。合法 JSON 中的字段错误则有明确的调用 ID，可以在执行时返回对应的失败结果。

### 4.4 模型遵守声明了吗

`execute_read` 对收到的数据重新做一次本地检查。即使请求绕过模型、由另一个程序直接构造，检查仍然生效。

| 输入 | 检查位置 | 结果 |
|---|---|---|
| `write` | `name != "read"` | 拒绝未开放的工具 |
| `{"path": "main.py", "folder": ".."}` | 字段集合检查 | 拒绝额外参数 |
| `{"path": "main.py", "offset": true}` | 整数类型与下限检查 | 拒绝布尔值。Python 的 `bool` 继承自 `int` |
| `{"path": "../main.py"}` | [`checked_path`](read.py) | 拒绝越出当前工作区的路径 |
| `{"path": "main.py", "offset": 4, "limit": 1}` | [`read_page`](read.py) | 文件有效且有第 4 行时，返回这一行和可能的续读提示 |

`checked_path` 只允许工作目录顶层的 `.py`、`.md`、`.txt` 普通文件，并拒绝符号链接和多重硬链接。`read_page` 以 64 KiB 为单位扫描 UTF-8 文件，同时计数并保留有限的正文，最多返回 2,000 行或 50 KiB。`limit=1` 仍可能扫描到文件尾，因为提示里要说明还剩多少行。[S02 的分页实验](../s02_tool_use/README.md) 会验证跨块和超长行的情况。

### 4.5 回执为什么要带原来的 ID

```python
assistant, calls = unpack(response)
messages.append(assistant)
if not calls:
    return assistant["content"]

for call_id, name, args in calls:
    try:
        content = execute(name, args)
    except ValueError as exc:
        content = f"错误：{exc}"
    messages.append({"role": "tool", "tool_call_id": call_id, "content": content})
```

这里省略了终端打印。把这段逻辑和上面的 SDK 请求放进同一个 `for turn in range(1, MAX_TURNS + 1)`，就是 [`chat_loop`](code.py)。回复里即使已有“我先检查一下”，也要等所有调用都有结果再发下一次请求。两个调用可以都叫 `read`，只有各自的 ID 能指出哪条结果来自哪个请求。

## 5. 谁决定停止

模型给出文本或请求工具。运行环境仍保留对执行的控制权。

| 收到的信号 | 教学版处理 | 原因 |
|---|---|---|
| 完整回答，没有调用 | 返回文本 | 当前任务没有其他待处理工作 |
| 一个或多个有效调用 | 执行并收集所有结果 | 让模型利用新的证据 |
| 工具找不到文件 | 在对应回执中写入错误说明 | 模型还有机会修正 |
| 输出截断、调用 ID 重复、参数无法解码 | 执行前拒绝这批响应 | 避免误执行残缺或无法配对的调用 |
| 已请求 8 轮，仍未得到最终回答 | 停止本次任务 | 限制无限重复和调用费用 |

轮数上限是课程设置。最后一轮仍会执行有效调用，但不会自动发起第九次模型请求。**模型愿意停止，不等于答案已经通过验证。** 验证要看环境中的证据。

## 6. 实验 · 用一次读取追踪反馈

### 先在本地检查一次读取

完成[快速开始](../README.md#快速开始)中的依赖安装后，在项目根目录运行以下命令。第一条无需密钥，真实执行读取，只用预设回复替代模型。

```bash
uv run python s01_agent_loop/code.py --demo
uv run pytest -q tests/test_progression.py -k s01
```

在输出中找 `call_1`。回放器会检查助手请求和回执是否使用同一 ID，并打印参数与实际正文。想单独验证读取，可运行 `uv run python`，输入以下代码。

```python
from pathlib import Path
from s01_agent_loop.code import execute_read

folder = Path("examples/workspace").resolve()
page = execute_read(folder, "read", {"path": "shipping.py", "offset": 4, "limit": 1})
assert "def shipping_fee" in page and "offset=5" in page
print(page)
```

把 `offset` 改为 `0`，观察错误来自哪一层。直接调用会看到 `ValueError`。在完整循环里，同一错误会变成 `role="tool"` 的回执。

### 再交给真实模型决定何时使用工具

无参数交互使用启动命令时的当前目录。本实验显式选择含有样例文件的目录。

```bash
uv run python s01_agent_loop/code.py --workspace examples/workspace
```

依次输入两条消息，等前一个任务完成再提交下一条。

```text
> 读取 shipping.py，说明这里实现了什么规则。
> 结合刚才读到的代码，恰好 100 元时实际收多少运费？为什么？
> exit
```

现在才看[实验文件](../examples/workspace/shipping.py)。注释规定满 100 元免运费，而函数写的是 `return 0 if subtotal > 100 else 8`。当金额恰好为 100，比较为假，实际收了 8 元。第二个问题可以利用已有历史，模型也可能选择重新读取。

若想排除上一条对话的影响，可以单独执行章节案例。不带文本的 `--prompt` 会在 `.work/` 创建独立样例副本。

```bash
uv run python s01_agent_loop/code.py --prompt
```

### 对照一次典型运行的四条消息

| 序号 | Chat 角色 | 关键内容 |
|---|---|---|
| 1 | `user` | 要求检查 100 元时的运费 |
| 2 | `assistant` | 请求 `read`，调用 ID 简写为 `r1` |
| 3 | `tool` | `tool_call_id="r1"`，正文包含源文件 |
| 4 | `assistant` | 解释为什么实际收取 8 元 |

**第一次请求只有第 1 条。第二次请求有第 1 至 3 条。** 第 4 条是第二次请求得到的回答。本次运行至此结束。若继续追问，第 4 条就会随历史一起发送。

<details>
<summary>展开看第二次请求中的两条关键消息</summary>

以下是简化后的 Chat Completions 消息。为了突出配对关系，只保留工具返回的关键一行。

```json
[
  {
    "role": "assistant",
    "content": null,
    "tool_calls": [{
      "id": "r1",
      "type": "function",
      "function": {
        "name": "read",
        "arguments": "{\"path\":\"shipping.py\"}"
      }
    }]
  },
  {
    "role": "tool",
    "tool_call_id": "r1",
    "content": "return 0 if subtotal > 100 else 8"
  }
]
```

这里有两层 JSON。外层是消息对象，内层 `arguments` 是一段尚待解析的 JSON 字符串。它们的边界会在 [S03](../s03_llm_abstraction/README.md) 变得重要。

若省略助手消息，只留下工具结果，接收方就找不到 `r1` 对应的请求。若只按工具名配对，两次 `read` 又可能被混淆。协议细节见 [DeepSeek 工具调用文档](https://api-docs.deepseek.com/zh-cn/guides/tool_calls/)。

</details>

## 7. 改变一个条件，观察行为

| 想验证的结论 | 自己试一试 |
|---|---|
| 一次任务也可以没有工具调用 | 运行 `uv run python s01_agent_loop/code.py --prompt "不使用工具，解释大于与大于等于的区别"` |
| 工具与运费案例无关 | 运行 `uv run python s01_agent_loop/code.py --workspace . --prompt "读取 README.md，总结本教程的学习目标"`。这会将首页内容发送给模型 |
| 失败也是反馈 | 在默认工作区请模型读取不存在的 `missing.txt`，观察是否解释失败或尝试修正 |

想精确验证消息次序，可运行 `uv run pytest -q tests/test_progression.py -k s01`。测试保存请求时刻的消息快照，避免后续的 `append` 改写你看到的早期请求。

## 8. 为什么先用只读工具

一个通用 Shell 可以执行很多操作，但初学时更难判断错误来自模型决策、命令解释还是工作目录。只提供 `read`，可以先隔离「谁提出调用、谁执行、谁保存结果」这三个问题。

代价也很直接。让 S01 修复错误时，它只能建议如何修改。要获得真正写入文件的能力，需要扩大本地允许执行的工具集合。

## 9. 深入 Pi 源码 · 没有工具调用就一定结束吗？

从 [Pi v1.10.0 的 runLoop](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L248-L266) 取出决定执行哪些调用的一行。

```typescript
const toolCalls = message.content.filter((c) => c.type === "toolCall");
```

对照本章 [`unpack`](code.py) 对 Chat 响应的读取。

```python
for call in reply.tool_calls or []:
    args = json.loads(call.function.arguments)
    calls.append((call.id, call.function.name, args))
```

Pi 从混合内容块中筛出工具调用。本章直接读取 Chat 协议的 `tool_calls` 字段，保留 `content` 中的文字。两种做法都会把“我先检查”以及两次读取当作同一条助手回复。到了 S03，我们再把不同协议映射成一套内容块。

接着看 [Pi 的轮末调度](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L268-L305)。下面摘录其中一次队列读取。

```typescript
pendingMessages = (await config.getSteeringMessages?.()) || [];
```

`?.()` 表明宿主可以不提供这项能力，缺省时采用空队列。若用户在本轮执行期间补充了新要求，队列可能已经有消息。即使模型没有再请求工具，这条补充指令也可以触发下一轮。正常工作耗尽后，Pi 还会检查排队的追问。

| 同样收到一条纯文本回复 | 接下来发生什么 |
|---|---|
| 本章的同步循环 | 返回给交互入口，等待用户提交下一个任务 |
| Pi 在正常调度点已有待处理消息 | 可以在本次运行中继续请求模型 |

这解释了教学版停止条件成立的前提。我们的交互入口在模型工作期间不会向循环插入新消息。[S06](../s06_steering_followup/README.md) 允许用户中途改变方向，届时判断「结束」还要考虑队列状态。

## 10. 动手练习

**练习 A**　新会话中，助手在一条回复里既写了「正在查询」，又发出两个 `read` 调用。两项都成功，下一轮直接回答。一共有几轮？第二次请求中有几条消息？

<details>
<summary>查看推导</summary>

两轮。第二次请求携带一条用户消息、一条含两次调用的助手消息和两条工具结果，共四条。过渡文字属于同一条助手消息。

</details>

**练习 B**　如果把 `messages.append(assistant)` 移到工具循环之后，哪条协议关系会被破坏？先在纸上列出角色顺序，再查看 [test_s01_raw_round_trip](../tests/test_progression.py)。

<details>
<summary>查看提示</summary>

错误顺序是 `user`、`tool`、`assistant`。读取工具结果时还无法找到提出该调用的助手消息。即使最后所有信息都在，先后关系仍然错了。

</details>

## 11. 本章总结

把一次运行还原成一串消息，检查每一项行动有没有对应结果，以及下一次决策是否真正看到了结果。这个方法同样适用于远比本章复杂的 Agent。

[返回目录](../README.md)　·　[下一章 · 为 Agent 增加写入能力](../s02_tool_use/README.md)
