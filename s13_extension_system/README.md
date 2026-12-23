# S13 · 扩展系统

[课程首页](../README.md)　/　第四阶段 · 极简核心与可扩展架构　/　**S13**

> **怎样让开发者改变 Agent 的行为，同时保持循环、模型协议和会话格式稳定？**

[注册与分发](code.py) · [扩展会话](session.py) · [EventBus](events.py) · [独立扩展示例](examples/line_count.py) · [执行器](../s07_tool_execution/executor.py) · [验证测试](../tests/test_resources.py)

## 1. 先辨认谁能发起一次动作

同一个功能往往有三种入口。人希望直接执行一条命令，模型需要根据任务决定是否请求工具，宿主还可能希望每次调用都先经过检查。如果把三类入口都写进 Agent Loop，循环就要认识每一项业务规则。

Pi 的扩展机制让业务代码在启动时登记能力，在运行时由负责该环节的组件调用。设计一个扩展接口时，最关键的问题是**谁发起、回调何时执行、返回值能否影响下一步**。

## 2. 注册与执行发生在不同位置

![本地命令、模型工具和事件回调在同一注册表装配，分别接入会话树、工具执行器和请求副本。](images/extensions.svg)

| 接口 | 调用方 | 能看到什么 | 返回的影响 |
|---|---|---|---|
| `register_command` | 终端用户 | 命令参数和扩展持有的会话 | 可以修改本地状态，通常不请求模型 |
| `register_tool` | 模型提出请求，宿主执行 | 已通过校验的参数 | 产生关联调用 ID 的回执 |
| `pi.on` | 宿主的某个生命周期节点 | 对应事件或请求副本 | 取决于该事件的契约 |
| `pi.events.on` | 另一个扩展调用 `emit` | 频道的自定义数据 | 接收通知，返回值不参与决策 |

S12 的技能描述会进入模型上下文。Python 扩展还拥有宿主进程的执行权限。**只加载你已审查的扩展文件**。本章通过 `--extension` 明确指定文件，无论有没有 `--read-only`，导入阶段都可以运行 Python。

## 3. 从一个扩展的使用端读起

先看 [review()](code.py)，把实现折叠成几次登记。

```python
pi.register_tool("outline", tool, read_only=True)
pi.register_command("focus", focus)
pi.on("context", inject)
pi.on("tool_result", source)
```

`outline` 读取工作区内不超过 64 KiB 的 Python 文件，用 `ast.parse` 提取顶层函数、异步函数和类的行号。解析语法树不会运行被检查文件里的代码。`/focus` 保存审查重点。`inject` 在每次请求前读出它。`source` 给大纲增加来源文件名。

模型能请求 `outline`，但它不会从工具列表中看到 `/focus`。把命令注册为工具就等于允许模型主动修改审查重点，这个变化值得单独决定。

### 三种“事件”分别给谁用

S04 的 `agent.subscribe` 让终端观察运行。S13 的 `pi.on` 在宿主定义的节点登记处理函数，某些节点可以改变结果。还有一类信息只对扩展彼此有用。例如，统计模块想知道大纲工具成功处理了哪个文件，无需让循环新增一种事件，也无需给模型增加一段对话。

![宿主的生命周期钩子、扩展间的频道和进入下一次请求的数据](images/channels.svg)

[`review`](code.py) 在成功处理大纲结果时广播 `review:outline`。[`line_count.py`](examples/line_count.py) 订阅这个频道并用 `/outline-info` 显示本进程累计次数。同时，它用 `tool_result` 给回执附上定义数量。这两个动作走不同通道。

```python
seen = []
off = pi.events.on("review:outline", lambda info: seen.append(info["id"]))
pi.events.emit("review:outline", {"id": "ast", "path": "shipping.py"})
off()
pi.events.emit("review:outline", {"id": "second", "path": "shipping.py"})
assert seen == ["ast"]
```

阅读 [`EventBus.emit`](events.py) 时关注三个细节。分发开始时复制监听列表，回调内部退订不会改变本批次的接收者。某个回调失败会记录错误，其余订阅者继续。异步回调由事件循环调度，发布方不会等待授权结果。若下一步依赖批准与否，就要使用能够等待返回值的 `tool_call`。

