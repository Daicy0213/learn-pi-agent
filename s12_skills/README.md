# S12 · Skills 与渐进式披露

[课程首页](../README.md)　/　第四阶段 · 极简核心与可扩展架构　/　**S12**

> **怎样让 Agent 知道有哪些专业知识可用，又让每次请求只携带当前任务需要的细节？**

[技能实现](code.py) · [命令行装配](cli.py) · [完整技能示例](examples/boundary-review/SKILL.md) · [验证测试](../tests/test_resources.py)

## 1. 从上下文预算看知识复用

一个项目通常有很多可重复的工作。审查接口兼容性、核对边界条件、准备发布说明，都有自己的检查步骤。假如每份指引占 800 个 Token，40 份指引全放进系统指令，每次请求就要携带约 32,000 个 Token。即便有缓存，模型仍需从大量无关规则中选择合适的一组。

S11 的压缩针对已经发生的对话。对还没有用到的知识，还可以更早作决定。把**如何识别适用场景**与**选中后如何操作**分开。前者放入简短目录，后者留在文件中。这就是渐进式披露（progressive disclosure）。

## 2. 一份知识，三种表示

![本地资源、模型可见的索引、由工具读取的正文和显式命令展开的消息。](images/skills.svg)

| 位置 | 里面有什么 | 何时消耗模型上下文 |
|---|---|---|
| 磁盘 | `SKILL.md`、参考文档、可选脚本与资源 | 本地扫描本身不发请求 |
| 系统指令 | 名称、描述、文件位置 | 只要该技能在目录中可见 |
| 对话历史 | `read` 的结果，或用户显式展开的说明 | 加载后会影响后续请求，直到历史被裁剪或压缩 |

一个重要区别是**宿主读过文件**和 **LLM 收到正文**。本章与 Pi 都会在发现阶段解析 Markdown。即使启动时每份文件都读过，首轮请求里依然可以只有索引。

### 先找到技能进入上下文的位置

从 [`install`](code.py) 开始读。`discover` 保存本地入口和诊断，`catalog` 筛出允许自动选择的技能。装配时，索引是 [S08](../s08_context_engineering/README.md) 的一个具名系统分节。工具的实际读取仍走 S01 的分页器。

```python
skills, issues = discover(sources(app))
if index := catalog(skills.values()):
    app.sections["skills"] = index
```

接着看 [`App.refresh`](cli.py)。每次活动工具变化，宿主都要重新判断目录是否有用。假如工具集合里只有 `outline`，模型看得见技能名称却打不开文件。课程的 `bash` 不支持任意读文件，因此缺少 `read` 时会从本次系统指令移除 `skills` 分节。重新启用 `read` 后，索引可以恢复。S08 会在下一轮提交对应的系统补丁。

## 3. 技能如何描述自己

打开[边界审查技能](examples/boundary-review/SKILL.md)。文件开头两条分隔线之间的 YAML 称为 frontmatter。

```yaml
---
name: boundary-review
description: 审查金额、数量和阈值的边界条件，比较需求与代码的实际行为。
---
```

`description` 同时给出适用条件和预期产物。若只写“代码助手”，几十个技能之间就很难区分。正文再讲三点取样与报告格式。继续变化的格式单独放进 [references/report.md](examples/boundary-review/references/report.md)。

另一份[交接说明](examples/review-note/SKILL.md)设置 `disable-model-invocation: true`。它仍可用 `/skill:review-note` 调用，自动索引中不展示。这个字段控制发现方式，不能保护机密。不要把密钥放进技能。

## 4. 发现、冲突与信任

顺着 [code.py](code.py) 的 `sources → candidates → discover → catalog` 阅读。

1. 默认先找 `--agent-dir` 下的 `skills/`。只有显式 `--trust-project` 才扫描工作目录的 `.pi/skills/` 以及从当前目录到仓库根的各层 `.agents/skills/`。没有仓库标记时一直到文件系统根。
2. 再处理可重复的 `--skill` 路径，最后加入课程自带示例。显式路径相对于会话工作目录解析。`--no-skills` 跳过默认目录与课程示例，仍可用 `--skill` 只选一个已审阅的文件或目录。
3. 扫描根目录可直接放 Markdown。递归进入子目录后只查找 `SKILL.md`。一旦命中就停止向下发现，参考文档不会成为独立技能。三类忽略文件分别为 `.gitignore`、`.ignore`、`.fdignore`。
4. 文件去重与名字冲突分两步处理。同一文件重复出现无须提示，不同文件同名则报告两个位置，保留先发现的技能。

