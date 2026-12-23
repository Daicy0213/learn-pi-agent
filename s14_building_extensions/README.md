# S14 · 编写扩展 · 权限、计划与 Subagent

[课程首页](../README.md)　/　第四阶段 · 极简核心与可扩展架构　/　**S14**

> **如何让同一个 Agent 在调查、执行和委派之间切换，同时让每一步的权限与状态都可解释？**

[权限与计划](code.py) · [子任务调度](subagent.py) · [子进程入口](worker.py) · [验证测试](../tests/test_mini_pi.py)

## 1. 三个相似的需求，三个不同的决定

用户说“先给方案”，希望控制整个阶段的行动范围。用户说“写入前问我”，希望逐次审批具体操作。用户说“另外找人复核”，希望把独立问题交给拥有新上下文的工作者。这些需求都能改变 Agent 的行为，但发生的时刻不同。

| 需求 | 决策点 | 能验证的证据 |
|---|---|---|
| Plan Mode | 构建下一次运行的工具集合时 | 声明中是否还存在写工具 |
| Permission Gate | 一次调用已经解码并校验，尚未执行时 | 哪一项请求得到了许可 |
| Subagent | 父循环把任务作为一次工具调用提交时 | 子进程能看到哪些消息和工具 |

## 2. 三个扩展放在哪里

![父会话通过活动工具控制计划阶段，执行前按次审批写入，子进程拥有独立角色和只读工具。](images/policies.svg)

先读 [policies()](code.py)。它登记 `subagent`，实例化 `Plan`，按需安装 `PermissionGate`。三者无需改写 `run_loop`。S13 的注册表为它们提供不同的接入点。

> [!IMPORTANT]
> 默认保留前面章节的受限文件工具和命令集合。`--permission-gate` 才会逐次确认内置 `write`、`edit`，`--demo` 为展示拒绝会自动启用它。任意 Python 扩展拥有进程权限。这里没有实现操作系统级隔离。

## 3. 审批必须绑定到哪一次操作

如果只保存一个 `approved = True`，下一次请求可能意外沿用上一次授权。若在执行器里再次调用 `input()`，终端主循环也在等输入，两个读取者可能抢走对方的命令。

本章用一个等待结果的 `asyncio.Future` 连接终端与执行器。每次出现待审批调用都生成新的本地编号，终端打印实际工具和参数。`/approve 3` 只能解开正在等待的第 3 次审批。

```python
self.pending = asyncio.get_running_loop().create_future()
try:
    async with asyncio.timeout(60):
        approved = await self.pending
    return None if approved else "用户未批准本次写入。"
finally:
    self.pending = None
```

完整的 [PermissionGate.check](code.py) 还处理超时。`decide` 检查编号和完成状态，`close` 对尚未批准的请求返回拒绝，并关闭后续审批入口。`/abort` 取消正在等待的任务。执行器只对获准的调用启动写入。

| 输入或状态 | 结果 |
|---|---|
| 过期编号、重复提交 | 报错，不能批准其他请求 |
| `/deny 编号`、等待 60 秒、退出 | 返回失败回执 |
| `--prompt` 或离线回放且启用审批 | 没有交互确认渠道，直接拒绝 |
| `--read-only` | 宿主在询问权限扩展之前已经拒绝写入 |

## 4. 计划模式如何收窄模型可见的能力

`Plan._activate` 从完整工具表出发。计划阶段只选 `pi.readable` 中的工具。`write` 和 `edit` 不出现在模型的声明中，即使收到伪造请求，S02 的查表也会失败。`guard` 在工具被意外重新加入时提供第二次检查。

```mermaid
stateDiagram-v2
    [*] --> Normal
    Normal --> Planning: /plan on
    Planning --> Planning: 读取证据并生成编号步骤
    Planning --> Executing: /plan execute
    Executing --> Executing: 提交部分完成标记
    Executing --> Normal: 全部步骤有完成标记
    Planning --> Normal: /plan off
    Executing --> Normal: /plan off
```

切换只能在空闲时发生。原因是 S07 会在本次运行开始时生成工具声明。如果在一批调用中途换掉工具，模型看到的声明和执行器实际查到的能力就可能来自不同版本。

`/plan execute` 只切换阶段。用户下一次输入才触发执行，执行阶段仍受宿主只读策略和逐次审批约束。

## 5. 如何跨会话恢复进度

模型在计划阶段返回每行一个的编号步骤。扩展只检查成功结束的最终助手消息。执行阶段用 `[DONE:1]` 表达已完成步骤。重复标记去重，超出范围的标记被忽略。

```python
pi.save("plan", {"mode": "execute", "steps": ["读取源码", "增加测试"], "done": [1]})
```

这是日志里 `custom` 条目的数据形状。`/tree`、`/fork`、`/reset` 或重新打开文件会改变活动路径，`session_start` 再从当前分支恢复状态。临时计划说明由 `context` 在请求时加入，切换阶段后旧说明不再注入。

**完成标记只表达模型的自述。** 如果第二步要求增加测试，应该继续检查文件差异、测试结果和失败回执。审批通过也不能证明写入成功。

## 6. Subagent 怎样成为一个工具

[SubagentTool](subagent.py) 为 S02 的 `Tool` 覆写 `parameters` 与 `validate`，支持三种结构。`unpack` 先验证整批任务，再启动任何一个子进程，避免最后一项参数错误导致前几项已经开始计费。