## 4. 从注册表走到真正的执行器

[Extensions](code.py) 先收集工具和回调，最后才 `bind()`。这样宿主有机会在开放工具之前处理名字冲突、全局限制和会话恢复。

```mermaid
flowchart TD
    A["加载可信扩展"] --> B["登记命令、工具、事件处理函数"]
    B --> C["绑定到当前会话"]
    C --> D["交互入口处理本地命令"]
    C --> E["S08 请求副本交给 context"]
    C --> F["S07 执行器等待 tool_call"]
    F -->|拒绝| G["带原调用 ID 的失败回执"]
    F -->|允许| H["工具执行并触发 tool_result"]
    G --> I["S09 提交消息"]
    H --> I
```

普通的 `tool_execution_start` 用来通知观察者。S07 在发出通知之后才校验参数，不能把“看见开始事件”解释成“工具已经获准”。真正的决策点在 `validate_call` 之后，工具执行之前。

```python
if before and (reason := await _resolve(before(call))):
    return reason
for handler in tuple(self.handlers["tool_call"]):
    reason = await _resolve(handler(deepcopy(call)))
    if isinstance(reason, dict):
        if not reason["block"]:
            continue
        return str(reason.get("reason") or "扩展拒绝了调用。")
    if reason:
        return reason
```

上面简化了类型检查和只读判断。Python 回调可以返回拒绝理由，也可以按 Pi 的契约返回 `{"block": False}` 让后续检查继续。不能把一个非空字典直接当作拒绝。`before` 是装配前已经存在的宿主策略。先保留它，才能确保安装扩展不会取消 `--read-only`。处理函数拿到参数副本，能够拒绝，无法通过修改字典偷偷替换原调用目标。这里的 `await` 将为下一章的人工确认留下时间。

### 从输入走到运行结束

S12 提供的 [`App.prepare_input`](../s12_skills/cli.py) 负责命令优先级与文本展开。本章在 [`add_options`](code.py) 选择 [`ExtensionSession`](session.py)，由 `bind` 把各个处理函数接到实际入口。S12 的独立程序仍直接使用 S11 会话。

```mermaid
flowchart TD
    A["终端输入"] --> B{"已注册的本地命令"}
    B -->|是| C["执行命令"]
    B -->|否| D["input · 按顺序读取或改写文本"]
    D -->|handled| X["已由扩展处理，结束"]
    D -->|继续| E["展开 Skill 与模板"]
    E --> F["before_agent_start · 为新任务准备附加消息"]
    F --> G["agent_start · 提交初始用户消息和附加消息"]
    G --> H["context · 处理对话副本"]
    H --> I["context_with_system · 处理完整副本"]
    I --> J["S08 转换并调用 LLM"]
    J -->|请求工具| K["tool_call → 执行 → tool_result"]
    K --> L["提交回执并发出 turn_end"]
    L --> H
    J -->|最终回答| M["turn_end → agent_end"]
```

**一次新任务和一次模型请求的频率不同。** `input` 可以返回 `{"action": "transform", "text": "..."}` 将改写交给后续处理器，或返回 `{"action": "handled"}` 消费输入。`before_agent_start` 在新任务开始前取得展开后的文本，返回的 `message` 以 `custom_message` 写在用户输入之后，`systemPrompt` 只影响本次运行的请求。工具回访只重复请求阶段，`/continue` 不重新提交原来的附加消息。嵌入应用直接调用 `agent.prompt` 时，参数已经是任务文本，会跳过 CLI 的输入展开。

## 5. 不同事件需要不同的组合规则

假设两个扩展同时关心一次操作。第一个要阻止写入，第二个要给成功回执加文件名。这两个回调的顺序和含义并不相同。