```python
if file in seen:
    continue
seen.add(file)
skill, _ = parse_file(file)
if skill.name in skills:
    continue  # 完整代码还会记录胜出和被跳过的路径
skills[skill.name] = skill
```

`yaml.safe_load` 解析元数据。缺少非空描述会跳过入口，名称缺省取父目录名。最终持有的 `Skill` 只有四个字段，正文未被缓存。XML 输出时转义描述和路径，避免描述里的 `&`、`<` 改变标签结构。转义不会阻止自然语言诱导，仍需审查来源。

## 5. 两条加载路径为什么都要保留

```mermaid
flowchart TD
    A["用户输入"] --> B{"显式指定技能"}
    B -->|是| C["重新读取入口并去掉元数据"]
    C --> U["技能正文和参数组成用户消息"]
    B -->|否| D["原始问题与可见技能目录"]
    U --> M["LLM 请求"]
    D --> M
    M --> E{"还需读取说明或引用吗"}
    E -->|是| R["read 校验路径并返回一页"]
    R --> M
    E -->|否| F["回答或继续其他工具调用"]
```

自动路径让模型基于任务判断，可能漏选，也可能多花一轮。显式命令将正文直接放在用户消息里，后面的参数继续保留。入口以外的参考文档仍需另行读取。两种路径在历史中的角色不同，恢复会话时也能分辨是谁引入了说明。

### 手动技能与 Prompt 模板如何共存

| 输入 | 首轮用户消息 | 下一次可能需要的读取 |
|---|---|---|
| `检查金额边界` | 保留问题 | 模型先读 `SKILL.md`，再按需读引用文件 |
| `/skill:boundary-review 检查金额边界` | 去掉 frontmatter 的完整入口正文和参数 | 引用文件与项目源码 |
| `/review shipping.py`，已加载 S08 模板 | 模板替换参数后的正文 | 由展开后的任务决定 |

在 [`expand_input`](code.py) 中，已经注册的命令直接交给本地处理。其他输入先匹配技能，再交给模板展开器。技能展开后以 `<skill` 开头，因此正文里的 `/review` 不会再被当作一条独立的模板命令。插话和追问也经过这个入口。

## 6. 怎样让 read 读取技能而保持工作区约束

S01 的文件工具只接受顶层文件名。技能通常位于其他目录，若把所有绝对路径都开放给模型，就会扩大已有的读取范围。

`install` 保留原来的执行函数，并在它外面加一个精确文件集合。集合只含已发现的入口及其 `references/` 直属的普通 `.md`、`.txt` 文件。读取前重新核验路径和硬链接计数。

```python
file = Path(path)
if file in allowed and _regular(file):
    return read_page(file, offset, limit, cancelled=cancelled)
return original.execute(path, offset, limit, cancelled=cancelled)
```

复用 [S01 的分页器](../s01_agent_loop/read.py)，按块扫描、行号、50 KiB 和 2,000 行预算都保留。显式命令则会把完整入口正文放进用户消息。因此长文档适合拆到引用文件。写工具没有得到这些额外路径，技能中提到的脚本也不会自动执行。

## 7. 实验 · 直接检查模型收到了什么

在项目根目录完成 `uv sync --locked` 后运行。前三条无需密钥。

```bash
uv run python s12_skills/code.py --show-context --no-context-files
uv run python s12_skills/code.py --workspace examples/workspace --no-skills --skill ../../s12_skills/examples/boundary-review --show-context --no-context-files
uv run python s12_skills/code.py --demo --events
uv run python s12_skills/code.py --read-only --prompt
```

先在预览中搜 `boundary-review`，应能找到描述，找不到正文标题 `# 边界审查`。第二条只加载指定目录。第三条使用预设的模型选择，三次 `read` 都会真实打开文件。沿着 [`replay` 与 `demo`](code.py) 的请求快照逐轮核对。

