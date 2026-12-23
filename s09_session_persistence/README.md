# S09 · 会话持久化

[课程首页](../README.md)　/　[08 上下文工程](../s08_context_engineering/README.md)　/　**09 会话持久化**

**如果进程恰好在一次模型调用或文件写入后退出，新进程凭什么知道哪些事已经发生，哪些事仍待确认？**

[AgentSession 与中断实验](code.py) · [SessionManager](manager.py) · [恢复测试](../tests/test_session_manager.py)

## 1. 先确定恢复承诺

运行中的 Agent 同时持有历史、连接、回调、未完成的生成器和工具任务。保存这些对象既难以跨进程恢复，也无法回答一个更重要的问题：上一次请求是否已经产生了外部效果？

Pi 把会话建模为一组已提交的条目。新进程重建的是**下一步决策所需的上下文**。它会重新打开模型连接、装配工具和注册监听器。已经执行的命令、发出的网络请求和文件变更各自在外部世界留下结果。

![内存现场、会话日志和文件系统具有不同的生命周期，AgentSession 连接提交与恢复。](images/session.svg)

| 信息 | 如何处理 | 恢复后能知道什么 |
|---|---|---|
| 用户输入、完整助手消息、工具回执 | 按提交顺序写入 | 已经说过什么，哪些调用获得了结果 |
| 模型变更、系统分节、工具声明 | 记录元数据或补丁 | 过去使用了什么配置 |
| 增量文字、队列、订阅、连接 | 仅在进程内存在 | 启动后重新初始化 |
| 文件内容 | 留在原工作区 | 必须重新读取，日志只代表当时的观察 |

## 2. 谁负责决定提交时机

`Agent` 继续负责运行、取消和工具反馈。`AgentSession` 在消息完成时调用 `SessionManager`，并在请求前从日志重新投影。`SessionManager` 只管理条目、父指针、文件和索引，不知道如何调用模型。

```mermaid
sequenceDiagram
    participant A as Agent
    participant S as AgentSession
    participant M as SessionManager
    participant D as JSONL
    participant L as LLM
    S->>M: 初始化模型与系统状态
    Note over M,D: 尚无对话，只留在内存
    A->>S: 用户消息完成
    S->>M: append_message
    M->>D: 排他创建并写入积累的记录
    S->>M: 取活动路径上的投影
    S->>L: 发送请求
    alt 返回完整消息
        A->>S: 助手消息完成
        S->>M: 追加助手消息
        M->>D: 追加一行
    else 模型请求失败
        Note over M,D: 用户输入已经可以恢复
    end
```

S05 的普通订阅者出错只会记录日志。若用相同通道保存会话，磁盘写满时 Agent 仍可能继续执行写工具。因此，本章复用 [S08 的 `_emit` 与 `_commit`](../s08_context_engineering/code.py)，将存储放在普通观察者之前。沿着 [`AgentSession`](code.py) 的三个入口阅读。

```python
def _append(self, message: AgentMessage) -> None:
    self.manager.append_message(message)


@property
def history(self) -> list[AgentMessage]:
    return self.manager.messages()


def _request_history(self) -> list[AgentMessage]:
    return _recover(self.history)
```

**写入、读取、修复副本**各有边界。`message_end` 经过 `_append` 写原始记录。`history` 反映活动路径及有效的编辑。`_recover` 补齐缺失回执，只供本次请求和运行视图使用。`AgentSession._emit` 新增的职责很小，只在 `agent_start` 检查模型与思考级别元数据，其余事件继续交给 S08。

## 3. 读懂 JSONL 中的三个标识

下面是一份可独立解析的最小样本，省略了启动时通常先出现的配置条目。JSONL 每行一个 JSON 对象，文件整体没有外层数组。

```jsonl
{"type":"session","version":3,"id":"d109b8d0-e06d-4c50-a243-5474f9baa00a","cwd":"/work/demo","timestamp":"2026-05-01T09:00:00.000Z"}
{"type":"message","id":"e101acde","parentId":null,"timestamp":"2026-05-01T09:00:01.000Z","message":{"role":"user","content":"检查输入边界","timestamp":1777626001000}}
{"type":"label","id":"ff220011","parentId":"e101acde","targetId":"e101acde","label":"起点","timestamp":"2026-05-01T09:00:02.000Z"}
```

- **会话 ID** 标识一个文件代表的会话。文件头不参与父子链。
- **条目 ID** 标识一次追加。`parentId` 决定它属于哪条路径，`targetId` 则指出标签或编辑作用于谁。
- **工具调用 ID** 属于助手内容块及其回执。它与条目 ID 无关，同一条助手消息可以发起多个调用。

