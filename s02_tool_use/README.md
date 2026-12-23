# S02 · 工具调用与注册表

[课程首页](../README.md)　/　[01 循环](../s01_agent_loop/README.md)　/　**02 工具**　/　[03 模型抽象](../s03_llm_abstraction/README.md)

> **如何让 Agent 获得新的行动能力，同时让循环保持简单？**

[工具实现与分发](code.py) · [S01 的循环](../s01_agent_loop/code.py) · [分页实验](read_pages.py) · [工具测试](../tests/test_tools.py)

## 1. 增加工具为什么会让循环变复杂

S01 里只有一个工具。`main` 把 `[READ]` 和绑定工作目录的 `execute_read` 交给循环。现在想扩展到文件创建、编辑、搜索和命令执行。如果每加一个动作都改一次主循环，循环会逐渐知道文件如何编码、命令如何引用、每个参数叫什么。

更隐蔽的问题是，模型和程序各自需要一份工具信息。假设声明中要求 `old_text`，而执行函数只接受 `old`。即便模型完全遵守了说明，本地仍然无法执行。

**本章把这两份信息放到同一项工具定义里，用名字把它们关联起来。** 以后增加一个工具时，改动应当集中在定义与实现上。

## 2. 一份注册表，两种读法

![注册表一侧提供公开声明给循环，另一侧提供本地函数给分发器。调用经校验后执行并带原 ID 返回。](images/dispatch.svg)

沿图中的两条路径分别阅读。

- **声明路径**　循环遍历注册表，提取每个工具的名称、用途和参数约束。LLM 据此选择动作。执行函数和它捕获的目录对象留在进程内。
- **执行路径**　模型返回调用，分发器按照工具名查表，校验参数并调用本地函数。循环用原来的调用 ID 封装结果。

从 LLM 看，工具是描述一种行动所需的数据。从程序看，工具还有执行函数、可访问资源和失败条件。我们希望二者使用同一套名称和参数约定。

## 3. 工具、声明和调用有什么区别

| 对象 | 何时创建 | 生命周期 | 主要字段 |
|---|---|---|---|
| `Tool` | 打开工作区时 | 当前会话 | 描述、参数、执行函数 |
| 声明字典 | 装配工具时 | 本次会话 | `name`、`description`、`parameters` |
| 调用 | 模型提出行动时 | 某次调用 | `id`、函数名、实参 |
| 回执 | 执行结束或被拒绝时 | 随历史保留 | `tool_call_id`、`content` |

这些数据在 S01 的 Chat 协议里已经出现过。S03 再把它们抽象成独立的 Python 类型。

两次 `read` 共用一项工具定义，却需要两个调用 ID。例如同时读取实现和测试时，即使测试文件不存在，程序也能明确说明哪次读取失败。

## 4. Python 实现 · 从注册到分发

### 4.1 用一份定义表达执行能力

打开 [本章的 code.py](code.py)。下面保留 `Tool` 的三个基础字段。并发、进度与取消等执行选项由第二阶段的执行器使用。

```python
@dataclass(frozen=True)
class Tool:
    description: str
    fields: dict[str, str | IntegerOption]
    execute: Callable[..., str]
```

在 `fields` 中，字符串说明代表必填文本，`IntegerOption` 代表带下限的可选整数。`Tool.parameters()` 据此生成模型能看到的 JSON Schema，`validate_call()` 也用同一份定义检查实际参数。

下面以 `read` 为例，省略了并发和取消选项。`partial` 预先绑定工作区，保留模型可以提供的三个参数。

```python
read = Tool(
    "按行读取 UTF-8 文件",
    {
        "path": "工作区内的文件名",
        "offset": IntegerOption("起始行号，从 1 开始"),
        "limit": IntegerOption("最多选取的行数", minimum=0),
    },
    partial(_read, folder),
)
```

