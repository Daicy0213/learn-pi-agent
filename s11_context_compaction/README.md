# S11 · 上下文压缩

[课程首页](../README.md)　/　[10 会话树](../s10_session_tree/README.md)　/　**11 上下文压缩**

**上下文窗口有限，任务却可以持续很久。怎样缩短下一次请求，又让模型知道哪些结论已经验证、哪些操作还要继续？**

[自动触发与压缩实验](code.py) · [预算、切点和摘要](compaction.py) · [检查点投影](projection.py) · [边界测试](../tests/test_compaction.py)

## 1. 把历史的长度与请求的长度分开

会话树解决了分支隔离问题。即使只看一条路径，一次长任务仍可能积累数百次工具调用。最近几条结果需要逐字保留，较早的尝试往往只需留下目标、约束、结论和未完成项。直接删掉开头会丢失用户最先给出的限制。

Pi 在原路径末尾追加一个**压缩检查点**。它同时保存历史摘要、当前系统状态和一个指向保留段起点的 ID。以后的请求可以从这里重建，原始条目仍在，旧节点依然可供导航。

![较早历史和本轮前缀交给摘要模型，主请求保留系统快照、最新摘要、近期原文和后续消息。](images/compaction.svg)

图中“摘要 LLM”和“主 LLM”表示两个调用目的。教程使用同一个 Provider 和模型。摘要请求不声明工具，也不会触发完整的 Agent Loop。

## 2. 预算包含三个不同的量

| 参数 | 本教程默认值 | 作用 |
|---|---:|---|
| `--context-window` | 128,000 | 本地用于计算阈值的窗口大小，应按实际模型设置 |
| `--reserve-tokens` | 16,384 | 到达窗口上限前留出的余量 |
| `--keep-recent-tokens` | 20,000 | 选切点时，近期原文希望保留的规模 |

自动压缩的判断可以写成下面这个不等式。

$$
\text{当前用量} > \text{窗口大小} - \text{预留量}
$$

例如窗口为 128,000，预留 16,384，阈值就是 111,616。恰好 111,616 时不触发，再多一个 Token 才触发。这里的 `keep` 不参与触发判断。它影响压缩后从哪里继续保留原文。

`--no-auto-compact` 禁止自动压缩和自动溢出恢复，仍可以用 `/compact` 手动执行。手动调用也要有可压缩的前文。若最近一段已经覆盖全部历史，继续强行总结没有收益。

> Pi 从当前模型配置读取窗口。教程为可复现实验给出可改的本地默认值。改动这个参数不会改变远端模型的真实容量，也不会改变服务自身的输出上限。

## 3. 什么时候相信服务报告的用量

最近一次有效助手响应通常已经包含了此前整次请求的输入与输出用量。把每次调用的 `usage` 累加会反复计算共同前缀。Pi 找到最后一个可信的用量作为起点，只对后续新增消息做估算。

```mermaid
flowchart TD
    P["从活动路径生成带来源的投影"] --> A{"有非零且正常完成的助手用量吗"}
    A -->|无| E["合并系统分节和工具，逐条估算"]
    A -->|有| B{"原始路径上，之后发生过编辑或压缩吗"}
    B -->|有| E
    B -->|无| C["服务总量 + 后续新增估算"]
    C --> D{"严格超过预留线吗"}
    E --> D
    D -->|否| K["沿用投影"]
    D -->|是| F["尝试寻找可用切点"]
```

`Usage.total` 优先使用非零的 `totalTokens`。缺失时将非缓存输入、输出、缓存读取与缓存写入相加。Chat 有些服务会把缓存命中计入输入总数，适配器要先扣除重叠的部分。最后一包可能只有统计信息，此时 `choices` 为空，仍需读取 `usage`。

假设上次请求报告 8,000 Token，之后收到一条估算为 600 的工具结果，又加了一条估算为 20 的系统补丁，当前估计为 8,620。只累加这次请求之后的新消息，避免把已经计入 8,000 的系统声明再算一次。若追加了 `context_edit` 把前面一大段内容替换掉，8,000 描述的请求已经过时，必须从当前投影重新估算。

**为何需要保留来源条目？** 重建投影时，最近的检查点被放到最前面。一条保留的旧助手消息在投影里排在摘要后面，在磁盘上却早于检查点。只有沿 `source.id` 回查原路径才能判断它的统计是否仍可用。

文本估算使用 JavaScript 字符串的 UTF-16 长度除以 4，再逐条向上取整。工具调用计入名称与紧凑 JSON 参数。系统状态包含分节和工具声明。被排除的命令计零。对中文、代码和不同分词器都存在误差。`/tokens` 分开显示可信用量和估算部分，便于判断数字从哪里来。