| 模型请求 | 新增证据 | 能否看到报告格式正文 |
|---|---|---|
| 第 1 次 | 技能索引和用户任务 | 否 |
| 第 2 次 | `skill` 回执，包含引用路径 | 否，只知道去哪里找 |
| 第 3 次 | `ref` 回执，包含 `# 报告格式` | 是 |
| 第 4 次 | `code` 回执，包含比较表达式 | 是，前两次回执仍在历史中 |

第四条使用真实模型。观察模型是否按相同次序读取，哪些证据已经出现。真实调用的次序和轮数可以变化。

```bash
uv run python s12_skills/code.py --workspace examples/workspace --read-only
```

依次输入 `/skills`、`/skill:boundary-review 检查 shipping.py，需求为满 100 元免运费` 和 `/skill:review-note 整理刚才的结论`。等待每次回答完成再继续。没有脚本替模型决定选用哪条工具路径。输入 `exit` 结束。

## 8. 描述能改变行为，能否授予权限

| 希望获得的能力 | 放在哪里 | 理由 |
|---|---|---|
| 知道边界要测哪几组数据 | 技能 | 可重复的知识 |
| 精确定位所有函数定义 | 工具 | 依赖语法解析与文件访问 |
| 任何时候都不允许写入 | 宿主策略 | 必须对每次实际操作生效 |

Pi 当前忽略技能中的 `allowed-tools` 字段，详见[技能字段说明](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/docs/skills.md#write-portable-frontmatter)。本教程同样保持注册表的决定权。安装一个技能并不会安装新工具。

## 9. 对照 Pi 源码 · 两次读文件发生在哪里

在 [skills.ts 的递归发现](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/skills.ts#L180-L246) 中，进入目录先寻找入口，处理后立即返回。在[冲突处理](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/skills.ts#L427-L462)中，文件身份与命令名分别维护。到[系统指令格式化](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/skills.ts#L359-L392)时，才应用这条筛选。

```typescript
const visibleSkills = skills.filter((s) => !s.disableModelInvocation);
```

把筛选提早到发现阶段会产生一个可观察的错误，显式命令将找不到手动技能。[AgentSession 的命令展开](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/agent-session.ts#L2386-L2410)再次读取文件，去掉元数据，再把参数追加到正文。

```typescript
const body = stripFrontmatter(content).trim();
return args ? `${skillBlock}\n\n${args}` : skillBlock;
```

上面省略了两行之间构造 `skillBlock` 的部分。改动正文后，显式调用能看到新正文。名称和路由描述仍来自此前的发现结果。Pi 有 `/reload`，教学版需要重启刷新目录。

最后核对 [资源加载器选择技能路径](https://github.com/earendil-works/pi/blob/23b38e60d3506a7fefc2b31db65e680f4d7a8350/packages/coding-agent/src/core/resource-loader.ts#L640-L652)。`noSkills` 分支仍合并显式路径。若在 `sources` 的第一行直接返回空列表，前面的第二条预览命令就会漏掉用户主动指定的技能。这也是 [路径范围测试](../tests/test_extension_progression.py) 同时传两个参数的原因。

教学版为可重复实验使用项目内的 `.work/agent` 作为全局目录，不主动扫描用户主目录。Pi 对部分不规范名称给出警告，本章直接跳过不符合命名规则的入口，拒绝链接路径。文件检查不提供对并发恶意替换的系统级隔离。

## 10. 动手练习

复制示例到自己的技能目录，将名称改为 `review-note`，再用 `--skill 目录 --show-context` 预览。为什么自带的手动技能会消失？

<details>
<summary>检查冲突发生的阶段</summary>

显式路径先于课程示例。同名项在生成可见目录之前就已决出胜者。试着把自己的条目也改为手动，预览中看不到该名称，交互的 `/skills` 仍能列出。可运行 `uv run pytest -q tests/test_resources.py` 核对。

</details>

## 11. 本章总结

技能把“何时使用”和“如何完成”拆到不同的上下文位置。接下来要解决的需求涉及实际代码执行、状态保存和拦截工具，本章的 Markdown 无法独自承担这些职责。

[上一章 · 上下文压缩](../s11_context_compaction/README.md)　·　[课程首页](../README.md)　·　[下一章 · 扩展系统](../s13_extension_system/README.md)