模型提供 `path`，宿主在启动时把 `folder` 绑定到本地函数。模型无法通过加一个 `folder` 参数改变当前工作区。真正限制路径的代码仍在 [`checked_path()`](../s01_agent_loop/read.py) 中。

### 4.2 从固定工具走向可扩展集合

先看 [`build_tools`](code.py) 如何注册写文件工具。以前的 `read` 只有一个名字，现在 `tools` 用名字索引每一项能力。

```python
tools["write"] = Tool(
    "新建 UTF-8 文件，限 16 KiB，已有文件请用 edit",
    {"path": path, "content": "完整文件内容"},
    partial(write, folder),
)
```

这里的 `path` 是参数说明文字，真正的文件名要等到模型提出请求才知道。接下来对照两章 `main` 中交给 `run_chat` 的参数。

```diff
- execute = partial(execute_read, folder)
- run_chat(config, args.prompt, [READ], execute)
+ tools = build_tools(folder, read_only=args.read_only)
+ declarations = [
+     {"name": name, "description": tool.description, "parameters": tool.parameters()}
+     for name, tool in tools.items()
+ ]
+ execute = partial(dispatch, tools)
+ run_chat(config, args.prompt, declarations, execute)
```

`partial(dispatch, tools)` 将表固定在本地，循环仍然只调用 `execute(name, args)`。`run_chat` 来自 [S01](../s01_agent_loop/code.py)，[mini_pi.chat](../src/mini_pi/chat.py) 仅提供共享导入。后来加入 `edit` 或 `bash` 时，模型会看到新声明，本地也能查到相应函数。

S02–S06 运行 `--read-only` 时，`build_tools` 注册完 `read` 就返回。即使外部响应伪造一条符合参数格式的 `write` 调用，执行时也查不到该工具。S07 会展示另一种策略，保留声明，在执行前按条件拦截。

### 4.3 在执行前做两类检查

```python
if name not in tools:
    raise ValueError(f"未知工具 {name}")
tool = tools[name]
if not isinstance(arguments, dict) or arguments.keys() - tool.fields.keys():
    raise ValueError("出现未声明的参数")
for key, field in tool.fields.items():
    value = arguments.get(key)
    if isinstance(field, str):
        if not isinstance(value, str):
            raise ValueError(f"{key} 是必填字符串")
    elif key in arguments and (type(value) is not int or value < field.minimum):
        raise ValueError(f"{key} 必须是不小于 {field.minimum} 的整数")
```

`validate_call()` 查表后调用 `Tool.validate()`。上面的片段将两个函数放在一起，便于追踪字段检查。通过后，`dispatch()` 调用 `tool.execute(**arguments)`，由具体工具再检查动作本身的前提。

| 请求 | 谁拒绝它 | 理由 |
|---|---|---|
| `read(filename="a.py")` | 分发器 | 字段应该叫 `path` |
| `read(path="a.py", offset=True)` | 分发器 | Python 的 `bool` 是 `int` 的子类，这里仍然拒绝布尔值 |
| `read(path="../a.py")` | 文件工具 | 参数类型正确，但路径超出范围 |
| `edit(path="a.py", old="", new="x")` | 编辑工具 | 空原文不能定位目标 |
| `bash(command="ls && pwd")` | 命令工具 | 组合命令不在允许范围 |

### 4.4 把失败作为回执交还给模型

[`dispatch`](code.py) 将文件不存在、文件已存在、编码错误或命令执行失败统一为 `ValueError`。S01 的 `chat_loop` 在每次调用周围捕获它。

```python
try:
    content = execute(name, args)
except ValueError as exc:
    content = f"错误：{exc}"
messages.append({"role": "tool", "tool_call_id": call_id, "content": content})
```

Chat 回执用文字标记失败，有一个局限。若文件第一行恰好以“错误”开头，仅靠文本无法判定操作是否成功。S03 将把错误状态独立保存为 `ToolResult.is_error`，只在编码 Chat 时加上文字前缀。

