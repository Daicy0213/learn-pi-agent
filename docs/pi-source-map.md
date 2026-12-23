# Pi 源码导读

[课程首页](../README.md) · [术语表](glossary.md) · [设计取舍](design-decisions.md)

固定版本为 [v1.10.0](https://github.com/earendil-works/pi/releases/tag/v1.10.0)，提交为 [`23b38e60d3506a7fefc2b31db65e680f4d7a8350`](https://github.com/earendil-works/pi/commit/23b38e60d3506a7fefc2b31db65e680f4d7a8350)。本页的 Pi 源码链接都指向该提交。阅读时不需要安装 Node.js。

## 先辨认三个包

| 包 | 关心的问题 | 课程中可对照的代码 |
|---|---|---|
| [pi-ai](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/ai/README.md) | 各模型服务如何共享消息表示与调用方式？ | [内部类型](../s03_llm_abstraction/model.py)、[提供方接口](../s03_llm_abstraction/code.py)、[Chat](../s03_llm_abstraction/chat.py)、[Messages](../s03_llm_abstraction/messages.py)、[流式响应](../s04_streaming_events/streaming.py) |
| [pi-agent-core](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/README.md) | 收到助手消息后，怎样执行工具并判断是否继续？ | [S01、S02 的 Chat 循环](../s01_agent_loop/code.py)、[S03 的统一消息循环](../s03_llm_abstraction/code.py)、[单轮执行](../s04_streaming_events/code.py)、[双层循环](../s06_steering_followup/code.py)、[Agent](../s05_stateful_agent/code.py)、[工具执行器](../s07_tool_execution/executor.py) |
| [pi-coding-agent](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/README.md) | 针对编程任务，应该给循环提供哪些能力？ | [工作区](../src/mini_pi/workspace.py)、[命令行选项](../src/mini_pi/options.py)、[build_tools](../s02_tool_use/code.py)、[会话层](../s09_session_persistence/code.py) |

这是一份职责对照表。一个 Python 文件可能包含 Pi 分布在不同包中的代码，例如 [S02 的 code.py](../s02_tool_use/code.py) 同时容纳通用分发和具体文件工具。

## 从 Python 追到 Pi

| 如果你在问 | 读哪一章的第 9 节 | 对照什么 |
|---|---|---|
| 模型回复已经没有调用，循环是否一定结束？ | [S01](../s01_agent_loop/README.md) | 内容块筛选与运行结束后的队列读取 |
| 工具参数通过校验后，还能拒绝执行吗？ | [S02](../s02_tool_use/README.md) | Pi 的工具定义、权限扩展示例与 Claude Code 公开 Hook 协议 |
| 应用消息是否都要发送给模型？ | [S03](../s03_llm_abstraction/README.md) | 上下文筛选、类型转换与厂商协议编码 |
| 流中的半条助手消息放在哪里？ | [S04](../s04_streaming_events/README.md) | [增量与最终消息](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L395-L443) |
| 收到结束事件就能立即开始下一次运行吗？ | [S05](../s05_stateful_agent/README.md) | [活动任务与状态清理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent.ts#L494-L581) |
| 什么时候投递插话和追问？ | [S06](../s06_steering_followup/README.md) | [两层循环](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L274-L305)和[继续入口](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent.ts#L370-L396) |
| 为什么预检时先保存异步函数？ | [S07](../s07_tool_execution/README.md) | [批次调度及按序归集](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L551-L614) |
| 如何从事件得到本次模型请求？ | [S08](../s08_context_engineering/README.md) | [消息提交](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L1238-L1260) · [双层消息管道](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L369-L385) · [系统消息回放](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/ai/src/utils/transcript.ts#L30-L120) · [模板替换](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/prompt-templates.ts#L24-L121) |
| 哪些说明会被注入？ | [S08](../s08_context_engineering/README.md) | [目录发现](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/resource-loader.ts#L214-L309) · [系统指令](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/system-prompt.ts#L146-L223) · [角色转换](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/messages.ts#L157-L197) |
| 为什么首轮未结束也能恢复？ | [S09](../s09_session_persistence/README.md) | [提交与回滚](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L1189-L1235) · [编辑与投影](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L522-L576) |
| 导航和复制怎样确定边界？ | [S10](../s10_session_tree/README.md) | [导航目标](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L402-L410) · [Fork](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session-runtime.ts#L285-L341) · [重连路径](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/session-manager.ts#L1671-L1751) |
| 为什么不能按消息条数截断？ | [S11](../s11_context_compaction/README.md) | [用量失效](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/compaction.ts#L226-L270) · [选择切点](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/compaction.ts#L791-L925) · [离开的路径](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/compaction/branch-summarization.ts#L115-L261) |
| 技能只允许显式选择时还要不要发现？ | [S12](../s12_skills/README.md) | [索引生成](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/skills.ts#L359-L392) · [命令展开](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L2386-L2410) |
| 拒绝和改写结果怎样组合？ | [S13](../s13_extension_system/README.md) | [事件分发与上下文变换](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/runner.ts#L1203-L1378) · [频道](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/event-bus.ts) · [输入与运行准备](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/extensions/runner.ts#L1440-L1580) |
| 计划、权限和委派分别放在哪里？ | [S14](../s14_building_extensions/README.md) | [权限](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/permission-gate.ts) · [计划](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/plan-mode/index.ts) · [子任务](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/examples/extensions/subagent/index.ts#L389-L481) |
| 谁拥有模型连接、会话和扩展？ | [S15](../s15_mini_pi/README.md) | [createAgentSession](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/sdk.ts#L182-L450) |
| 为什么 RPC 响应早于回答？ | [S15 命令循环](../s15_mini_pi/rpc.py) | [模式选择](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/main.ts#L109-L125) · [JSON 事件](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/docs/json.md) · [预检回调](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/modes/rpc/rpc-mode.ts#L409-L449) · [LF 分帧](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/modes/rpc/jsonl.ts) |
| 如何限制访问和统计全树用量？ | [S16](../s16_architecture/README.md) | [加载前的信任决策](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/main.ts#L816-L854) · [安全指南](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/docs/security.md) · [会话统计](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L4424-L4476) |
| 怎样区分完成与提交？ | [S16](../s16_architecture/README.md) | [模型请求边界](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L362-L387) · [有序回执](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L551-L615) |

## 沿一次 read 走完循环

打开 [S01 的消息记录](../s01_agent_loop/README.md)，选中其中的调用 `r1`。假如让 Pi 处理这条调用，可以按以下顺序设置阅读断点。

| 阅读点 | 固定源码 | 跟踪的变量或问题 |
|---|---|---|
| 1. 开始运行 | [runAgentLoop](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L103-L125) | 用户消息何时加入上下文？ |
| 2. 准备请求 | [streamAssistantResponse](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L358-L391) | 比较 `messages`、`llmMessages` 和 `llmContext` |
| 3. 获得回复 | [runLoop](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L232-L266) | 从 `message.content` 的哪些块提取调用？ |
| 4. 调度一批调用 | [executeToolCalls](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L482-L497) | 单个工具能否改变整批的执行方式？ |
| 5. 验证调用 | [prepareToolCall](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L659-L728) | 工具不存在、校验失败或被拦截会发生什么？ |
| 6. 进入具体工具 | [read.ts](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/read.ts) | 路径和读取范围属于哪一层？ |
| 7. 形成结果 | [createToolResultMessage](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L873-L885) | `toolCallId`、`toolName` 与 `isError` 从哪里来？ |
| 8. 决定是否继续 | [finishTurn 与队列](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L268-L305) | 当工具已经完成，还有什么可能触发下一轮？ |

## 从文件到模型的几种截断

| 先问什么 | Pi v1.10.0 | 教程实现 |
|---|---|---|
| 读到一页后为何还在扫描？ | [按块统计范围与总行数](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/read.ts#L125-L211) | [增量解码与选行](../s01_agent_loop/read.py) |
| 为什么页尾必须给出下一行？ | [范围限制与续读位置](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/read.ts#L279-L325) | [离线分页实验](../s02_tool_use/read_pages.py) |
| 搜索能否越过第一屏？ | [grep 的匹配数量与行预览](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/grep.ts#L80-L105) | [S07 的原文扫描](../s07_tool_execution/workspace_tools.py) |
| 命令输出从哪里开始保留？ | [Bash 输出尾部与完整日志](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/bash.ts#L347-L384) | [受限 Bash 与尾部截断](../s02_tool_use/code.py) |

完整的[各章行为对照与保留差异](design-decisions.md)列出了验证方式。读源码时注意区分读取工具主动限制上下文和模型生成异常中断，两者需要不同的恢复方式。

## 三个值得继续追的问题

- **写入被截断怎么办？** 对照 [Pi 为截断调用生成失败结果](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L453-L478) 与 [Chat 响应检查](../s03_llm_abstraction/chat.py) 和 [Messages 响应检查](../s03_llm_abstraction/messages.py)。两者都避免执行残缺的写入请求，后续能否自动继续则不同。
- **为什么工具层还有并发控制？** 比较 [Agent 的批量调度](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/agent-loop.ts#L482-L497) 与 [write 的文件修改队列](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/tools/write.ts#L52-L72)。决定哪些调用可同时开始，与防止同一文件被同时写入，是两个问题。
- **换模型会改变历史吗？** 从 [模型消息类型](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/ai/src/types.ts) 和 [应用消息类型](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/agent/src/types.ts#L324-L352) 入手，再回到 [S03 的编码示例](../s03_llm_abstraction/README.md)。找出哪些信息只能由本地应用保留。