`type` 告诉存储层怎样解释一行。只有部分条目含有 `message.role`。把两者混成一个字段，就很难解释“给某条消息加标签，但不把标签当作用户输入”。

## 4. 为什么第一条输入决定是否创建文件

启动再立即退出的空会话不需要挤进历史列表。只收到一条用户输入、模型尚未回答的会话却很重要。例如你已经要求检查 `shipping.py` 并给任务取了代号，首个请求恰好超时。此时应能从原输入继续。

| 时刻 | 内存条目 | 文件变化 |
|---|---|---|
| 启动 | 文件头信息、可选设置 | 已分配路径，文件可能还不存在 |
| 第一条用户或助手消息 | 首次出现对话 | 排他创建，连同设置一次写入 |
| 模型逐字输出 | `partial` 更新 | 不追加草稿 |
| 完整助手消息提出读文件 | 助手消息已提交 | 先追加调用，再执行工具 |
| 读取完成 | 工具结果进入历史 | 按 S07 的提交顺序追加回执 |

首次写入用 `xb`。一旦文件已经存在，后续使用 `ab` 追加。若创建时同名文件已存在，不能把新历史接到不相关的旧会话上。此处的“落盘”指成功写入并关闭文件，没有为每条记录额外执行 `fsync`，不能保证突然断电时最后一条一定完好。

## 5. 恢复时先还原条目，再生成消息

打开文件后，`open` 逐行读取，重建 `by_id` 索引，把最后一条有效记录设为当前叶。`branch_path` 还原路径，`project` 选出当前上下文，最后由 S08 的转换器生成模型消息。S10、S11 将分别改变路径与投影。

| 条目 | 在会话中的用途 | 是否形成模型内容 |
|---|---|---|
| `model_change`、`thinking_level_change` | 恢复设置 | 否 |
| `message` | 已提交的消息或系统状态 | 依角色转换 |
| `custom` | 应用状态与展示数据 | 否 |
| `custom_message` | 可见或隐藏的自定义说明 | 是，即使 `display=false` |
| `label`、`context_edit` | 定位、替换或隐藏 | 自身不形成消息，编辑会改变目标的投影 |
| `compaction`、`branch_summary` | S11 才产生的两种摘要 | S11 负责解码，检查点可提供两条应用消息 |

本章的 [`project`](manager.py) 对每个条目保留 `source` 和 `messages`。元数据对应零条消息，普通对话对应一条。这样即使一条编辑隐藏了旧答案，仍能按来源定位原文。通过命令行重开带摘要的后续章节日志时，会按需使用 S11 的投影解码器。普通 S09 日志不加载它。

试着推演“勘误”如何保存。在项目根目录运行 `uv run python`，输入以下代码。

```python
from pathlib import Path
from s09_session_persistence.manager import SessionManager

m = SessionManager(Path.cwd())  # 省略会话目录，仅用内存
key = m.append_message({"role": "user", "content": "检查 10 元"})
m.edit(key, "检查 100 元")
assert m.by_id[key]["message"]["content"] == "检查 10 元"
assert m.messages()[0]["content"] == "检查 100 元"
m.edit(key, None)
assert m.messages() == []
```

同一目标以当前路径上最后一次编辑为准。替换保留消息角色和其他字段。隐藏记录只影响未来的投影，**原文仍留在日志中**，它也无法撤回已经发送给模型的内容。

## 6. 最危险的恢复窗口在工具执行之后

考虑一次 `write`。磁盘上的最后一条消息包含写入请求，却没有回执。根据日志，下面两件事都可能发生。

1. 进程在工具真正开始之前退出，文件还不存在。
2. 文件已创建成功，进程在回执提交前退出。

恢复时直接重放可能重复产生副作用。教程在请求副本中为缺失的调用 ID 补一条明确标记“结果未知”的失败回执，已完成的同批回执仍然保留。之后让模型重新核对工作区。若只是 S05 的正常取消，进程还活着，能拿到的实际结果会优先提交。

> 这是一条保守的恢复策略。日志与文件操作之间没有原子事务。它能避免自动重放，无法凭空还原未记录的结果。

## 7. 离线实验 · 让第一次请求失败

```bash
uv run python s09_session_persistence/code.py --demo --events
uv run pytest -q tests/test_session_manager.py
```

实验故意给第一次调用一个空脚本。注意时间顺序，先出现用户的 `message_end`，第一次模型请求随后失败。重新打开文件，末条消息为 `user`。第二个 Agent 调用 `continue_()`，没有第二次提交用户输入。

最终可见角色依次为 `system`、`user`、`assistant`、`toolResult`、`assistant`。用文本编辑器查看终端打印的文件，会发现实际条目更多。多出来的文件头和设置记录负责恢复环境。

## 8. 真实模型 · 在另一个进程继续