沿着下面的分支走一遍。请求字段写错时，文件工具根本不会被调用。路径越界时，文件工具已经取得控制权，但还没有读取文件。两种失败都要保留调用 ID。

```mermaid
flowchart TD
    C["已解码的工具调用"] --> V{"工具名和字段是否合法？"}
    V -->|否| E["失败回执 · 写入错误说明"]
    V -->|是| P{"具体操作是否允许？"}
    P -->|否| E
    P -->|是| T["执行并取得输出"]
    T -->|预期错误| E
    T -->|成功| R["成功结果 · 保留原文"]
    E --> H["按调用 ID 写回历史"]
    R --> H
```

## 5. 编程工具的操作范围

| 工具 | 参数 | 能力与约束 |
|---|---|---|
| `read` | `path`，可选 `offset, limit` | UTF-8 文件按块扫描，每页正文最多 2,000 行或 50 KiB |
| `write` | `path, content` | 新建文件，拒绝覆盖，内容最多 16 KiB |
| `edit` | `path, old, new` | 原文必须非空且唯一，修改前后整个文件均须在 16 KiB 以内 |
| `bash` | `command` | 仅接受 `pwd`、`ls`、`wc -l 文件名`，超时 5 秒 |

文件工具只接受工作区顶层的普通文件。主名限 1–64 个文字、数字、下划线或连字符，包括中文。后缀限 `.py`、`.md` 和 `.txt`。工具拒绝符号链接和多重硬链接。

> [!IMPORTANT]
> 交互和自定义任务会直接操作当前目录。`--workspace` 可以更换目录。未指定目录时，无文本的 `--prompt` 与 `--demo` 会单独复制练习文件。副本便于重复实验，不能隔离进程、凭据或网络。

### 5.1 跟着一次写入走到磁盘

`write(folder, path, content)` 先调用 `checked_path`，再进入 `_save`。内容长度按 UTF-8 字节数计算，在打开文件前就能判定超限。

```python
data = content.encode("utf-8")
if len(data) > MAX_BYTES:
    raise ValueError("内容超过 16 KiB。")
with target.open("xb" if create else "wb") as file:
    file.write(data)
```

`write` 固定使用 `create=True`。排他创建模式 `xb` 让文件系统在目标已经存在时拒绝打开，避免“刚检查完文件不存在，它就被别的进程创建了”的覆盖问题。只有执行完第 6 节的检查后，`edit` 才会走 `create=False` 的分支。教学版没有跨进程文件锁，其他进程仍可能在读写之间改动原文。

### 5.2 Bash 为什么要在启动进程前检查

`bash` 收到模型提供的字符串，先判断它能否归约为允许的固定命令。

```python
if command.startswith("wc -l "):
    target = checked_path(folder, command.removeprefix("wc -l "))
    command = "wc -l"
elif command not in {"pwd", "ls"}:
    raise ValueError("命令不在允许范围内。")
```

`wc -l notes.md` 被拆成固定的 `wc -l` 和已经检查的文件。运行时把文件句柄作为标准输入，Shell 接触不到任意文件名。`subprocess.run` 只继承必要的环境变量，关闭启动脚本，限制执行时间。`_bash_tail` 处理长输出。[完整实现](code.py) 同时处理 Windows 上 Git Bash 的查找。

### 5.3 一次 read 会把整个文件交给模型吗

![read 分块扫描文件，分别计算全文行数和受限的正文范围，返回给 LLM 的工具结果带有续读提示。](images/reading.svg)

把「读取了多少」拆成三个量，才能看清为什么一个大文件可以安全地送出一小页内容。

| 度量 | 本章如何处理 |
|---|---|
| 扫描量 | 从文件开头扫描到打开时的末尾。即使只要一行，也要统计总行数，才能验证行号和计算剩余范围 |
| 驻留内存 | 每次最多读 64 KiB，增量解码 UTF-8。正文缓冲区最多保留 50 KiB 加一个用于判定溢出的字节 |
| 模型可见内容 | 先选定 `offset` 和 `limit` 对应的行，再对所选正文应用 2,000 行与 50 KiB 上限，最后按需附加提示 |