| 事件 | 本章的组合方式 | 出错时 |
|---|---|---|
| `input`、`before_agent_start` | 前者串联改写或消费，后者按注册顺序收集附加消息 | 非法结果会阻止本次任务 |
| `session_before_tree`、`session_tree` | 前者可返回 `{"cancel": True}`，后者在叶节点成功改变后收到新旧 ID | 前置检查异常阻止切换，后置观察异常记录后继续 |
| `session_start`、`session_shutdown` | 启动及恢复时同步重建状态，关闭时等待通知并解除订阅 | 恢复失败向上传递，退出通知彼此隔离 |
| `tool_call` | 按注册顺序，第一条拒绝理由立即结束检查 | 拒绝执行并产生失败回执 |
| `tool_result` | 将上一个回调的结果传给下一个，检查 ID | 报告回执处理失败，已发生的副作用保留 |
| `context` | 只处理对话，允许就地编辑请求副本或返回新列表 | 停止发送，避免错误投影 |
| `context_with_system` | 看到包含系统状态的副本 | 仍经 S08 的协议配对校验 |
| `message_end`、`agent_end` 等 | 旁听 S04 事件 | S13 逐个记录异常，其余回调继续 |

### 对话裁剪后，系统规则由谁保留

假设原始位置为 `[系统甲, 用户 A, 系统乙, 用户 B]`。普通 `context` 只收到 `[A, B]`。每个回调返回后，宿主立即恢复系统状态。

| 普通处理函数的动作 | 下一个 `context_with_system` 看到的内容 |
|---|---|
| 仅原地修改 A 的正文，或返回同一组对象的浅拷贝 | `[系统甲, 修改后的 A, 系统乙, B]` |
| 删除 A，只保留 B | `[回放甲和乙的头部, B]` |
| 插入一条审查重点 | `[回放甲和乙的头部, 审查重点, A, B]` |

判断依据是长度与逐项对象身份。若对话结构未变，保留原位补丁可维持已有前缀。若删掉了旧消息，回放头部能保住原本由这些位置声明的工具和指令。`context_with_system` 直接看到完整副本，只有确实要改写系统状态时才使用。移除头部会收到警告。

强制覆盖的系统指令仍由 `--force-system-prompt` 在最后应用。`--show-context` 预览初始系统指令，无法预览用户下一次提问引起的所有动态变换。

## 6. 扩展状态为什么要区分路径和请求

```python
pi.save("review.focus", "优先核对比较符")
text = pi.state("review.focus")
```

第一次调用在 [SessionManager](../s09_session_persistence/manager.py) 中追加 `type="custom"` 的记录。第二次从当前叶节点沿祖先回查，遇到相同 `customType` 就返回它的副本。另一个分支中更新得更晚的值不会干扰当前路径。

| 数据 | 写入 JSONL | 自动进入 LLM 请求 |
|---|---|---|
| `custom` 状态 | 会话落盘后保留 | 否 |
| `custom_message` 应用消息 | 是 | 由 S08 转成用户消息 |
| `context` 临时增加的内容 | 不改变原始日志 | 本次有效 |

`/focus` 展示了这三个步骤中的两个。保存状态后，每次 `context` 注入一条临时说明。若撤销重点，下一轮不再注入它。模型以前生成的回答仍可能提到旧重点。没有提交过用户或助手消息时，S09 的延迟首写也适用于扩展条目。

## 7. 实验 · 在循环之外增加功能

```bash
uv run python s13_extension_system/code.py --demo
uv run python s13_extension_system/code.py --demo --extension s13_extension_system/examples/line_count.py
uv run python s13_extension_system/code.py --read-only --prompt
```

前两次使用相同的离线模型。留意 `频道通知` 和 `会话结束，解除订阅`。前者发生在大纲处理期间，后者发生在应用退出时，均不会作为用户消息送给模型。第二次在 `shipping.py` 和 `4 shipping_fee` 后多一行 `定义数量 1`，回执 ID 仍为 `ast`。[独立文件](examples/line_count.py)只导出一个 `register(pi)` 函数。它没有重新实现循环，也没有改动原工具。

```bash
uv run python s13_extension_system/code.py --workspace examples/workspace --read-only
```

