# 课程设计取舍

[课程首页](../README.md) · [源码导读](pi-source-map.md) · [术语表](glossary.md)

## 版本和复现范围

研究对象是 [Pi v1.10.0](https://github.com/earendil-works/pi/releases/tag/v1.10.0)。固定提交用于核对设计，Python 依赖由 [uv.lock](../uv.lock) 锁定。DeepSeek 的线上模型别名可能更新，因此结果核对关注调用关系和实际文件变化，不依赖逐字相同的回答。

## 第一阶段的简化

| 决策 | 教学收益 | 代价及原版对照 |
|---|---|---|
| 同步完整响应 | 在一个循环里展示每轮输入和输出 | 无法增量显示文本，Pi 使用 [流式响应](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L358-L452) |
| 只保留必要的停止条件 | 便于从一次工具调用推导下一轮请求 | 未实现 [Pi 的队列与继续决策](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L268-L305) |
| 工具调用串行执行 | 文件修改顺序直观，日志容易重放 | 多个独立读取可能较慢，Pi 支持[批量调度策略](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L482-L497) |
| `write` 只新建，`edit` 只处理一处 | 可以检查每个副作用并避免误覆盖 | 不支持 [Pi 的批量精确修改](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/edit.ts#L16-L43) |
| 内置案例使用独立副本，Bash 限定命令 | 初学者能反复修复同一错误 | 无法用任意命令构建或测试项目，参见 [Pi 的 Bash 工具](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/bash.ts) |
| 使用 DeepSeek 时关闭思考模式，只适配文本与调用 | 消息编码和结果配对更容易检查 | 不覆盖思考字段、多模态输入和跨模型迁移，参见 [DeepSeek 思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/) |

## 为什么到 S03 才引入 Provider

[S01](../s01_agent_loop/code.py) 直接把 `read` 的声明和历史传给 SDK。先看清参数如何从 JSON 变成一次本地调用，再沿着 [`read.py`](../s01_agent_loop/read.py) 理解路径检查和分页。新增工具后，[S02](../s02_tool_use/code.py) 才把声明和本地函数放入同一份注册表，复用 S01 的 `chat_loop`。

[S03](../s03_llm_abstraction/code.py) 保留循环的判断条件，将请求编码和回复解码移至 [Chat](../s03_llm_abstraction/chat.py) 与 [Messages](../s03_llm_abstraction/messages.py) 适配器。两者通过[内部消息类型](../s03_llm_abstraction/model.py)与循环交换信息。S01、S02 默认走直接调用 SDK 的路径，显式选择 Messages 协议时借用 S03 的实现，方便用相同工具对照两种协议。

[配置](../src/mini_pi/config.py)与[参数解析](../src/mini_pi/options.py)从第一章起共用。每项教学机制的实现保留在首次讲解的章节中，后续章节通过 [`mini_pi.chat`](../src/mini_pi/chat.py)、[`mini_pi.tools`](../src/mini_pi/tools.py) 和 [`mini_pi.ai`](../src/mini_pi/ai/) 导入。这样只有一份实现需要维护，改动前一章时也要跑后续章节的回归测试。

## 交互与工作区

交互时，[S01 的 `run_chat`](../s01_agent_loop/code.py) 和 [S03 的 `interact`](../src/mini_pi/cli.py) 每次启动只创建一次工具和工作区，把完成的历史交给下一个任务。每个任务有独立的轮数预算。协议错误不会把不完整消息带入下一次提问。文件操作没有自动回滚。

无参数交互和自定义问题使用当前目录。单独传入 `--prompt` 时，程序将练习文件复制到 `.work/`，交给真实模型处理。`--workspace` 可以为这两种模式指定已有目录。`--demo` 固定使用独立副本和预设的模型回复。S09 起，`--continue` 按工作目录查找会话，`--session` 优先使用文件头记录的目录。

工作目录决定相对路径的起点。练习副本方便重做实验，不限制进程权限。S01 只开放 `read`。S02–S06 的 `--read-only` 只注册 `read`，即使收到模型自行构造的 `edit` 调用也会在查表时拒绝。S07 起，工具声明保留，执行前检查可以拒绝写入。参见 [S02 的 Pi 权限机制对照](../s02_tool_use/README.md)和 [S07 的执行策略](../s07_tool_execution/README.md)。

## 第二阶段从哪里接上

S01–S03 使用同步接口。S04 在 [单循环](../s04_streaming_events/code.py) 中顺序执行工具，S05 在本章实现 [Agent](../s05_stateful_agent/code.py)。S06 复用单轮执行，加入[双层循环](../s06_steering_followup/code.py)。S07 接入[批次执行器](../s07_tool_execution/executor.py)。后续章节从 `mini_pi.core` 导入这些实现，共享命令行只负责输入输出和选择运行入口。

| 设计决定 | 有助于观察什么 | 代价或边界 |
|---|---|---|
| [S04](../s04_streaming_events/README.md) 区分文本快照和工具参数增量 | UI 立即显示，完整消息一次提交 | 工具参数要到整条回复结束才能检查，慢订阅者会拖慢生成 |
| [S05](../s05_stateful_agent/README.md) 每个 Agent 同时只有一次运行 | 可以从完整消息继续，明确取消与空闲的区别 | 限同一事件循环，跨进程没有恢复能力，文件操作不回滚 |
| [S06](../s06_steering_followup/README.md) 默认逐条，两个队列可分别选择整批投递 | 能直接比较各轮请求里有哪些用户消息 | 插话需要等待当前批次结束，持续插话会延后追问 |
| [S07](../s07_tool_execution/README.md) 并发需要所有工具主动声明安全 | 保留混合批次的读写依赖，独立读取可以重叠 | 整批最慢的工具决定何时能再次请求模型，未做跨批次的依赖分析 |

### 为什么保留离线实验

[Scripted](../s04_streaming_events/replay.py) 只替换模型输出。真实的文件操作、事件、队列和执行器仍会运行，每次 `--demo` 都在练习副本里操作。它能稳定触发取消、同轮多调用和策略拒绝。模型能否自行选择相应工具，要看真实服务的[集成测试](../tests/test_streaming_live.py)。

### 如何理解中断后的历史

S04 在整次任务成功后才更新终端持有的会话历史。S05 起历史由 `Agent` 长期持有，每条完整消息都会保留。助手已经提交调用时，如果无法取得某个结果，循环会为它补一条失败记录。已经交给工作线程的同步调用会先等它退出。继续运行时不会自动重放先前调用，模型仍可能提出新的写入。使用真实目录前应了解这些副作用。

## S01–S16 与 Pi v1.10.0 的行为对照

复现时优先核对影响下一步决策的行为。以下列出已经对齐的机制，以及运行练习时仍需注意的差异。源码链接固定在同一个提交。

| 章节 | 已对齐的机制与验证方式 | 教程的边界 |
|---|---|---|
| S01 · 反馈循环 | [逐轮执行与结果配对](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L232-L275)。[入口测试](../tests/test_progression.py) 检查下一轮提交给 SDK 的请求快照 | 只开放 `read`，前 3 章采用同步调用。8 轮是教程的运行预算 |
| S02 · 读取与修改 | [按块选行](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/read.ts#L125-L211)，每页按 [行数和字节数](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/truncate.ts#L70-L154) 截断。[测试](../tests/test_text_files.py) 覆盖跨块字符、空行、续读和超长行 | 只接收工作区顶层 UTF-8 文本。`offset` 必须为正整数，`limit` 必须为非负整数。没有图片读取和非流式后端。保留只新建、单处编辑和 16 KiB 写入限制 |
| S03 · 模型接口 | 整数参数和调用 ID 在两种协议中保持含义。用 [Chat 与 Messages 的真实分页请求](../tests/test_streaming_live.py) 检查正文范围 | [离线回放](../s03_llm_abstraction/replay.py) 固定只读一页，不能据此判断后续页没有目标文本 |
| S04 · 事件 | [用户输入](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L199-L210)和[工具结果](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L887-L891)都有成对的消息开始、结束事件。[测试](../tests/test_streaming.py) 记录完整顺序 | 文本与工具参数分别传递，省略思考块。明确超限且调用可识别时，参照 [Pi 的失败结果及后续重试路径](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L447-L478) 让整批失败，无法可靠配对时终止 |
| S05 · 取消 | [取消信号](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent.ts#L331-L341) 由活动任务传给工具。`read` 在文件块之间响应，已开始的写操作等到完成。[测试](../tests/test_text_files.py) 覆盖取消与继续 | 不撤销文件写入。取消后会话保留在内存，不能跨进程恢复 |
| S06 · 输入时机 | [插话与追问](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L274-L305) 在不同的检查点投递，事件归属真正读取输入的轮次。[测试](../tests/test_agent_core.py) 检查取消、续跑和队列顺序 | 支持逐条或整批。`finish_turn` 读取 Python 轮次事件，省略完整的 Pi 上下文对象 |
| S07 · 工具调度 | [串行逐项提交，并发按原序归集](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L505-L614)。[测试](../tests/test_executor.py) 强制两个工具逆序完成 | 默认并发只允许显式声明安全的工具。`search` 只做单文件字面量搜索。`bash` 限三种命令，输出截断后不保留临时日志 |
| S08 · 请求上下文 | [全局与目录说明](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/resource-loader.ts#L214-L309)、模板、事件提交、系统补丁与双层消息转换。[跨层测试](../tests/test_context_progression.py) 检查请求和历史的差异。[测试](../tests/test_context.py) 覆盖优先级、筛选及配对 | 全局目录隔离为 `.work/agent`。系统规则为中文，面向当前文本工具。应用记录采用 TypedDict，模型消息沿用数据类。[协议边界](../s08_context_engineering/system.py)才合并系统补丁。两种文本后端均使用合并结果，未实现多模态块 |
| S09 · 持久化 | [延迟首写与失败回滚](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L1189-L1235)、v3 JSONL、编辑与恢复。[测试](../tests/test_session_manager.py) 覆盖中断与旧格式 | 单写者，旧版迁入新文件。教程在持久化之后通知普通订阅者，Pi 先通知会话监听器。缺失回执在请求副本中补为结果未知。不承诺任意官方会话可互换，不保存凭据配置 |
| S10 · 会话树 | [树导航与路径重连](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L1612-L1751)、Fork 和 Clone、跨路径标签。[测试](../tests/test_session_cli.py) 检查切换命令 | 终端打印待修改文本，复用当前工具与模型，副本标签生成新时间戳。不会回滚文件 |
| S11 · 压缩 | [投影切点和增量摘要](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/compaction.ts#L791-L925)、用量校正、检查点和分支摘要。[测试](../tests/test_compaction.py) 覆盖大回执、恢复和失败提交 | 默认窗口为教学参数。文本用 UTF-16 长度估算，摘要采用中文结构化指令。仅处理明确超限与截断信号，不覆盖所有厂商和扩展钩子 |
| S12 · 技能 | [发现与索引](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/skills.ts#L334-L434)、命令展开、按需读取。[测试](../tests/test_resources.py) 检查同名项、忽略模式和可见范围 | 默认全局路径沿用课程的 `.work/agent`，只允许读取已发现的入口和直接参考文档，名称校验更严格。用 PyYAML 和 pathspec 处理多行描述与忽略规则 |
| S13 · 扩展 | [分阶段事件处理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/runner.ts#L1134-L1290)、工具、命令、EventBus、路径状态与请求投影。[跨章测试](../tests/test_extension_progression.py) 验证退订、系统补丁和关闭时机 | 显式加载可信 Python 文件，只在绑定前注册工具。不提供包管理、热重载与 TUI 组件。上下文变换异常时停止当前请求 |
| S14 · 策略 | [官方扩展示例](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/)、逐次确认、计划、子进程委派。[测试](../tests/test_mini_pi.py) 检查过期编号、分支、取消及并发 | 审批用于写文件，计划进度依赖编号与完成标记。角色固定、单批最多四项且并发两项。子工具只读，用 JSONL 传递部分消息事件和结论，未实现系统级隔离 |
| S15 · 装配 | [SDK 会话装配](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/sdk.ts#L382-L449)、白名单、注入提供方、恢复后重新绑定、[四种运行模式](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/main.ts#L109-L125)和[命令响应](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/docs/rpc.md) | 保留 S09 会话继承结构。工具范围沿用 S02。白名单使用精确名称。显式选择机器模式，RPC 复现八条文本命令，省略扩展 UI、图像和会话切换 |
| S16 · 追踪 | [转换后请求](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L362-L387)与[结果提交](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L602-L614) | 观测统一消息与事件，不截取原始报文。按本次进程、[全树](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L4424-L4476)与子任务分开统计，省略费用。用离线容器演示[进程隔离](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/docs/security.md)，课程审批为可选扩展 |

### 为什么同一个文件会出现不同的行数

文件内容为 `"A\nB\n"` 时，`read(offset=3)` 能定位到最后一个空段。`wc -l` 只统计两个 LF。若用 `read(limit=1)` 读取，模型看到一行正文以及继续读取的提示。三者分别描述可寻址位置、实际换行符数和本次可见内容。`edit` 和 `search` 始终以原文件为依据，不把续读提示算入文件。
