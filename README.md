# Learn Pi Agent

**如何把一次 LLM 请求扩展成一个能持续观察、行动和验证结果的 Agent？**

[开始阅读 S01](s01_agent_loop/README.md)　·　[快速开始](#快速开始)　·　[直接运行 Mini Pi](#运行完整应用与追踪请求)　·　[源码导读](docs/pi-source-map.md)　·　[术语表](docs/glossary.md)　·　[设计取舍](docs/design-decisions.md)

一个 Coding Agent 开始工作时，通常并不知道哪些文件相关、哪一行需要修改，也不知道上一次尝试是否成功。下一步依赖刚刚获得的证据。谁来保存这些证据，谁来决定调用什么工具，谁来保证操作符合约束？

本教程用 Python 复现 [Pi v1.10.0](https://github.com/earendil-works/pi/releases/tag/v1.10.0) 的关键设计。第一阶段建立循环、工具与模型接口，第二阶段让用户能观察、打断和引导一次运行，并为工具选择执行策略。第三阶段把信息选择、会话持久化、历史分支和压缩放进同一条请求管线。第四阶段通过技能与扩展加入领域知识、权限、计划和子任务。第五阶段组装 Mini Pi，沿着调用 ID 检查完整的请求生命周期。每一章都有可运行的程序、架构图、实验和带代码的源码分析。阅读 Pi 时统一定位到 [`23b38e6`](https://github.com/earendil-works/pi/commit/23b38e60d3506a7fefc2b31db65e680f4d7a8350)。

![Agent Loop 读取消息历史，连接 LLM 和工具执行器，并把工具结果交给下一次决策。](s01_agent_loop/images/loop.svg)

## 第一阶段 · 从一个循环到两条可替换的边界

| 章节 | 核心问题 | 读代码时先看这里 |
|---|---|---|
| [S01 · Agent Loop](s01_agent_loop/README.md) | 如何声明、校验和执行一次 `read`，让模型看见结果？ | [SDK 请求与循环](s01_agent_loop/code.py) · [路径与分页](s01_agent_loop/read.py) · [离线回放](s01_agent_loop/demo.py) |
| [S02 · 工具调用与注册表](s02_tool_use/README.md) | 增加工具后，谁决定一次操作能否执行？ | [工具实现、注册与调度](s02_tool_use/code.py) · [分页实验](s02_tool_use/read_pages.py) |
| [S03 · 模型抽象与消息协议](s03_llm_abstraction/README.md) | 接入另一种 API 时，怎样保留工具调用的语义？ | [Provider 与循环](s03_llm_abstraction/code.py) · [消息类型](s03_llm_abstraction/model.py) · [Chat](s03_llm_abstraction/chat.py) · [Messages](s03_llm_abstraction/messages.py) |

第一阶段的代码按概念出现的顺序组织。S01 直接调用 SDK，S02 复用循环并实现工具注册表，S03 再抽出 Provider。每章先读本章的 `code.py`。后续章节通过 [`mini_pi`](src/mini_pi/) 导入这些实现，改动章节里的代码也会影响复用它的实验。

## 第二阶段 · 让 Agent 在运行中响应用户

| 章节 | 核心问题 | 读代码时先看这里 |
|---|---|---|
| [S04 · 流式响应与事件](s04_streaming_events/README.md) | 文字可以立即显示，工具什么时候才能执行？ | [单循环与断流实验](s04_streaming_events/code.py) · [流式适配器](s04_streaming_events/streaming.py) · [事件](s04_streaming_events/events.py) |
| [S05 · 有状态 Agent](s05_stateful_agent/README.md) | 取消后如何保留已经完成的工作？ | [Agent、状态与恢复实验](s05_stateful_agent/code.py) |
| [S06 · 插话与追问](s06_steering_followup/README.md) | 为什么后发的输入可能先进入请求？ | [双层循环与实验](s06_steering_followup/code.py) · [Inbox](s06_steering_followup/queues.py) · [终端](src/mini_pi/core/console.py) |
| [S07 · 工具执行引擎](s07_tool_execution/README.md) | 怎样并发执行独立调用，保证结果按请求顺序写回？ | [实验](s07_tool_execution/code.py) · [策略与搜索工具](s07_tool_execution/workspace_tools.py) · [批量执行器](s07_tool_execution/executor.py) |

从 S04 的 `run_loop` 读起。S05 只给它加上会话状态，S06 复用单轮逻辑并引入双层循环，S07 再替换工具执行策略。每章的新机制在本章目录中实现。[逐章测试](tests/test_runtime_progression.py) 用独立解释器验证早期章节不加载后续章节。

## 第三阶段 · 让 Agent 跨会话延续工作

| 章节 | 核心问题 | 读代码时先看这里 |
|---|---|---|
| [S08 · 上下文工程](s08_context_engineering/README.md) | 哪些信息属于应用，哪些交给本轮 LLM？ | [事件与历史](s08_context_engineering/code.py) · [双层消息管道](s08_context_engineering/pipeline.py) · [系统补丁](s08_context_engineering/system.py) · [模板](s08_context_engineering/templates.py) |
| [S09 · 会话持久化](s09_session_persistence/README.md) | 第一条回复还没到，进程中断后能否继续？ | [AgentSession 与中断实验](s09_session_persistence/code.py) · [JSONL](s09_session_persistence/manager.py) |
| [S10 · 会话树](s10_session_tree/README.md) | 如何从旧节点走另一条路径，保留两种方案？ | [分支实验](s10_session_tree/code.py) · [路径与复制](s10_session_tree/tree.py) · [终端命令](src/mini_pi/session/cli.py) |
| [S11 · 上下文压缩](s11_context_compaction/README.md) | 如何在有限窗口内保留任务约束与最近的工具证据？ | [增量压缩实验](s11_context_compaction/code.py) · [切点与分支摘要](s11_context_compaction/compaction.py) · [检查点投影](s11_context_compaction/projection.py) |

## 第四阶段 · 极简核心与可扩展架构

| 章节 | 核心问题 | 读代码时先看这里 |
|---|---|---|
| [S12 · Skills 与渐进式披露](s12_skills/README.md) | 怎样让模型按需获取专业知识？ | [发现、索引和展开](s12_skills/code.py) · [技能样例](s12_skills/examples/boundary-review/SKILL.md) |
| [S13 · 扩展系统](s13_extension_system/README.md) | 命令、工具和 Hook 各自能改变什么？ | [扩展注册与分发](s13_extension_system/code.py) · [会话钩子](s13_extension_system/session.py) · [EventBus](s13_extension_system/events.py) · [外部扩展](s13_extension_system/examples/line_count.py) |
| [S14 · 编写扩展](s14_building_extensions/README.md) | 谁能批准写入，计划与子任务怎样限制行动范围？ | [权限与计划](s14_building_extensions/code.py) · [委派](s14_building_extensions/subagent.py) · [子进程事件流](s14_building_extensions/worker.py) |

这三章逐步回答一个问题，怎样为 Agent 增加能力，同时控制它能看到什么、能执行什么？先在 S12 检查三次真实文件读取，再看 S13 的扩展通知，最后在 S14 区分子任务进度和父工具回执。以下实验不用 API 密钥。

```bash
uv run python s12_skills/code.py --demo --events
uv run python s13_extension_system/code.py --demo --extension s13_extension_system/examples/line_count.py
uv run python s14_building_extensions/code.py --demo --events
```

## 第五阶段 · 完整系统与架构设计

| 章节 | 核心问题 | 读代码时先看这里 |
|---|---|---|
| [S15 · 组装 Mini Pi 与四种运行模式](s15_mini_pi/README.md) | 一份会话如何同时服务终端、脚本和编辑器？ | [装配与前端](s15_mini_pi/code.py) · [事件编码](s15_mini_pi/events.py) · [RPC](s15_mini_pi/rpc.py) |
| [S16 · 信任边界与用量观测](s16_architecture/README.md) | 如何限制进程权限，核实工具回执，区分进程、全树和子任务用量？ | [追踪实现](s16_architecture/code.py) · [容器](s16_architecture/container/Dockerfile) · [核验](s16_architecture/container/check.py) |

每章用 SVG 展示组件关系，用 Mermaid 展开时序、分支或状态变化。可先运行本章 `--demo`，再对照 `code.py` 阅读。S12–S16 的新机制保留在首次讲解的章节中，后续通过 `mini_pi` 导入同一份实现。

## 快速开始

使用 Python 3.12 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。在项目根目录运行以下命令。已经配置 `DEEPSEEK_API_KEY` 时，默认使用 DeepSeek，无需其他设置。

```bash
uv sync --locked
uv run python s01_agent_loop/code.py --workspace examples/workspace
```

**不传问题时进入交互模式。** 看到 `>` 后输入任务，例如「请读取 shipping.py，解释里面的函数」。得到回答后可以直接追问「它在哪个边界值会算错？」。上面的命令指定了含有 `shipping.py` 的练习目录。进程内共享已完成的对话和工具结果。空行不发送请求。输入 `exit`、`quit`、`/exit` 或 EOF 即可退出。

```bash
# 只执行本章自带的案例
uv run python s01_agent_loop/code.py --prompt

# 在当前目录交互，S01 只有 read
uv run python s01_agent_loop/code.py

# 只执行自己的任务，在当前目录读取本教程首页
uv run python s02_tool_use/code.py --read-only --prompt "请用 read 读取 README.md，总结课程结构"

# 无需密钥，在练习副本中离线观察一次被拒绝的修改
uv run python s02_tool_use/code.py --demo --read-only

# 换用 Messages 协议，仍向 DeepSeek 请求
uv run python s03_llm_abstraction/code.py --protocol messages --prompt
```

所有章节都支持交互、单次提问和离线回放。`--read-only` 从 S02 开始提供。旧写法 `uv run python s01_agent_loop/code.py "你的问题"` 仍然单次执行。使用 `--help` 可以查看完整选项。

### 工具会操作哪个目录

| 启动方式 | 工作目录 |
|---|---|
| 无参数交互、`--prompt "问题"` 或位置参数 | 启动命令时的当前目录 |
| 单独使用 `--prompt`，不传问题 | 在 `.work/` 下复制一份 `shipping.py`，使用真实模型 |
| `--workspace 目录` | 直接使用指定的已有目录，包括与不带文本的 `--prompt` 一起使用时 |
| `--demo` | 在独立练习副本中离线回放，不能同时指定问题或工作目录 |

> [!IMPORTANT]
> **当前目录和显式指定的目录都会直接访问原文件。** `.work/` 用于存放练习副本和会话等数据，不提供系统级隔离。S01 只开放 `read`。S02–S16 默认允许新建文件、精确替换和有限的 Bash 命令。S02–S06 可用 `--read-only` 仅注册 `read`，S07 起同名选项在工具执行前拦截写入。只读操作也会将结果发送给模型，请先检查工作目录。
>
> S01–S08 在进程退出时释放对话历史，已写入的文件保留。S09 起默认在 `.work/sessions/` 保存明文会话，含系统指令和工具结果。`--no-session` 可关闭普通对话的磁盘记录。`--continue` 在当前或指定工作目录查找最近会话，`--session` 按会话文件记录的目录恢复。

### 大文件读取与分页

所有章节共用同一个 `read`。它按块扫描 UTF-8 文本，支持从 1 开始的 `offset` 和可选的 `limit`。每次最多给模型 2,000 行或 50 KiB 正文。若仍有内容，按页尾提示决定是否继续。`write` 和 `edit` 仍保留 16 KiB 的写入保护。详见 [S01 的读取实现](s01_agent_loop/read.py)、[S02 的分页实验](s02_tool_use/README.md) 和 [各章与 Pi 的差异](docs/design-decisions.md)。

```bash
# 离线观察一份 2,002 行文件怎样分三次读完
uv run python -m s02_tool_use.read_pages

# 使用真实模型，只要求第 4 行
uv run python s01_agent_loop/code.py --workspace examples/workspace --prompt "请用 read 读取 shipping.py，offset 为 4，limit 为 1。只返回函数签名。"
```

### 第二阶段的交互命令

```bash
# 无需密钥，使用真实工具和预设的模型回复
uv run python s04_streaming_events/code.py --demo --events

# 使用环境中的模型，进入支持插话、追问与取消的交互模式
uv run python s06_steering_followup/code.py --read-only

# 在执行前拦截写入，显示每一轮的模型和工具事件
uv run python s07_tool_execution/code.py --read-only --events --prompt
```

| 从哪章开始 | 新增操作 | 使用提示 |
|---|---|---|
| S04 | `--events` | 显示事件，可与 `--demo` 一起观察回放 |
| S05 | `/status`、`/abort`、`/continue`、`/reset` | 取消后等到 `[空闲]` 再继续。重置会话会清空历史与队列，磁盘文件保留 |
| S06 | `/steer 新要求`、`/follow 新问题` | 忙时普通输入作为追问。S06、S07 可用 `--steering-mode all` 或 `--follow-up-mode all` 分别启用整批投递 |
| S07 | `--serial`、执行前检查 | 强制串行或用 `--read-only` 拒绝内置写工具。默认只允许标记过的独立读取并发执行 |

`--prompt` 只运行一次。S05–S16 的交互模式会在后台处理当前任务，`exit` 等待它结束后退出。要提前停止，先输入 `/abort`。取消与插话都不能撤销已经发生的文件操作。

### 第三阶段的连续实验

沿着同一条 `message_end` 阅读四章。S08 在内存中提交消息，生成一次请求的副本。S09 替换读写历史的位置。S10 选择活动路径。S11 在这条路径上重建压缩后的上下文。[跨章测试](tests/test_context_progression.py) 检查一次真实读取在各层看到的内容。

```bash
# 先观察两次请求的系统消息，再检查项目指令和模板来源，无需密钥
uv run python s08_context_engineering/code.py --demo --events
uv run python s08_context_engineering/code.py --workspace examples/workspace --show-context --prompt-template ../../s08_context_engineering/examples

# 在同一个练习目录开始会话，再从另一个进程恢复
uv run python s09_session_persistence/code.py --workspace examples/workspace --read-only --prompt
uv run python s10_session_tree/code.py --workspace examples/workspace --read-only --continue

# 退出上一个进程，再打开最近会话，使用小保留量观察手动压缩
uv run python s11_context_compaction/code.py --workspace examples/workspace --read-only --continue --keep-recent-tokens 1 --no-auto-compact
```

| 起始章节 | 新增操作 | 观察重点 |
|---|---|---|
| S08 | `--show-context`、`--no-context-files`、`--agent-dir` | 检查会发送给模型的说明，包含工作区祖先目录的指令 |
| S08 | `/prompts`、`--prompt-template 路径`、`--no-prompt-templates` | 查看、显式加载或停用默认模板目录。项目 `.pi/prompts` 需要 `--trust-project` |
| S09 | `/session`、`--session 文件路径`、`--continue [--workspace 目录]` | 按文件或工作区恢复。`/continue` 继续待处理任务 |
| S10 | `/tree [ID]`、`/label ID [名称]`、`/fork 用户ID`、`/fork-at ID`、`/clone` | 在同一文件里换路径，或复制选定路径到新会话 |
| S11 | `/tokens`、`/compact [重点]`、`/summarize ID [重点]` | 检查预算、压缩前文、切换时总结离开的分支 |

S08–S16 沿用 S07 的工具和交互控制。只打开可信的会话和项目说明，文件中的工作目录与历史会影响下一次请求。切换分支不会撤销文件操作。压缩与分支摘要会额外调用模型，`--demo` 只用预设回复和独立的样例目录。

### 运行完整应用与追踪请求

完成 `uv sync --locked` 后，可直接使用 `uv run mini-pi`，对应 [S15](s15_mini_pi/code.py)。建议先用离线回放检查本地环境。

```bash
uv run mini-pi --demo
uv run mini-pi --read-only --workspace examples/workspace
```

在第二条命令打开的终端依次输入 `/skills`、`/focus 只检查临界值`、`/skill:boundary-review 审查 shipping.py，满 100 元免运费`。等到空闲后用 `/tree` 查看提交记录，输入 `exit` 退出。用 S16 恢复同一会话，输入一个新问题，退出时核对请求摘要。

```bash
uv run python s16_architecture/code.py --workspace examples/workspace --read-only --continue
```

| 起始章节 | 新增入口 | 验证重点 |
|---|---|---|
| S12 | `--skill 路径`、`--no-skills`、`/skills`、`/skill:名称 参数` | `--no-skills` 关闭默认来源，仍可指定 `--skill`。项目自动发现需要 `--trust-project` |
| S13 | `--extension 文件.py`、`/focus [重点]`、工具 `outline` | `/focus -` 清空重点。按活动分支恢复 |
| S14 | `--permission-gate`、`--plan`、`/plan on`、`/plan execute`、`/plan off`、`/todos`、工具 `subagent` | 运行中按编号 `/approve` 或 `/deny`。子任务单独计费 |
| S15 | `uv run mini-pi`、`-p`、`--mode json`、`--mode rpc` | 区分命令响应、`agent_end` 和 `agent_settled`。`--tools` 限制顶层工具 |
| S16 | 同一组前端，增加请求、回执与 Token 统计 | 父进程计入摘要请求，子任务用量单列。机器模式下报告写入 stderr |

下面三条命令分别只取最终回答、观察 JSONL 事件和运行双向 RPC 客户端，都无需密钥。

```bash
uv run mini-pi --demo -p
uv run mini-pi --demo --mode json
uv run python -m s15_mini_pi.rpc_client
```

[S15 协议实验](s15_mini_pi/README.md)包含八条文本命令与客户端示例。[S16 容器实验](s16_architecture/README.md)可以在 Docker 中断网复跑，验证只读源码与可写练习目录。其他章节不要求安装 Docker。

> [!WARNING]
> **仅加载已审查的扩展。** `--extension` 会执行 Python 文件，预览与离线回放也一样。`--read-only` 和审批只约束工具分发。内置子任务使用独立进程和仅有 `read` 的注册表，与父任务共享工作目录和系统账户权限。`--permission-gate` 是可选策略，单次运行没有人工确认渠道时会拒绝写入。

## 选择模型服务

配置按命令行、通用环境变量、厂商环境变量、默认值的顺序生效。`--provider` 选择服务，`--protocol` 选择消息格式，`--model` 选择模型。对应的通用环境变量是 `LLM_PROVIDER`、`LLM_PROTOCOL` 和 `LLM_MODEL`。

| 服务 | 协议 | 密钥 | 模型与地址 |
|---|---|---|---|
| `deepseek`（默认） | `chat`（默认）或 `messages` | `DEEPSEEK_API_KEY` | `DEEPSEEK_MODEL` 默认 `deepseek-flash`，可配置 `DEEPSEEK_BASE_URL` |
| `openai` | `chat` | `OPENAI_API_KEY` | `OPENAI_MODEL` 和可选的 `OPENAI_BASE_URL` |
| `anthropic` | `messages` | `ANTHROPIC_API_KEY` | `ANTHROPIC_MODEL` 和可选的 `ANTHROPIC_BASE_URL` |
| `compatible` | `chat` | `COMPATIBLE_API_KEY` | `COMPATIBLE_MODEL` 和 `COMPATIBLE_BASE_URL` 均需指定 |

请选用支持工具调用的模型。DeepSeek 的 Messages 地址默认在基础地址后追加 `/anthropic`，可通过 `DEEPSEEK_MESSAGES_BASE_URL` 单独指定。其他服务不会借用 DeepSeek 密钥。若只配置厂商变量，切换服务时无需清除上一家的模型名。

<details>
<summary>使用 .env 文件或切换服务</summary>

将 [.env.example](.env.example) 复制为 `.env`，只填写将要使用的配置。使用 uv 显式加载本地文件。以下示例要求已填写对应厂商的密钥和模型名。

```bash
uv run --env-file .env python s01_agent_loop/code.py
uv run --env-file .env python s02_tool_use/code.py --provider openai
uv run --env-file .env python s03_llm_abstraction/code.py --provider anthropic
```

`.env` 已被忽略。请求会把密钥、任务和相关工具结果发送到所选服务，请核对自定义地址。每次运行最多触发 8 轮模型请求，插话和追问共享预算，显式继续会开启新一次运行，SDK 超时设置为 45 秒，自动重试关闭。模型调用按服务商规则计费。

</details>

## 通过实验验证设计

现在可以用同一个[运费计算器](examples/workspace/shipping.py) 检验各章中的设计。先看第一阶段工具实际读到和写入了什么。

| 命令 | 观察重点 |
|---|---|
| `uv run python s01_agent_loop/code.py --prompt` | 模型何时第一次获得文件内容？ |
| `uv run python s02_tool_use/code.py --prompt` | 副本中是否只改了一个比较符？ |
| `uv run python s03_llm_abstraction/code.py --prompt` | 生成的 `report.md` 能否解释 99、100、101 三个输入？ |

每条命令独立运行，S03 从初始样例开始。也可以把前一次命令打印的路径传给下一次的 `--workspace`，对照修复后的结果。

### 离线回放与测试

首次安装依赖后，下面的回放和常规测试都不需要密钥。回放器替换模型决策，保留真实文件读取。

```bash
uv run python s01_agent_loop/code.py --demo
uv run python s02_tool_use/code.py --demo
uv run python s02_tool_use/code.py --demo --read-only
uv run python s03_llm_abstraction/code.py --demo
uv run python s04_streaming_events/code.py --demo --events
uv run python s05_stateful_agent/code.py --demo
uv run python s06_steering_followup/code.py --demo
uv run python s07_tool_execution/code.py --demo --read-only
uv run python s08_context_engineering/code.py --demo
uv run python s09_session_persistence/code.py --demo
uv run python s10_session_tree/code.py --demo
uv run python s11_context_compaction/code.py --demo
uv run python s12_skills/code.py --demo
uv run python s13_extension_system/code.py --demo
uv run python s14_building_extensions/code.py --demo
uv run mini-pi --demo
uv run python s16_architecture/code.py --demo
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

要运行 DeepSeek 的[第一阶段](tests/test_live.py)、[第二阶段](tests/test_streaming_live.py)、[第三阶段](tests/test_sessions_live.py)及[第四、第五阶段](tests/test_final_live.py)集成测试，显式执行 `uv run pytest -q -m live`。S01–S04 各用 Chat Completions 和 Messages 复跑同一章的任务，S05–S07 使用 Chat Completions。分页测试另外验证两种协议都能传递整数行号并只返回目标行。第三阶段通过两种协议验证系统指令、Token 用量、会话重开与压缩后的连续问答，并用 Chat 检查真实读取与分支摘要。S12–S16 验证技能读取、大纲工具、真实子进程、报告写入、RPC 命令响应、会话空闲事件与用量追踪。其他厂商使用[离线协议测试](tests/test_providers.py)，未接入真实账户验证。

<details>
<summary>常见问题</summary>

- **缺少密钥**　检查启动 uv 的终端是否已设置相应环境变量，或显式传入 `--env-file .env`。不要打印密钥。
- **服务返回 HTTP 错误**　检查模型与协议是否匹配、地址是否正确及账户额度，参见 [DeepSeek 错误码](https://api-docs.deepseek.com/zh-cn/quick_start/error_codes/)。
- **无法使用 Bash**　S02–S16 的 `bash` 工具和本地 Bash 测试需要 Bash。Windows 使用 Git for Windows，确保 `git` 已加入 PATH。Linux 和 macOS 使用 `/bin/bash`。
- **文件操作失败**　检查启动时显示的目录。工具允许的文件名、编码、大小和命令见 [S02](s02_tool_use/README.md)。
- **回复跟示例不一致**　模型可能选择不同工具顺序。检查调用 ID、结果和文件差异，再对照 [离线测试](tests/test_lessons.py)。

</details>

课程的逐章组织借鉴 [Learn Claude Code](https://github.com/shareAI-lab/learn-claude-code)。Pi 行为以固定版本源码为依据，Claude Code 的对照使用其公开接口。全套共五个阶段、16 章。
