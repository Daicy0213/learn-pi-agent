# S10 · 会话树

[课程首页](../README.md)　/　[09 会话持久化](../s09_session_persistence/README.md)　/　**10 会话树**

**一段对话可以拥有多个未来。怎样让两条探索路径共享已经确认的证据，又不让一条路径里的推测混进另一条？**

[导航与分支实验](code.py) · [标签与复制](tree.py) · [终端命令](../src/mini_pi/session/cli.py) · [测试](../tests/test_session_manager.py)

## 1. 同一份日志中的两种顺序

追加日志有确定的物理顺序，最后写入的记录永远在文件末尾。但“最后写下什么”和“这次回答承接哪个问题”是两种关系。

Pi 在每个条目上保存 `id` 和 `parentId`，在内存里保留 `leafId`。从当前叶沿父指针回到起点，再把结果反转，就得到**活动路径**。父节点允许有多个子节点，所以一条历史可以从任意位置继续生长。

![两条分支共享一段历史，当前上下文取绿色路径，Fork 和 Clone 复制到不同边界。](images/tree.svg)

图中连线按历史生长方向绘制。磁盘上保存的指针从孩子指向父亲。图中的“当前叶”指当前选择的位置，即使它已有孩子，也可以被再次选中。

## 2. 用六个条目手算一次投影

| 写入次序 | ID | parentId | 内容 | 当前选择 F 时进入路径 |
|---|---|---|---|---|
| 1 | A | `null` | 用户提出目标 | 是 |
| 2 | B | A | 助手确认事实 | 是 |
| 3 | C | B | 用户要求第一种方案 | 否 |
| 4 | D | C | 助手提出方案一 | 否 |
| 5 | E | B | 用户改问第二种方案 | 是 |
| 6 | F | E | 助手提出方案二 | 是 |

D 与 F 最近的共同祖先是 B。选择 F 后，沿父指针得到 F、E、B、A，反转后是 A、B、E、F。只取前六行会错误地带上 C 和 D，只取最后两行又会丢掉 A 与 B。

[`path_to`](../s09_session_persistence/manager.py) 通过字典定位父节点。建立索引要遍历文件，耗时随总条目数增长。已经有索引时，选出一条路径只需访问该路径上的条目。这里说的是路径查找，不包括复制消息内容或编码请求的开销。

## 3. 导航和追加是两个操作

```mermaid
stateDiagram-v2
    state "当前叶 D" as AtD
    state "当前叶 B，文件未变" as AtB
    state "输入 C 已取回，尚未发送" as Draft
    state "追加 E，父节点为 B" as AtE
    state "当前叶 F，旧分支仍在" as AtF
    [*] --> AtD
    AtD --> AtB: 选择助手回答 B
    AtD --> Draft: 选择用户输入 C
    Draft --> AtB: 保留原文供修改
    AtB --> AtD: 无追加就重开旧文件
    AtB --> AtE: 发送改写后的输入
    AtE --> AtF: 提交完整助手消息
    AtF --> AtD: 再次选择 D
```

`branch(key)` 改变内存指针，下一次 `append` 才把选择写进一条新的父子关系。没有新增记录就退出，重新打开时会选择文件中最后一条有效记录。**仅浏览旧答案不会改变文件。** 追加标签、系统补丁或分支摘要也算新增记录。

当第一条记录的父节点为 `null` 时，导航到它之前意味着空路径。下一次输入可以成为新的根条目。由此，同一个会话文件也可以有多个没有父节点的起点。

[`SessionManager.branch`](tree.py) 只校验路径、移动叶节点。运行中的 Agent 还持有上一条路径的消息，因此 [`AgentSession.navigate`](code.py) 需要同步更新两处状态。关键片段如下。

```python
previous = self.manager.leaf_id
self.manager.branch(target)
try:
    self.restore(self.manager)
except Exception:
    self.manager.branch(previous)
    raise
```