以下命令使用固定样例目录并开启只读策略，便于第二个进程按目录找到会话。

```bash
uv run python s09_session_persistence/code.py --workspace examples/workspace --read-only --prompt
uv run python s09_session_persistence/code.py --workspace examples/workspace --read-only --continue --prompt "刚才的讨论代号和临界值分别是什么？"
```

- `--continue` 查找指定工作区下最近修改的会话。没有匹配项会开始新会话。省略 `--workspace` 时按当前目录查找。上面两条命令都指定了同一个练习目录，因此第二次启动能找到第一次的会话。
- `--session "文件路径"` 精确恢复一个可信文件及其中的工作目录。若同时指定工作区，二者必须一致。可用 `--session-dir` 改变默认的 `.work/sessions/`，或用 `--no-session` 只保留内存日志。
- 交互命令 `/session` 显示文件与当前条目。`/continue` 处理尚未回答的输入或工具结果。**启动选项选择会话，交互命令继续任务。** `/reset` 创建新会话，保留旧文件。

未在命令行指定模型或提供方时，程序优先采用记录中受支持的模型服务与模型名。离线回放使用的 `scripted` 会回退到本次环境配置。API 协议和密钥由本次配置决定。日志不保存客户端密钥，但会保存系统文本、用户内容、工具参数和结果。只恢复可信文件，避免把会话目录置于允许工具读取的项目内。

## 9. 深入 Pi 源码 · 首次创建与失败回滚

[`AgentSession` 的事件处理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L1238-L1260) 先看是否收到 `message_end`，再按角色分派。普通消息走下面这条路径。

```typescript
entryId = this.sessionManager.appendMessage(event.message);
```

**观察者何时能读到新记录？** 在 [Pi 的会话事件处理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L1233-L1239)中，先通知扩展，再通知公共会话监听器，随后才处理持久化。此时 Agent 已有完整消息，但会话监听器不能据此断言 JSONL 已经写好。本教程沿用 S05 的一个订阅接口，把必须成功的提交放在普通观察者之前。这样可直接在回调里检查日志，代价是观察者要等待写入。移植到 Pi 时，应区分消息完成与持久化完成。

`custom` 消息走 `appendCustomMessageEntry`，保留自定义类型、界面可见性和附加数据。Python 的 `append_message` 在同一个入口分派这两种条目。这里还不能推断磁盘上一定有文件，因为真正决定首次写入的是下一层。

[`SessionManager._persist`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L1189-L1217) 在尚未写出历史时有两个关键操作。

```typescript
if (!this._hasConversation()) return;
const fd = openSync(this.sessionFile, "wx");
```

这是节选，中间省略了创建目录。`_hasConversation` 同时检查 `user` 与 `assistant`。只检查助手回复会丢掉第一次请求失败的用户输入。只检查数组非空又会制造大量空会话。

再看[追加失败的处理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L1220-L1235)。Pi 先把条目放入索引并移动指针，写入失败后撤销数组尾项、删除索引并恢复之前的叶。Python [`append`](manager.py) 交换顺序，先 `_flush(entry)`，再 `_index(entry)`。两者守住相同的约束：**未成功保存的记录不能成为之后记录的父节点。**

[旧格式迁移](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L287-L330) 还解释了为什么压缩点采用 ID。v1 的线性位置随复制和删减而变化。升级时先分配 ID、串接父指针，把 `firstKeptEntryIndex` 改成 `firstKeptEntryId`，再把旧 `hookMessage` 角色改成 `custom`。

教程将旧格式迁入新文件，保留原件。解析时坏行会警告并跳过，后续追加前补齐缺失的换行。遇到重复 ID、悬空父节点或未知版本则拒绝直接打开。文件大小检查可以发现一些过期写入，不能替代文件锁。只让一个进程写同一会话。本实现支持本教程涉及的文本记录，不保证可直接交换任意 Pi 会话。

## 10. 动手练习

把实验文件复制一份，只保留至第一条含工具请求的助手消息。恢复时为何不应写入一条声称“工具执行失败”的永久记录？

<details>
<summary>展开推理</summary>

缺少回执只能推出结果未知。永久写入一个猜测会混淆“当时执行了什么”和“为了继续请求补齐了什么”。对照 [`test_recover_missing_tool_results`](../tests/test_session_manager.py)，检查模型请求里多了一条失败回执，原始日志里仍只有已经收到的回执。

</details>

## 11. 小结

追加日志把“发生过什么”保存下来。每条记录还有一个暂时显得多余的字段 `parentId`。当下一次输入想从几轮之前重新开始，它就能区分物理写入顺序和对话顺序。

[上一章 · 上下文工程](../s08_context_engineering/README.md)　·　[下一章 · 会话树](../s10_session_tree/README.md)