例如 `read(path="main.py", offset=101, limit=50)` 选取第 101 到 150 行。若 50 行都装得下、文件仍有后续，提示中会出现 `offset=151`。如果字节预算只装下第 101 到 112 行，下次应从 **113** 读起。按请求数量直接加 50 会漏掉中间的内容。

[`text_chunks()` 和 `read_page()`](../s01_agent_loop/read.py) 将文件扫描与正文选择分开。下面摘取正文选择的关键步骤，`start` 是本块开头所在的行号，`end` 是请求范围的排他上界。

```python
parts = chunk.split("\n")
left = max(0, offset - start)
right = None if end is None else end - start
selected = "\n".join(parts[left:right]).encode("utf-8")
prefix.extend(selected[: MAX_OUTPUT_BYTES + 1 - len(prefix)])
```

为什么多留一个字节？正文恰好 50 KiB 且已经到文件末尾时，不需要提示。多看到一个字节，才知道必须截断。超限时先回退到换行边界，再解码正文。所选第一行本身过长时，只报告行号、实际字节数和上限。跳过这行会漏掉内容，应先拆分原文件再读。

有三个边界值得手动验证。

- `offset` 从 1 开始，超过可寻址范围会返回工具错误。`limit=0` 只返回剩余行数和原位置。继续时应换成正数，避免原地重复。
- 行号按 `\n` 分隔，保留 `\r` 与 UTF-8 BOM。`"a\n"` 的第 2 行可以单独寻址，返回空字符串。判断 2,000 行上限时，末尾换行产生的最后一个空段不多占一行。
- 终端为便于浏览会缩短长结果并标明「终端预览」。模型实际看到的是 Chat 回执的 `content` 中的整页，正文预算不含续读提示。

### 5.4 为什么其他工具不能直接使用 read 的返回值

`edit` 必须核对完整原文，保证待替换内容在第一页以外也没有第二处匹配。它单独读取最多 16 KiB 加一个字节，文件超限时拒绝编辑。`wc -l 文件名` 将经过检查的文件句柄直接作为固定命令的标准输入，统计文件本身的换行符。输入文件名不会拼入 Shell 源码。

`read` 优先保留开头。`bash` 的结论常在最后，因此保留最后 2,000 行或 50 KiB，并在省略开头时注明。两者不共用同一种截断策略。S07 的 [`search`](../s07_tool_execution/README.md) 则直接扫描原文件，从匹配的行里选择要返回的内容。

## 6. 为什么精确匹配值得单独设计

大模型容易给出大致正确的位置，但文件在读取之后可能已经变化。让模型提供原文，可以让程序验证修改意图是否足够明确。

| 原文 `old` 在文件中的情况 | 处理方式 | 模型下一步可以做什么 |
|---|---|---|
| 没出现 | 不写入 | 重新读取当前版本 |
| 恰好一次 | 替换一次 | 再次读取并核对 |
| 出现多次 | 不写入 | 补充前后文，使目标唯一 |
| 空字符串 | 不写入 | 明确给出需要替换的内容 |

<details>
<summary>为什么不用 text.count(old) == 1？</summary>

`"aaa".count("aa")` 的结果是 1，因为 `count` 只统计互不重叠的匹配。但从位置 0 和位置 1 开始都能找到 `"aa"`。如果替换成 `"b"`，可以得到 `"ba"` 或 `"ab"`，两个答案都说得通。

教学版先定位第一次匹配，再从第一次匹配的下一个字符继续找。

```python
start = text.find(old)
if not old or start < 0 or text.find(old, start + 1) >= 0:
    raise ValueError("old 必须非空且恰好匹配一次。")
```