依次输入 `/focus 检查临界值`、`用 outline 定位函数并解释行为`、`/tree`。再输入 `/focus -` 清空重点。用 `/session` 找到日志，检查其中的 `custom` 条目和原始用户消息。命令直接由本地处理，普通问题才会触发真实模型调用。

## 8. 为什么没有自动发现所有 Python 文件

Pi 有[扩展加载器](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/loader.ts#L694-L747)和项目资源信任流程。教学版选择显式文件和同步的 `register(pi)`。`runpy.run_path` 执行整个文件，连预览和离线回放也会加载明确指定的扩展。`--trust-project` 允许加载项目技能与配置，不自动运行项目里的 Python。

本章按注册时的名称拒绝冲突，绑定后不再新增工具。Pi 还支持运行时能力更新、更完整的错误报告与 UI 事件。需要动态卸载时，必须明确已有工具调用、旧回调和会话状态如何交接。

## 9. 对照源码 · 拒绝和改写为何分成两个接口

[Pi 的 AgentSession](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L741-L791)将 Agent Core 的执行前后回调交给扩展运行器。在 [emitToolCall](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/runner.ts#L1262-L1281) 中，以下判断决定是否继续询问其他处理函数。

```typescript
if (result.block) {
    return result;
}
```

[emitToolResult](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/runner.ts#L1203-L1259)则会逐字段合并内容、详情和错误状态。假如一个处理函数修改了正文，旧的结构化结果可能已经不匹配，Pi 还需要考虑是否清理它。课程只处理文本，用完整的 `ToolResult` 替换，同时锁定原始 ID。如果已有 S07 处理器返回 `Outcome`，改写文本仍会保留宿主的 `terminate` 决定。

[emitContext](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/runner.ts#L1314-L1378)先复制消息，再将系统状态与对话分开处理。再看 [`restoreSystemMessages`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/runner.ts#L280-L302) 的提前返回条件。

```typescript
if (sameMessages(returned, visible)) return current;
const head = getCurrentSystemMessage(current);
```

这就是上一节的两种情况。Pi 报告处理异常后继续分发。教程对变换异常采用停止发送的策略，避免把本应被筛掉的内容提交给模型。对普通观察者则逐个隔离异常。

[`createEventBus`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/event-bus.ts#L12-L32) 用 `emitter.on` 订阅，并返回 `() => emitter.off(channel, safeHandler)`。返回的是撤销本次注册的函数。对照 [`emitInput`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/runner.ts#L1538-L1578) 与 [`emitBeforeAgentStart`](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/runner.ts#L1440-L1488)，后两者需要等待并解释处理结果。本章还保留了一个实现差异，Python 的恢复接口是同步的，首次绑定和恢复路径都触发 `session_start`。这里没有完整复刻 Pi 的所有会话事件和 UI 回调。

Claude Code [公开的 PreToolUse 协议](https://code.claude.com/docs/en/hooks#pretooluse-decision-control)也提供执行前决策。一个外部命令可以返回这样的 JSON。

```json
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "生成文件只允许通过生成器修改"
  }
}
```

两个接口都让宿主在执行前读取决策。Pi 的进程内回调可直接复用会话对象，外部命令接口需要把决策编码为进程间可传输的数据。这里只比较公开契约。

## 10. 动手练习

在示例扩展里追加一个 `tool_call` 回调，遇到 `outline` 时返回 `"大纲暂不可用"`。离线回放还会出现定义数量吗？

<details>
<summary>沿着回执路径核对</summary>

预检提前拒绝，工具没有执行，`tool_result` 的计数函数也没有机会处理它。失败仍以 `ast` 为 ID 提交。运行 `uv run pytest -q tests/test_resources.py -k guard` 检查拒绝与异常路径。

</details>

## 11. 本章总结

工具注册让模型获得能力，命令注册让用户控制本地应用，Hook 决定哪些操作可以干预。下一章将复用同一套接口实现三个彼此独立的策略。

[上一章 · Skills](../s12_skills/README.md)　·　[课程首页](../README.md)　·　[下一章 · 编写扩展](../s14_building_extensions/README.md)