## 4. 安全切点为什么不能落在工具结果上

假设一次检查先读取 `shipping.py`，再解释边界。下表是为了手算而给出的估计量。

| 顺序 | 消息 | 估算 Token | 能作为保留段的首条可见消息吗 |
|---|---|---:|---|
| A | 用户说明目标 | 30 | 可以 |
| B | 助手确认限制 | 20 | 可以 |
| C | 用户要求检查文件 | 25 | 可以 |
| D | 助手发出 `read` 调用 | 15 | 可以 |
| E | 对应工具结果 | 800 | 不可以 |
| F | 助手解释结论 | 40 | 可以 |

把 `keep` 设为 500，从后向前累加。先拿到 F 的 40，加上 E 的 800 后达到目标。但以 E 开头会产生孤立的工具回执。Pi 选择**该位置或其右侧第一个合法切点**，这里是 F。若 F 还没有生成，右侧无候选，回退到最后一个合法点 D，保留 D 和 E。

这两个结果分别保留约 40 和 815 Token。`keep` 是选择边界的目标，不能保证精确长度。用户、助手、命令、可见自定义消息和分支摘要可以参与候选。系统补丁、独立的压缩检查点、工具结果不作为普通切点。

[`_cut`](compaction.py) 还会把切点紧邻的前置空投影条目一并保留，遇到压缩点或可见消息时停止。因此 `firstKeptEntryId` 可能指向一个标签，S10 复制会话时才需要修复标签边界。

## 5. 切在一轮中间时，怎样交代上半轮

如果保留段从 F 开始，只总结 A 和 B 会丢失当前请求 C。把 A 到 E 全部混成一段，又可能把上一项任务的结论和正在进行的工作混淆。Pi 回找本轮起点，分别处理两段。

| 摘要输入 | 此例范围 | 模型应保留什么 |
|---|---|---|
| 历史 | A、B | 目标、约束与偏好、进度、决策、下一步、关键上下文 |
| 本轮前缀 | C、D、E | 本轮原始请求、已取得的证据、理解剩余内容所需的细节 |
| 保留段 | F | 原文进入下一次请求 |

`prepare` 只返回计划，不调用模型。`compact` 按计划请求摘要，将两段文字与用量合并，全部成功后才追加检查点。历史为空时直接沿用前次摘要，只有前缀需要单独总结。没有可总结内容或者最后一条已经是压缩点时返回 `None`。

```python
from s11_context_compaction.compaction import Budget, prepare

plan = prepare(manager.branch_path(), Budget(keep=500))
if plan:
    print(plan.tokens, plan.first_kept)
    print("历史", len(plan.history), "本轮前缀", len(plan.prefix))
```

这段代码可插到 [`demo`](code.py) 第一次 `agent.compact()` 之前。实际文件很短，`keep=500` 很可能没有计划。换成实验使用的 `keep=1`，可以稳定观察轮内切分。

### 第二次压缩如何继承第一次的结果

上一次摘要作为 `previous-summary` 交给历史更新请求。新增历史仅从上一次保留段开始取。旧摘要不会同时作为一条普通对话再次输入。系统消息也不请模型重写，由检查点单独保留当前系统状态。

### 摘要模型究竟能看到多少工具输出