这项策略偏保守，代价是模型有时要多读一轮文件。相关反例已写入 [test_edit_requires_unique_match](../tests/test_tools.py)。

</details>

## 7. 实验 · 区分请求、回执与证据

### 离线观察一次分页

```bash
uv run python -m s02_tool_use.read_pages
```

[实验脚本](read_pages.py) 在临时目录中创建 2,002 行文本，依次发起三次读取。第一次只给路径，正文停在第 2,000 行。第二次指定 `offset=2001, limit=1`，结果提示还剩一行。第三次指定 `offset=2002`，不再有续读提示。文件自动清理。这个实验只调用工具，是否继续读取由脚本控制。

再用真实模型验证参数传递。观察终端的工具结果是否只包含要求的范围，以及模型有没有主动读取下一页。

```bash
uv run python s02_tool_use/code.py --workspace examples/workspace --read-only --prompt "调用 read，只读取 shipping.py 的第 4 行，offset 用 4，limit 用 1。返回函数签名。"
```

### 同一条 edit 请求在什么情况下被拒绝

```bash
uv run python s02_tool_use/code.py --demo
uv run python s02_tool_use/code.py --demo --read-only
```

这两次都在独立副本中回放相同的三次调用。第一次 `edit` 成功，最后一条读取应包含 `>=`。第二次 `edit` 被拒绝，最后仍是 `>`。两次的初始文件与调用完全相同，改变的是宿主允许的能力。直接核对最后一条回执，就能验证拒绝发生在写入之前。

### 观察一次完整修改