S09 的 `restore` 先验证新路径能否转换为模型消息，成功后才重置运行视图。若遇到未知内容块，旧视图尚在，退回旧叶就能继续。若只换指针而不恢复视图，`/continue` 可能误用旧分支的末条消息。

## 4. 选中一个问题，为什么要退到它之前

假设 Agent 已经读过 `shipping.py`，确认恰好 100 元仍收运费。此时你问“给最小补丁”，拿到第一种方案后，又想从同一份证据出发研究测试。

- 选中**确认事实的助手回答**，活动路径包含该回答。直接输入“只设计测试”即可。
- 选中**给最小补丁的用户消息**，程序把它的文本取回，把指针移到它的父节点。改成“只设计测试”再提交，两个请求就拥有同一父节点。
- 选中**已经给出补丁的助手回答**，新问题会继承补丁内容。适合继续审查这一方案。

如果把用户原问题也留在上下文里再发送改写版，模型可能同时执行两项要求。Pi 的编辑器会填回旧文本。教程使用普通终端，打印“待修改（未发送）”，由读者输入修改后的文本。`custom_message` 采用相同的回退规则。

## 5. Branch、Fork、Clone 各复制什么

沿用 A 到 F 的例子，假定当前选择 F。

| 操作 | 生效范围 | 操作完成后继承的对话 | 原文件 |
|---|---|---|---|
| `/tree B` | 当前会话 | A、B | 只移动指针 |
| `/tree C` | 当前会话 | A、B，取回 C 的原文 | 只移动指针 |
| `/fork C` | 新会话 | A、B，取回 C 的原文 | 保留 |
| `/fork-at D` | 新会话 | A、B、C、D | 保留 |
| `/clone` | 新会话 | A、B、E、F | 保留 |

表中的字母代表实际条目 ID，使用时请替换为 `/tree` 打印的值。`/fork-at` 是教程暴露 Pi 运行时 `position: "at"` 的命令。Pi 交互界面的 `/fork` 默认从某条用户输入之前分出。

复制创建新的会话 ID。启用持久化时，文件头的 `parentSession` 指回原文件。继承的路径沿用已有条目 ID，便于追溯压缩边界和编辑目标。若新会话只有设置、尚无对话，本教程继续采用 S09 的延迟创建策略。

## 6. 为什么不能直接把路径上的行复制一遍

标签是独立条目，可以给另一条路径上的旧节点命名。设 A 是共同祖先，在 D 后面为 A 添加“已确认”标签，后来又在 F 分支把它改成“需复核”。现在复制 D 的历史，应看到 A 的最新标签，而非某一条路径碰巧经过的旧标签。

[`_copy`](tree.py) 按以下顺序处理。

1. 沿目标节点回溯，取得所需路径。移除历史标签条目，记录被移除节点之后的第一个保留节点。
2. 为保留条目重新连接 `parentId`。如果压缩点的 `firstKeptEntryId` 指向被移除的标签，也要把边界移到对应的保留节点。
3. 从会话的有效标签索引中选出仍属于新路径的目标，重新追加标签。目标已被排除的标签随之排除。

```python
from pathlib import Path
from s10_session_tree.tree import SessionManager

m = SessionManager(Path.cwd())
a = m.append_message({"role": "user", "content": "共同目标"})
tag = m.label(a, "已确认")
b = m.append_message({"role": "user", "content": "进一步约束"})
copy = m.clone()
assert m.by_id[b]["parentId"] == tag
assert copy.by_id[b]["parentId"] == a
assert copy.labels[a] == "已确认"
```

所以比较两份会话时，应该检查投影出的消息与有效标签。即使对话完全相同，重建的标签也可能使两个叶 ID 不同。

## 7. 离线实验 · 同一条事实的两种后续

```bash
uv run python s10_session_tree/code.py --demo
uv run pytest -q tests/test_session_manager.py tests/test_session_cli.py
```

先观察 `read` 的真实结果，随后程序生成 A 方案、取回旧问题、提交 B 问题。预期同时满足以下条件。