S02 的 `read` 每页最多返回 2,000 **行**或 50 KiB 正文。[Pi 的摘要序列化器](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/utils.ts#L94-L155) 另有一道限制。它把用户、助手、调用和回执整理成带来源的文本，不带思考块。**每条工具结果只取开头最多 2,000 个 UTF-16 单元**，超出部分附省略数。这个预算按回执单独计算，与 `read` 的行数上限无关。

例如，一条 3,000 个普通汉字的回执完全放得进读取工具的一页。主模型起初收到全文，压缩时摘要模型只看到前 2,000 个字和截断提示，原始 JSONL 中仍然有全部 3,000 个字。如果关键结论只出现在尾部，摘要可能遗漏它。让主模型在处理结果时明确记录关键证据，可以减少这种损失。分支摘要另有选择规则，见第 9 节。

### 哪些文件需要单独追踪

文件线索采用结构化累计。对可见调用提取 `read`、`edit`、`write` 的 `path`，也识别回执里已有的嵌套调用记录。读取和修改同一路径时只列入 `modifiedFiles`。有序列表既存入 `details`，又以 `<read-files>`、`<modified-files>` 附在摘要末尾。

文件清单来自**调用参数**，可能包含失败的写入尝试。核实是否成功，仍需查工具回执或读回文件。摘要也可能遗漏细节，原始记录必须可追溯。

## 6. 重新组装上下文，处理失败与溢出

[`project`](projection.py) 找到活动路径上最新的 `compaction`，按下列规则重建。

1. 从检查点取得 `systemMessage` 和 `compactionSummary`。
2. 从 `firstKeptEntryId` 开始取检查点之前的保留段。跳过已包含在快照里的旧系统消息。即使范围内还有旧检查点，也不再展开旧摘要。
3. 接上检查点之后的所有新条目，应用这一视图内各目标最新的 `context_edit`。后续系统补丁继续作用于快照。
4. 交给 S08 的请求变换和模型转换。文件中的历史没有被截短。

```mermaid
flowchart LR
    A["准备主请求"] --> B{"达到自动压缩条件"}
    B -->|是| C["尝试压缩并重新投影"]
    B -->|否| D["请求主模型"]
    C --> D
    D -->|完整回答| E["提交后再检查预算"]
    D -->|截断且带部分工具调用| T["交由 S04 生成失败回执"]
    D -->|上下文溢出或无部分消息的截断| F{"允许恢复且尚未重试"}
    F -->|否| X["报告错误"]
    F -->|是| H["记录失败尝试，追加隐藏编辑"]
    H --> I{"成功生成检查点"}
    I -->|是| D
    I -->|否| X
```

普通越线时，已经完整完成的回答不再重发。恢复路径则最多重试一次。若只剩一条超长输入，通常无法切到它后面，因为它还没得到回答。Pi 对尾部只有被隐藏的失败尝试和相关元数据的情况作特别处理，允许把该输入放进摘要。仅在输入后加一个标签并不满足此条件。

[`AgentSession.stream`](code.py) 只对明确的上下文溢出、未携带部分消息的输出截断尝试恢复。如果截断异常已经携带工具调用，则交回 S04 生成失败回执，避免重复请求工具。其他异常向上传递。Pi 还会结合实际模型、输出用量与结束原因判断截断是否可恢复。这里不实现完整厂商错误分类。摘要请求若本身超限、被取消、返回空文本或提出工具调用，均不提交半成品。已写下的失败尝试及其隐藏记录仍可检查。

## 7. 离线实验 · 观察三种摘要

```bash
uv run python s11_context_compaction/code.py --demo --events
uv run pytest -q tests/test_compaction.py
```

离线实验关闭自动压缩，把近期目标缩至 1，依次完成以下观察。

| 输出 | 怎样解释 |
|---|---|
| `历史与本轮前缀 2 3` | 首段是旧问题与回答，前缀是新问题、读取调用与回执 |
| `readFiles` 含 `shipping.py` | 文件信息从真实工具请求提取 |
| `增量请求包含旧摘要 True` | 第二次更新历史时带上了第一次摘要 |
| 原始条目多于投影消息 | 检查点只改变当前视图 |
| 切换后末项为 `branchSummary` | 带走离开路径的结论，不引入整段旧对话 |

`--demo` 中的模型文字是预设的。选择切点、拆分请求、落盘、重放和分支切换都走真实代码。要检查实际模型生成的摘要，继续下一节。

## 8. 真实模型 · 手动压缩和分支摘要

```bash
uv run python s11_context_compaction/code.py --workspace examples/workspace --read-only --keep-recent-tokens 1 --no-auto-compact
```

在交互终端逐条输入，等上一项结束再继续。

1. 输入“请记住代号白鹭，所有工作只分析不写文件”。用 `/tree` 记下这次助手回答的 ID。
2. 输入“读取 shipping.py，给出 99、100、101 元的实际运费”。运行 `/tokens`，查看实测用量和估算值。
3. 输入 `/compact 保留代号、边界证据与未验证项`，再次查看 `/tokens` 与 `/tree`。短对话压缩后可能反而更长，因为分节和摘要都有开销。
4. 追问“代号是什么，有哪个输入违反规则？”再输入 `/summarize ID 保留失败原因`，把 ID 换成第一步的助手节点。用 `/session` 查看文件位置，核对最新条目的 `parentId` 与 `fromId`。
5. 输入 `exit` 结束。若想独立观察自动判断，可用下面的离线断言验证阈值两侧，无需发出超长请求。

```python
from s11_context_compaction.compaction import Budget

budget = Budget(window=1000, reserve=200, keep=100)
assert not budget.should_compact(800)
assert budget.should_compact(801)
```

真实运行默认使用环境中的 DeepSeek。一次手动压缩可能产生两次模型请求，分支摘要也可能产生额外费用。实际项目请恢复合适的 `keep`，实验值 1 只为稳定触发切分。

## 9. 深入 Pi 源码 · 两类摘要使用不同的选择策略

[`shouldCompact`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/compaction.ts#L264-L270) 在开关检查后做严格比较。

```typescript
return contextTokens > contextWindow - settings.reserveTokens;
```

而[选切点](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/compaction.ts#L791-L858)在反向累加**达到**目标时就停止。下面这一句决定了遇到大型工具回执时向哪一侧寻找合法边界。

```typescript
cutIndex = cutPoints.find((candidate) => candidate >= i) ?? cutPoints[cutPoints.length - 1];
```

这两处一个用 `>`，一个用 `>=`，服务于不同问题。后续的[压缩准备](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/compaction.ts#L861-L925)分离历史和前缀，[生成阶段](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/compaction.ts#L978-L1046)单独总结前缀并合并用量。[投影估算](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/compaction.ts#L226-L261)还会追踪用量的来源条目。

分支摘要处理另一种信息损失。设两条路径共享 A、B，旧叶是 D，新目标是 F。旧路径多出的 C、D 将从下一次请求中消失。Pi 从两条路径最深的共同祖先之后取出 C、D，再按时间正序总结。若选中的是用户消息，S10 已把目标移到它之前，这条用户消息也在离开范围内。

| 维度 | 上下文压缩 `compaction` | 分支摘要 `branch_summary` |
|---|---|---|
| 目的 | 缩短同一条路径的请求 | 向目标路径带去探索结论 |
| 输入 | 最新投影中保留段之前的内容 | 离开的路径，按最近优先装入预算 |
| 工具结果 | 可作为证据进入摘要 | 跳过回执，保留相关助手调用 |
| 新条目的父节点 | 原来的当前叶 | 导航解析后的目标节点 |
| 还原依据 | `firstKeptEntryId` 与系统快照 | `fromId` 指向离开的旧叶 |

[分支选择](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/branch-summarization.ts#L115-L184)与[分支预算](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/branch-summarization.ts#L204-L261)还保留了两项细节。先从已有的分支摘要继承文件记录，再从新到旧选择消息。遇到放不下的旧摘要且已经用掉的预算不足 90% 时，仍尝试带上这一份摘要，然后停止。输出前恢复时间正序。摘要失败时保留原叶，不把一次失败的导航写入历史。

最后看 [`session-manager.ts` 的回放条件](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L499-L511)。

```typescript
if (foundFirstKept && !(entry.type === "message" && entry.message.role === "system")) {
    contextEntries.push(entry);
}
```

跳过旧系统消息与 S08 的正文追加语义直接相关。假设保留段里有正文“乙”，检查点已保存“甲、乙”，检查点后又追加“丙”。再次回放“乙”会得到“甲、乙、乙、丙”。[`projection.py`](projection.py) 只排除检查点之前保留段中的系统消息，后来的“丙”仍会生效。[跨章实验](../tests/test_context_progression.py) 从 S09 写入开始，经 S10 克隆、S11 压缩和重开，核对正文与原文件。

进一步核对[检查点与保留段的拼接](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L476-L514)、[旧检查点的抑制](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L546-L576)和[溢出后的单次恢复](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L3244-L3288)。这些约束共同决定一次压缩后下一次请求能看到什么。

## 10. 动手练习

把第 4 节的 F 删除，将 `keep` 设为 500。随后加回 F，再把 `keep` 改成 850。两次切点分别在哪里？若在摘要生成第二段时取消，第一段会不会单独落盘？

<details>
<summary>展开答案</summary>

第一次只剩 D 可以承接 E，保留 D 和 E。第二次从末尾累加，F 和 E 合计 840，加入 D 后达到 855，仍选 D。分段生成只有一个提交点，第二段未完成就不会追加检查点。可以对应运行 [工具边界与失败提交测试](../tests/test_compaction.py)。

</details>

## 11. 第三阶段回顾

S08 决定一次模型请求如何表达信息。S09 保存已提交的事实。S10 从日志中选择一条路径。S11 再从这条路径构建适合当前窗口的视图。定位“模型为什么忘了某件事”时，可以依次检查原始条目、当前叶、最近检查点和最终请求，找出信息在哪一层被排除或改写。

[上一章 · 会话树](../s10_session_tree/README.md)　·　[课程首页](../README.md)　·　[设计取舍](../docs/design-decisions.md)　·　[下一章 · Skills](../s12_skills/README.md)