在项目根目录运行章节案例。需要时先看[环境配置](../README.md#快速开始)。

```bash
uv run python s02_tool_use/code.py --prompt
```

本次任务要求先读取运费函数，修正满 100 元免运费的边界，再读回核对。打开终端打印的副本目录，预期只会看到一个比较符变化。

```diff
-    return 0 if subtotal > 100 else 8
+    return 0 if subtotal >= 100 else 8
```

调用 `edit` 说明模型提出了修改。返回「已保存」说明执行函数报告写入成功。重新 `read` 可以验证落盘文本。若要证明函数在各种输入上的实际行为，还要执行程序测试。**这三种证据支持的结论并不相同。**

### 再试一次跨任务的读写

在可供练习的目录中运行 `uv run python s02_tool_use/code.py`，或者通过 `--workspace` 指定已有练习目录。以下任务会在该目录创建并修改 `notes.md`。

```text
> 新建 notes.md，写入两行内容，分别为 alpha 和 beta。
> 只把第二行替换为 gamma，读回来告诉我内容。
> 用 bash 执行 wc -l notes.md。为什么这个数字可能与看到的行数不同？
> exit
```

确认三个任务使用同一目录。最后一行是否带换行符，会影响 `wc -l` 的结果。试着让模型通过工具确认这一点。

### 离线实验 · 故意让修改失败

在项目根目录运行 `uv run python`，把下面代码粘贴进解释器。这个实验只调用本地工具，不会发送模型请求。

```python
from mini_pi.workspace import new_workspace
from s02_tool_use.code import build_tools, dispatch

tools = build_tools(new_workspace())
dispatch(tools, "write", {"path": "rates.txt", "content": "A=8, B=8"})
args = {"path": "rates.txt", "old": "8", "new": "0"}
try:
    dispatch(tools, "edit", args)
except ValueError as exc:
    print(exc)

print(dispatch(tools, "read", {"path": "rates.txt"}))
dispatch(tools, "edit", {**args, "old": "B=8", "new": "B=0"})
print(dispatch(tools, "read", {"path": "rates.txt"}))
```

第一次读回 `A=8, B=8`。第二次读回 `A=8, B=0`。比较两次 `edit`，唯一改变的是模型需要提供的定位信息。输入 `exit()` 退出解释器。

还可以用 `uv run pytest -q tests/test_tools.py` 运行文件、输入边界及只读命令测试。

## 8. 少量通用工具的取舍

假设再增加一个 `fix_shipping_fee` 工具，一次调用就能解决这道题。下一次把任务换成税率或库存，专用工具就派不上用场了。`read` 与 `edit` 需要更多轮，却能应付其他文本修改。

反过来，当你需要让程序强制执行某个业务约束，例如「只能修改库存上限，其他字段永远不准动」，专用工具更容易直接校验这个约束。**工具的粒度由希望交给模型的决策范围决定。** 能用很少的工具表达任务固然有吸引力，过宽的工具也会让结果更难核对。

## 9. 深入源码 · 谁能在工具执行前说「不」？

### Pi 怎样让内存占用独立于文件大小

[Pi v1.10.0 的本地文本读取](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/read.ts#L125-L210) 在消费每个块时执行下面一行。

```typescript
select(decoder.decode(chunk, { stream: true }));
```

`stream: true` 让解码器记住当前块末尾尚未收齐的 UTF-8 字节。下个块到达后再还原字符。Python 对应 `codecs.getincrementaldecoder("utf-8")()`。两边都在选够正文后继续统计换行。截断场景下，文件扫描的时间仍随文件大小增长。

[Pi 的范围选择和续读位置](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/read.ts#L279-L325) 使用实际返回的行数计算下一页。[`truncateHead`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/truncate.ts#L70-L154) 在行数和字节数之间取先达到的边界。注意这里有两种截断，工具返回有意选取的一页属于成功，模型输出的工具参数被截断则可能无法可靠执行，后者见 [S04](../s04_streaming_events/README.md)。

教学版只处理工作区内的 UTF-8 文本，严格检查编码与整数参数。Pi 还处理图片，也能在文件操作接口没有提供流时回退到整文件读取。本课程没有开放任意 Shell 命令，所以超长首行提示建议先拆分文件。

### Pi 如何分开声明、准备与执行

Pi 的 [AgentTool 定义](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/types.ts#L442-L464) 继承了模型层的工具声明。下列两段是同一接口中的独立摘录。

```typescript
prepareArguments?: (args: unknown) => AgentToolParams<TParameters>;
```

```typescript
execute: (
    toolCallId: string,
    params: AgentToolParams<TParameters>,
    signal?: AbortSignal,
    onUpdate?: AgentToolUpdateCallback<TDetails>,
) => Promise<AgentToolResult<TDetails>>;
```

第一段接收 `unknown`，意味着来自模型的原始数据还没有得到信任。可选的准备函数能把老字段等输入整理成预期形状，随后仍需校验。第二段接收已经准备好的参数，还能获得取消信号和进度回调。本章同步循环直接取最终结果。S05 起，执行器向支持取消的工具传入宿主控制的 `cancelled` 回调。S07 的 `stream` 还可以报告中间进度。

再看 Pi 的 [prepareToolCall](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L659-L728)。它先查找工具、准备参数、执行校验，之后才调用 `beforeToolCall`。因此拦截逻辑可以根据经过验证的参数做决定。一个调用即使结构完全合法，也可能被策略拒绝。

### Pi 默认会逐次询问用户吗

[Pi v1.10.0 的安全说明](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/docs/security.md#L1-L24)明确指出，Pi 默认不会逐次询问。工具以启动进程的系统用户权限执行，工作目录只提供默认位置。项目是否受信任，影响的是特定项目资源能否加载。它不能隔离已经启动的命令，也不能把一个目录变成沙箱。

官方的 [Permission Gate 示例](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/permission-gate.ts#L12-L29)会检查部分高风险 Bash 命令。下面改写成只检查 `sudo` 的版本，保留交互和无界面模式的两个分支。

```typescript
pi.on("tool_call", async (event, ctx) => {
    if (event.toolName !== "bash") return;
    const command = event.input.command as string;
    if (!/\bsudo\b/i.test(command)) return;
    if (!ctx.hasUI) return { block: true, reason: "无法交互确认" };

    const choice = await ctx.ui.select("允许执行 " + command + "？", ["允许", "拒绝"]);
    if (choice !== "允许") return { block: true, reason: "用户未授权" };
});
```

即使参数结构合法，命中规则的调用仍需得到明确许可。用户关闭选择框时也会拒绝。无界面模式下，扩展直接阻止命中规则的命令。未安装这个扩展时，Pi 不会自动执行上述检查。

本章采用有限命令集合，便于检查具体边界。S07 在执行器里引入通用的执行前检查。允许任意命令时，单靠关键词匹配无法提供系统级保证，需要结合操作系统权限、容器或虚拟机限制资源访问。

### Claude Code 的公开接口如何表达拒绝

假设项目要求「编辑生成文件前先修改生成器」。下面是一个按 [Claude Code 的 PreToolUse 输出协议](https://code.claude.com/docs/en/hooks#pretooluse-decision-control) 编写的示例响应。它表示某个 Hook 已经检查路径并决定拒绝这次操作。

```json
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "此文件由生成器维护，请修改生成器后重新生成。"
  }
}
```

这段 JSON 是 Hook 的输出，单独保存它不会安装任何策略。它与 Pi 的共同点在于，工具已知、参数正确与本次允许执行是三个问题。Pi 在本进程内暴露回调，Claude Code 的命令型 Hook 可以用结构化输出返回决定。这里只比较公开扩展接口。

**回到教学版**　把所有策略都塞进 `edit()`，将来同一条策略还得在 `write` 中再写一遍。若需求变成「对多种工具统一检查当前项目规则」，建议在参数校验之后、真正执行之前单独加入策略判断。文件本身的唯一匹配检查仍应留在 `edit()`，因为它依赖文件的当前内容。

<details>
<summary>为什么本章先串行执行？</summary>

两项独立读取适合并行。但在同一批调用中先创建文件再读取它，如果两者同时开始，读取可能先失败。Pi 的 [executeToolCalls](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L482-L497) 会检查全局模式和本批工具的执行模式。只要本批有要求串行的工具，就会转入串行路径。

本章统一按调用顺序执行，方便检查副作用。前一个工具成功、后一个失败时不会自动回滚。若后一个操作的参数依赖前一个结果，模型还需要先获得这个结果，才能在下一轮做出选择。

</details>

## 10. 动手练习

在 `build_tools()` 中注册一个 `line_count` 工具，输入 `path`，输出行数。要求复用 `tools.file()` 的路径检查和 `text_chunks()`，不要对分页结果计数，不修改 `chat_loop()`。先考虑末尾没有换行的文件算几行。

<details>
<summary>一种实现与一个容易忽略的差异</summary>

下面是辅助函数。把 `text_chunks` 从 `mini_pi.text_files` 导入，在 `build_tools()` 中只读模式提前返回之后，注册调用该函数的工具。

```python
def line_count(path: str) -> str:
    count = 0
    final = ""
    for chunk in text_chunks(tools.file(path)):
        count += chunk.count("\n")
        if chunk:
            final = chunk[-1]
    return str(count + int(final not in ("", "\n")))


tools["line_count"] = Tool("统计文本行数", {"path": path}, line_count)
```

对 `"first\nsecond"`，该函数统计两行，`wc -l` 只统计到一个换行符。若文件以换行符结束，`read` 可以定位到结尾的空段，这个计数工具不会把它视为额外正文行。

</details>

## 11. 本章总结

同一个注册表既能生成模型所需的声明，又能为本地分发器找到执行函数。现在你已经能扩展工具，但仍有另一个变化来源。模型服务对参数、内容块和结果的表示各不相同，下一章将从具体的 SDK 请求中提取 `Provider.complete()` 接口。

[上一章 · Agent Loop](../s01_agent_loop/README.md)　·　[下一章 · 模型抽象](../s03_llm_abstraction/README.md)