| 检查位置 | 结果 | 意义 |
|---|---|---|
| 导航后的当前叶 | 等于共同节点 | 旧问题还没有重新发送 |
| 当前路径是否含方案 A | `False` | B 的上下文没有继承 A |
| 重新打开原文件能否定位 A | `True` | 旧方案仍可找回 |
| 无标签的 Clone | 叶 ID 与当前节点相同 | 复制保留了业务条目 ID |

实验没有让模型自由选择工具。预设的是回答，路径构建和文件读写都由真实实现完成。

## 8. 真实模型 · 从同一段证据比较两种选择

```bash
uv run python s10_session_tree/code.py --workspace examples/workspace --read-only
```

1. 输入“读取 shipping.py，确认临界值的实际行为”。等到显示“空闲”，输入 `/tree`，记下最后一个助手节点的 ID。
2. 输入“给出最小补丁，不要写文件”。等回答完成后，用 `/tree` 找到这条用户输入的 ID。
3. 输入 `/tree 用户ID`。核对待修改文本，输入“先给出能发现问题的测试”。再次 `/tree`，比较两条用户输入的父节点。
4. 用 `/label ID 名称` 标注关键节点，`/label ID` 清除标签。运行 `/clone`，再用 `/session` 比较文件路径和工作目录。输入 `exit` 退出。

> **会话树没有文件快照。** 若在可写模式下让方案 A 修改过文件，方案 B 从同一目录读取到的是修改后的版本。想同时比较实际补丁，可以用两个独立工作目录分别运行。重新检查文件是验证当前状态最直接的办法。

## 9. 深入 Pi 源码 · 存储层与编辑器各决定什么

[`session-manager.ts` 的路径构建](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L390-L415)沿父节点访问索引，最后反转。它的 [`branch`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L1612-L1632) 校验 ID 后，核心操作只有这一句。

```typescript
this.leafId = branchFromId;
```

“修改原问题”属于交互语义，由 [`resolveTreeNavigationTarget`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L402-L410) 决定。对用户消息，函数返回两个互相独立的结果。

```typescript
return { newLeafId: entry.parentId, editorText: contentText(entry.message.content, "") };
```

`newLeafId` 决定下一次上下文。`editorText` 只供编辑器展示。即使被选中的用户消息恰好是当前叶，也需要退到父节点。[导航的提前返回判断](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L4228-L4252)因此同时检查目标 ID 与解析后的叶 ID。

对照 [`agent-session-runtime.ts` 的 Fork](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session-runtime.ts#L285-L341)。`position` 默认为 `before`，它要求选中用户消息。`at` 则直接选该条目本身。最后由 [`createBranchedSession`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L1671-L1751) 完成重连与标签重建。这也解释了[官方命令表](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/docs/sessions.md#L38-L48)中 Clone 的复制范围为什么是当前分支。

本教程复用已创建的 Agent 和工作区工具，导航后重建历史、清空队列，保持本次启动的模型与工具配置。Pi 还会协调运行时替换、扩展事件和编辑器状态。教程不实现这些界面与扩展生命周期。

## 10. 动手练习

从包含方案 A 和 B 的会话中复制 B。随后能否用 A 的节点 ID 跳到方案 A？如果在原会话中选中 A 之后立刻退出，重开又会选择谁？

<details>
<summary>展开答案</summary>

副本只包含 B 的祖先、当前路径与重建的标签。A 的专属条目不存在，需要重新打开原文件。原文件若只移动过指针，重开时选择最后追加的条目。若导航后又写过标签或摘要，最后追加的条目可能已经属于 A。

</details>

## 11. 小结

路径回答“哪些记录属于这次探索”。路径仍可能过长。下一章将保留树和原始证据，同时让当前请求只携带摘要与近期原文。返回另一个分支时，还可以选择带走这次探索的结论。

[上一章 · 会话持久化](../s09_session_persistence/README.md)　·　[下一章 · 上下文压缩](../s11_context_compaction/README.md)