| 参数 | 调度策略 | 依赖关系 |
|---|---|---|
| `agent` 和 `task` | 单个工作者 | 只收到指派给它的任务 |
| `tasks` | 最多四项，两项并发 | 按输入顺序返回，失败取消同组其他任务 |
| `chain` | 最多四项，串行 | `{previous}` 仅替换为上一步返回的摘要和统计 |

```json
{
  "chain": [
    {"agent": "scout", "task": "读取 shipping.py 并定位比较条件"},
    {"agent": "reviewer", "task": "基于以下证据复核整数边界 {previous}"}
  ]
}
```

`child` 使用固定的 Python 模块入口，通过标准输入传递结构化任务。没有把模型提供的字符串拼入 Shell。只有真实调用才给子进程传递选定服务的凭据，凭据不出现在命令参数或工具回执中。

[worker.py](worker.py) 新建一个 `Agent`，只注册 `read`，用 `scout` 或 `reviewer` 的指令和一条任务开始。它不打开父会话日志，也不安装 `subagent`，因此不会递归委派。每项最多四轮、90 秒，回答保留前 4,000 个字符。父任务取消时终止并等待回收子进程。

## 7. 实验 · 分别检验三类控制

```bash
uv run python s14_building_extensions/code.py --demo
uv run python s14_building_extensions/code.py --read-only --prompt
```

第一条真的创建子进程，父子模型都使用预设响应。先核对 `scout · 2 轮`，再比较计划与执行两个工具列表，最后确认 `note.md` 不存在。第二条使用真实模型，父子请求分别计费。请查看子任务回执中的工具使用记录。

在可供练习的目录启动交互。以下命令默认操作当前目录，若批准写入会创建真实文件。

```bash
uv run python s14_building_extensions/code.py --permission-gate --plan
```

1. 输入「只制定两步计划，先查看当前目录，再创建 notes.md，按 1. 和 2. 分行」。等待 `[空闲]` 后输入 `/todos`。
2. 有编号步骤后输入 `/plan execute`，再输入「请执行计划」。如果模型未生成可解析的编号步骤，可要求它按指定格式重写。
3. 看到待审批编号后输入 `/deny 1`，编号以实际输出为准。检查文件是否存在。若再次请求，旧编号无法批准新调用。

## 8. 哪些内容真正隔离了

| 资源 | 是否共享 |
|---|---|
| 消息历史、上下文窗口、轮数预算 | 每个子任务独立 |
| 文件系统 | 共用工作目录，子任务公开的工具仅允许读取 |
| 模型服务 | 共用选定服务的账户和模型，单独产生请求 |
| 会话扩展与审批 | 子进程不继承父扩展，使用自己更小的注册表 |

Python 的 `-I` 收窄解释器导入来源，不限制系统调用。子进程仍然具有系统账户权限。运行不可信代码时还要考虑文件、进程、网络和凭据的隔离，详见 [Pi 的安全说明](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/docs/security.md#choose-how-to-run-pi)。

## 9. 对照 Pi 源码 · 示例扩展为何放在核心之外

[Permission Gate 示例](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/permission-gate.ts#L9-L30)在 `tool_call` 识别特定 Bash 命令，无法交互时拒绝，其他情况调用 UI 让用户判断。本教程的 Bash 已限制为三种只读命令，因此把同一决策点用于写入，保留无界面拒绝的行为。

[官方 Plan Mode](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/plan-mode/index.ts#L81-L131)在首次切换时记下活动工具，之后恢复原集合。

```typescript
toolsBeforePlanMode = pi.getActiveTools();
pi.setActiveTools(getPlanModeTools(toolsBeforePlanMode));
```

这两句取自同一函数的不同位置。若退出计划时直接启用所有默认工具，用户启动时的限制就会丢失。S15 将在绑定前限制全集，并用回归测试证明切换不能突破它。官方还在[计划完成与 UI 选择](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/plan-mode/index.ts#L245-L306)中提供继续、修改与执行选项，课程用文字命令替代界面选择。

[官方 Subagent 示例](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/subagent/index.ts#L340-L385)构造独立的 Pi 进程，配置 JSON 输出与 `--no-session`。看[串行链的实现](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/subagent/index.ts#L662-L715)时，注意显式的数据传递。

```typescript
const taskWithContext = step.task.replace(/\{previous\}/g, previousOutput);
```

如果没有占位符，依次运行也不会自动继承上一项历史。教学版固定两个只读角色，用一份 JSON 结果代替完整事件流。官方还支持文件定义的角色和更丰富的输出、用量与进度。

## 10. 动手练习

把 `chain` 的第二项改成“重新独立审查 shipping.py”。再将 `chain` 改成 `tasks`。两次的输入相同，耗时和失败传播有什么变化？

<details>
<summary>对照调度器</summary>

去掉占位符后两个任务的数据不再相互依赖。并发可能缩短等待时间，但会同时占用模型配额。串行任务中第一项失败，第二项不会启动。并行任务发生异常时，另一项可能已发出请求。运行 `uv run pytest -q tests/test_mini_pi.py -k "gate or plan or batch or cancellation"` 验证。

</details>

## 11. 第四阶段回顾

技能控制知识何时进入上下文，扩展提供介入点，权限、计划和子任务各自定义策略。下一章将把这些组件组合成同一个可以交互、恢复和嵌入的应用。

[上一章 · 扩展系统](../s13_extension_system/README.md)　·　[课程首页](../README.md)　·　[下一章 · 组装 Mini Pi](../s15_mini_pi/README.md)
