# openboxskill

Bigbox-AI-Agent 是一个面向个人使用的 AI 操作系统骨架。它以 AI 总管为入口，通过
LangGraph 编排任务路由，调用知识库、工作执行或创意 Agent，并使用本地长期记忆记录
任务。首版同时保留 OpenAI、PostgreSQL、Qdrant、n8n、Codex、Factory.ai 和
Kimi Code 的扩展边界。

## 核心能力

- AI 总管接收需求并建立任务上下文
- Router 将任务分类为 `research`、`coding`、`writing`、`analysis` 或 `automation`
- LangGraph 执行 Router、Planner、受控 Specialist、Verifier 与可恢复 Checkpoint
- Specialist 草稿与最终回复分离；只有验证通过后的 Final Response 可对用户发消息
- 每轮由 typed Execution Contract 生成短期 Tool Grant，模型只绑定本轮最小工具集，
  执行入口再次校验 run、时效、风险与参数
- Router、Execution Contract 与 Planner 共用确定性动作意图解析；持久化修改和权限诊断
  自动交给 Work Agent，避免路由为普通对话后只获得只读工具
- SQLite Action Ledger 在副作用前持久化动作身份，跨进程恢复时拒绝不安全重放
- 超过 2,000 token 的工具原文脱敏外置，并通过 opaque reference 分页回查
- 长会话以 revision + compare-and-swap 维护派生摘要，原始 Session 仍是事实源
- 两个以上显式独立交付物按稳定 subtask id 有界并行执行；子 Agent 的父任务、继承权限、
  消息、结果和中断状态持久化，依赖步骤仍保持单任务
- 并行子 Agent 在真实调用层继承父任务的 Plan/Build、任务级权限和 worktree 映射；运行中
  可在安全边界暂停/恢复、单独取消或接收补充指令，单个孩子取消不会误停兄弟
- 四个职责明确的 Agent：总管、知识库、工作执行、创意
- 用户资料、对话记录、知识文件三类本地记忆接口
- 每条会话记忆有稳定 ID 和全局/项目范围；项目 worktree 继承源项目身份，项目任务只召回
  全局记忆与当前项目记忆，不读取其他项目
- 忆海管理支持搜索、状态筛选、追加式遗忘/恢复和精选知识显式删除；遗忘不改写权威 JSONL，
  派生侧车无法物理擦除时会暂停对应范围的侧车召回
- 用户画像支持字段级新增、编辑和确认删除；每次变更使用持久 revision 防止覆盖并发修改，
  通过原子替换保存，审计日志只记录字段名和操作、不复制画像值
- 独立 MemPalace 个人记忆侧车、异步归档与分层语义召回
- 基于 LangChain `StructuredTool` 的工具注册框架
- 默认优先使用 Qwen3.8 Token Plan，其次 OpenAI；无 Key 时进入本地模式；配置页可独立
  配置主/决策模型，并分别验证主调用与结构化决策链，只有双链路通过才显示完整可用
- Auto 同时配置 Qwen 与 OpenAI 时建立真实调用候选链；Qwen 调用失败后以同一 Tool
  Grant 和完整消息历史切换 OpenAI，并按实际 Provider 分别记录失败与 Token 用量
- 本地 FastAPI Web Console：对话、状态、路由轨迹与任务档案
- 持久 Goal、计划任务与本地通知；无人值守运行复用普通权限链且自动拒绝待审批动作
- 计划任务与人工聊天、Goal 自动轮次共用同一任务串行队列；任务繁忙只延期且不消耗重试，
  单次运行可取消而不会停止整个调度器，自动输入在会话中明确标为 AUTOMATION
- 任务和计划任务可创建 Git worktree 隔离副本；脏副本拒绝清理，源项目不被直接改动
- 自动任务把休眠/离线后的处理策略持久化为“合并补跑一次、跳过过期窗口、按顺序有限
  补跑”三种模式；宽限期、补跑上限、原计划时间、错过范围和批次 ID 均可审计，重试与
  任务繁忙延期不会重置补跑额度或形成开机任务风暴
- GitHub PR 支持检查、评审、讨论、评审人、标签、里程碑和 head 绑定安全合并；fork PR
  通过 base/head 双 remote 的真实 GitHub URL 显式绑定，未绑定时保持只读
- 隔离副本提供结构化 Git 状态、diff、逐路径暂存、提交、非强制推送与 GitHub PR；
  可读取检查、普通讨论、Review 总结和逐行评审意见，更新标题/正文/目标分支；安全合并会
  重新验证完整 head OID、草稿状态、评审决定、所有检查及 CLEAN 合并状态，并且不允许
  `--admin` 绕过；目标分支要求 merge queue 时使用 GitHub GraphQL 官方入队/出队 mutation，
  支持普通顺序或显式队首优先，并以仓库规则和真实队列查询闭环确认；PR head 可按完整
  reviewed OID 用 merge/rebase 同步目标分支，队列中强制先出队；批量 Review 中心对最多
  20 个受管 PR 逐项重读、修改、审计并明确部分成功；代码 Review Thread 可解决/重新打开，
  变更文件可标记已查看/未查看，均锁定完整 head 并做后置确认。GitHub 原生 PR Stack 会读取
  官方成员和位置，要求完整绑定全部受管副本后自底向上更新，失败层会阻断所有上层而不伪装
  为原子成功。队列中的 PR 还会从官方 `merge_group` Actions 运行读取合并组 SHA、workflow
  和失败 job；重跑失败 jobs 必须同时锁定 PR head、当前合并组、run ID 与 attempt，且不把
  第三方 App 检查伪装成可重跑。Agent 调用推送、PR 更新、批量协作、
  队列操作和合并时始终需要审批，所有变更动作都有值无关审计
- Browser/Computer MCP 与内置网页读取共用观察—导航—操作证据协议；点击、输入和键鼠
  动作必须关联同一运行中的先前观察，证据记录不复制页面正文、截图或输入内容
- AG-UI 标准事件流：实时展示运行生命周期、路由、Agent 步骤和最终回复真流式分片
- Runtime generation 与事务化配置：候选运行时验证成功后一次提交，失败自动回滚，
  活动任务不会被配置保存中途关闭
- Context Engine v0.2：分层组装、线程持久化、上下文预算与重启恢复
- 任务列表使用可从权威 Session JSON 重建的本地摘要索引与服务端分页；轮询不再解析
  全部消息，索引损坏会降级/重建且不会阻断正常会话保存
- 本地用量账本：按 Provider 统计调用、耗时、成功率和可用 Token 元数据
- 多模态输入：截图粘贴、文件拖拽、PDF/Office 文档解析与视频关键帧
- Work Agent 执行能力：工作区文件、受控命令、Codex CLI、Factory Droid、
  Kimi Code、Cursor Cloud Agents 与 n8n
- v0.3 安全边界：工具风险分级、进程内审批、工作区最小权限和本机 Web 会话令牌

## 系统架构

```mermaid
flowchart TD
    START([START]) --> Manager["Manager Agent<br/>接收与理解需求"]
    Manager --> Router["Agent Router<br/>任务分类"]
    Router --> Planner["Planner<br/>规则 / 复杂度门控 LLM"]
    Planner --> Decompose{"多个独立交付物？"}
    Decompose -->|否| Specialist["Specialist Agent"]
    Decompose -->|是| Prepare["顺序 Subtask Prepare"]
    Prepare --> Specialist
    Specialist --> Verifier["Verifier<br/>代码硬护栏优先"]
    Verifier -->|retry| Specialist
    Verifier -->|单任务完成| FinalResponse["Final Response<br/>唯一用户消息"]
    Verifier -->|子任务完成| Advance["Subtask Advance"]
    Advance -->|还有子任务| Prepare
    Advance -->|全部结束| Synthesize["Evidence Synthesis<br/>无工具"]
    Synthesize --> FinalResponse
    FinalResponse --> Finalize["Finalize"]
    Finalize --> Memory["JSONL / Session 事实源<br/>MemPalace 异步侧车"]
    Memory --> END([END])
    Specialist -.受控调用.-> Tools["Tools<br/>审批与最小权限"]
    Router -.节点边界.-> Checkpoint["Async SQLite Checkpoint"]
    Verifier -.节点边界.-> Checkpoint
```

LangGraph 提供有状态工作流编排；LangChain 负责模型、消息和工具连接。Qwen 使用
OpenAI 兼容协议接入 `ChatOpenAI`，工作流本身不直接依赖具体模型或存储实现。

### Context Engine v0.2

每次 Agent 调用前，Context Engine 按优先级组装一个有界的 Context Bundle：

1. 身份、长期准则与用户画像
2. 当前请求、项目和任务状态
3. 不可覆盖的安全指令
4. 同一 AG-UI thread 的近期对话
5. 会话摘要
6. MemPalace 长期语义记忆
7. 精选知识
8. 当前任务的工具历史

长期记忆范围由规范化项目路径生成。普通任务只使用全局记忆；项目任务合并全局记忆和当前
项目记忆。Git worktree 使用 `source_project_path`，因此隔离副本不会形成另一套错误的项目
记忆。新项目记忆在 MemPalace 中进入独立项目 wing，查询不会跨项目。

本机配置中心的“忆海管理”读取权威 `conversations.jsonl`。新记录带随机 `memory_id`；旧
记录在读取时获得由规范化 JSON 计算的稳定 legacy ID，不需要重写历史文件。遗忘和恢复
写入追加式 `memory_events.jsonl`，重启后继续生效。遗忘会立即排除本地召回；若派生
MemPalace 尚不支持逐条物理擦除，该范围的侧车召回会被保守暂停，避免已遗忘内容重新进入
上下文。精选知识删除则需要显式确认，并删除权威 Markdown 及其派生索引。解析后的记忆
目录按两个 JSONL 文件的修改时间与大小缓存；文件未变化时，普通召回不会反复解析全部
历史，新增记忆或管理事件会立即使缓存失效。

用户画像仍以可携带的 `user_profile.json` 为事实源，但采用带 `revision` 的版本化信封。
配置中心可按字符串、数字、布尔值、对象、列表或空值管理单个字段；保存和删除必须携带读取时
的 revision，旧页面不会静默覆盖新修改。写入先追加无值 `prepared` 审计，再原子替换画像，
最后追加 `committed`；若进程在发布后中断，下一次读取会补记恢复事件。旧版普通 JSON 对象
会在第一次修改时无损迁移，密钥类字段禁止通过管理接口写入，嵌套凭据会在落盘前脱敏。

会话保存在 `memory/data/sessions/<thread-id>.json`，因此刷新页面或重启桌面应用后仍能
恢复。默认上下文预算为 8,000 个 `cl100k_base` 估算 token；超过预算时从工具历史等
低优先级层开始丢弃。`context_stats` 会记录估算器、各层 token、被丢弃层和截断状态。

桌面侧栏按项目管理这些持久会话，支持搜索、重命名、置顶、创建独立分支、归档、恢复和
永久删除。标题、置顶、归档及分支来源保存在 Session JSON 的 `metadata` 中；旧会话加载
时会自动获得兼容默认值。分支复制创建时的消息、任务状态和摘要快照，之后父会话与分支
分别写入，互不覆盖；分支不会复制 JSONL 或 MemPalace 审计记录。

归档只影响普通任务列表，不会删除消息、会话摘要、JSONL 审计记录或 MemPalace Outbox。
运行中或仍有排队消息的会话不能归档或创建分支。永久删除只允许对已归档且空闲的会话
执行；recoverable checkpoint、关联计划任务或尚未移除的 task worktree 会阻止删除，要求用户
先明确处理。删除会物理清除该任务 checkpoint，并擦除 Goal、子 Agent 和 Session 的可变内容；
不含消息和摘要的 Session 墓碑防止旧 JSONL 审计记录在重启后把任务重新带回侧栏。值无关的
审批/权限/交互索引以及 JSONL、MemPalace 审计事实仍按各自保留策略保存。

```mermaid
flowchart LR
    AGUI["AG-UI Thread"] --> Context["Context Engine"]
    Session["Session Store"] --> Context
    Profile["User Profile"] --> Context
    Memory["MemPalace / Qdrant"] --> Context
    Knowledge["Knowledge Files"] --> Context
    Tools["Tool Results"] --> Context
    Context --> Budget["Priority + Budget"]
    Budget --> Agent["Specialist Agent"]
```

## 项目结构

```text
openboxskill/
├── main.py
├── config/
│   └── settings.py
├── core/
│   ├── agent.py
│   ├── graph.py
│   ├── routing/
│   │   ├── models.py
│   │   ├── policy.py
│   │   ├── adaptive.py
│   │   ├── planner.py
│   │   └── orchestrator.py
│   ├── execution/
│   │   ├── contracts.py
│   │   ├── checkpoints.py
│   │   ├── action_ledger.py
│   │   ├── tool_output_store.py
│   │   ├── outcomes.py
│   │   ├── verifier.py
│   │   └── final_response.py
│   ├── safety/
│   │   ├── approval.py
│   │   ├── autonomy.py
│   │   └── trust.py
│   └── observability/
│       └── runtime.py
├── context/
│   ├── engine.py
│   ├── session_store.py
│   ├── summarizer.py
│   └── tokens.py
├── agents/
│   ├── manager_agent.py
│   ├── knowledge_agent.py
│   ├── work_agent.py
│   └── creative_agent.py
├── memory/
│   ├── knowledge_index.py
│   ├── memory.py
│   ├── mempalace.py
│   ├── data/
│   ├── mempalace_inbox/
│   └── knowledge/
├── tools/
│   ├── registry.py
│   ├── file_tool.py
│   ├── search_tool.py
│   └── api_tool.py
├── web/
│   ├── app.py
│   └── static/
│       ├── index.html
│       ├── styles.css
│       └── app.js
├── workflows/
│   └── tasks.yaml
├── logs/
├── tests/
├── requirements.txt
├── pyproject.toml
├── .env.example
└── README.md
```

`core/routing` 只负责分类、规划与子任务分解；`core/execution` 管执行契约、断点、证据、
验证和最终回复；`core/safety` 管审批、信任、脱敏和有界自治策略；
`core/observability` 保存不能进入 LangGraph state 的运行期事件与协作者。
`core/router.py`、`core/approval.py` 等旧路径在 0.8.x 中仅作为兼容入口，新代码应从上述
子包导入。

首轮 `bigbox_agent` 原型已移至 `archive/bigbox_agent_v0/`，仅供历史参考，不参与测试、
打包或当前 `main.py` 的 LangGraph 主流程。

## 安装

需要 Python 3.11 或更高版本。

```powershell
git clone https://github.com/openboxskill/openboxskill.git
cd openboxskill
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install .
bigbox-agent --web
```

开发与测试安装：

```powershell
python -m pip install -e ".[dev]"
```

Wheel 包含 Python 模块、CLI 入口和 Web 静态资源。Windows 桌面正式发布仍使用
`scripts/build_release.py` 生成并完成烟雾验证的 PyInstaller 目录产物。

启用 MemPalace 长期记忆（推荐安装到独立虚拟环境）：

```powershell
py -3.13 -m venv .mempalace-venv
.mempalace-venv\Scripts\python.exe -m pip install "mempalace>=3.3,<4.0"
.mempalace-venv\Scripts\mempalace.exe init memory\mempalace_inbox --yes --no-llm
```

仓库根目录使用标准名称 `.mempalace-venv` 时，开发版会自动发现侧车；发布版或自定义
安装位置仍建议显式设置 `MEMPALACE_PYTHON` 与 `MEMPALACE_COMMAND`。

未来启用 PostgreSQL 与基础设施客户端：

```powershell
python -m pip install -e ".[infrastructure]"
```

单独试验 curated knowledge 的 Qdrant + FastEmbed 检索：

```powershell
python -m pip install -e ".[knowledge-vector]"
```

该 extra 不进入默认安装或当前 PyInstaller 发布物。首次使用还需要下载 embedding
模型；Windows local mode 同一个数据库目录只能由一个 Qdrant client 进程打开。

## 环境变量

复制配置模板：

```powershell
Copy-Item .env.example .env
```

主要变量：

| 变量 | 用途 | 是否必需 |
|---|---|---|
| `LLM_PROVIDER` | `auto`、`qwen`、`openai` 或 `local` | 否 |
| `QWEN_API_KEY` | Token Plan 专属 Key | 使用 Qwen 时 |
| `QWEN_BASE_URL` | Token Plan OpenAI 兼容端点 | 否 |
| `QWEN_MODEL` | 默认 `qwen3.8-max` | 否 |
| `QWEN_DECISION_MODEL` | 结构化决策专用模型，默认 `qwen3.6-flash` | 否 |
| `QWEN_REASONING_EFFORT` | `low`、`medium` 或 `xhigh` | 否 |
| `QWEN_TEMPERATURE` | Qwen3.8 温度，最低 0.6 | 否 |
| `OPENAI_API_KEY` | OpenAI API Key | 否；为空时使用本地模式 |
| `OPENAI_MODEL` | ChatOpenAI 模型名 | 否 |
| `OPENAI_TEMPERATURE` | 模型温度 | 否 |
| `BIGBOX_MEMORY_DIR` | 本地记忆目录 | 否 |
| `USAGE_LOG_PATH` | 本地用量账本路径，默认 `logs/usage.jsonl` | 否 |
| `CONTEXT_MAX_TOKENS` | 单次模型调用的估算 token 预算，默认 8000 | 否 |
| `CONTEXT_RECENT_ITEM_TOKENS` | 每条近期消息 token 上限，默认 400 | 否 |
| `CONTEXT_MEMORY_ITEM_TOKENS` | 每条长期记忆 token 上限，默认 300 | 否 |
| `CONTEXT_KNOWLEDGE_ITEM_TOKENS` | 每条知识命中 token 上限，默认 600 | 否 |
| `CONTEXT_TOOL_ITEM_TOKENS` | 每条工具历史 token 上限，默认 800 | 否 |
| `TOOL_OUTPUT_RETENTION_DAYS` | 外置工具原文保留天数，默认 7 | 否 |
| `TOOL_OUTPUT_SINGLE_FILE_MAX_BYTES` | 单个工具原文文件上限，默认 10 MiB | 否 |
| `TOOL_OUTPUT_TOTAL_MAX_BYTES` | 工具原文目录总上限，默认 200 MiB | 否 |
| `SUMMARY_SHUTDOWN_TIMEOUT_SECONDS` | 后台摘要关闭等待，最大 5 秒 | 否 |
| `CONTEXT_RECENT_MESSAGES` | 每个 thread 保留的近期消息数，默认 12 | 否 |
| `CONTEXT_LONG_TERM_LIMIT` | 长期语义记忆最大召回数，默认 5 | 否 |
| `CONTEXT_KNOWLEDGE_LIMIT` | 本地知识文件最大命中数，默认 3 | 否 |
| `KNOWLEDGE_VECTOR_ENABLED` | 实验性精选知识向量索引，默认 false | 否 |
| `KNOWLEDGE_QDRANT_MODE` | `local` 使用本地目录，`remote` 使用 `QDRANT_URL`；默认 local | 否 |
| `KNOWLEDGE_EMBEDDING_MODEL` | FastEmbed 模型，默认 `BAAI/bge-small-zh-v1.5` | 否 |
| `AGENT_WORKSPACE` | Work Agent工作区；显式路径优先，默认会从发布目录向上识别源码根 | 否 |
| `MANAGED_WORKTREE_ROOT` | Bigbox 管理的任务隔离副本根目录；默认 `~/.bigbox/worktrees` | 否 |
| `SUBAGENT_MAX_CONCURRENCY` | 独立子 Agent 并发上限，默认 2，最大 4 | 否 |
| `GOAL_CONTINUATION_ENABLED` | 活跃长期目标由应用后台自动续跑，默认 true | 否 |
| `GOAL_CONTINUATION_POLL_SECONDS` | 到期 Goal 扫描间隔，默认 2 秒 | 否 |
| `GOAL_CONTINUATION_DELAY_SECONDS` | 每轮完成后再次推进的最短间隔，默认 1 秒 | 否 |
| `GOAL_CONTINUATION_BUSY_DELAY_SECONDS` | 同任务繁忙或本轮失败时延期时间，默认 5 秒 | 否 |
| `GOAL_CONTINUATION_LEASE_SECONDS` | 自动轮次数据库租约，默认 300 秒；崩溃后可回收 | 否 |
| `MANAGED_PERMISSION_POLICY_PATH` | 部署管理员只读权限策略 JSON；配置损坏时 fail closed | 否 |
| `MANAGED_HOOK_CONFIG_PATH` | 部署管理员只读 `hooks.json` 或含 `[hooks]` 的 `config.toml`；普通用户不可停用 | 否 |
| `ENABLE_COMMAND_TOOLS` | 启用受控项目命令，默认 true | 否 |
| `ENABLE_CODEX_TOOL` | 本机存在 Codex CLI 时启用委托工具，默认 true | 否 |
| `ENABLE_FACTORY_TOOL` | 本机存在 Droid CLI 时启用 Factory 委托，默认 true | 否 |
| `FACTORY_API_KEY` | Factory Droid 认证密钥，只从环境变量读取 | 使用 Factory 时 |
| `FACTORY_MODEL` | 可选 Droid 模型 ID；为空时使用 Factory 默认模型 | 否 |
| `FACTORY_AUTONOMY` | `low` 或 `medium`，默认 `low` | 否 |
| `ENABLE_KIMI_TOOL` | 本机存在 Kimi Code CLI 时启用委托工具，默认 true | 否 |
| `KIMI_MODEL` | 可选 Kimi 模型别名；为空时使用本机默认配置 | 否 |
| `ENABLE_CURSOR_CLOUD_TOOL` | 配置 Cursor Key 后启用 Cloud Agent，默认 true | 否 |
| `ENABLE_MCP_TOOLS` | 连接能力中心中已启用的 MCP server，默认 true | 否 |
| `MCP_CONNECT_TIMEOUT_SECONDS` | 每个 MCP server 初始化超时，默认 10 秒 | 否 |
| `MCP_CALL_TIMEOUT_SECONDS` | 单次 MCP tool 调用超时，默认 30 秒 | 否 |
| `MCP_REQUIRE_APPROVAL` | 所有 MCP tool 强制审批，默认 true | 否 |
| `CURSOR_API_KEY` | Cursor Cloud Agents API Key，仅从本机环境读取 | 使用 Cursor 时 |
| `CURSOR_MODEL` | 可选 Cursor Cloud 模型 ID | 否 |
| `APPROVAL_TIMEOUT_SECONDS` | 风险操作等待审批的秒数，默认 120 | 否 |
| `APPROVAL_MODE` | `gate` 等待审批；`auto_deny` 立即拒绝风险操作 | 否 |
| `CHECKPOINT_ENABLED` | 持久化 run 的 LangGraph 节点边界，默认 true | 否 |
| `CHECKPOINT_RETENTION_DAYS` | checkpoint 最长保留天数，默认 14 | 否 |
| `CHECKPOINT_KEEP_RUNS_PER_THREAD` | 每个会话最多保留的 run 数，默认 20 | 否 |
| `ROUTER_MODE` | `rule`、`shadow` 或 `llm`；默认 shadow 但本地模型强制规则回退 | 否 |
| `ROUTER_CONFIDENCE_FLOOR` | LLM 路由生效的最低置信度，默认 0.60 | 否 |
| `DECISION_TIMEOUT_SECONDS` | 单次结构化决策的统一超时，默认 15 秒 | 否 |
| `PLANNER_MODE` | `rule`、`auto` 或 `llm`；默认仅复杂任务使用 LLM | 否 |
| `VERIFIER_MODE` | `rule`、`auto` 或 `llm`；代码硬护栏始终优先 | 否 |
| `SSE_QUEUE_MAX_EVENTS` | SSE 普通进度事件缓冲上限，默认 256 | 否 |
| `RUN_CANCEL_TIMEOUT_SECONDS` | 断连或关闭时等待 run 回收的秒数，默认 5 | 否 |
| `MEMORY_BACKEND` | `auto`、`local` 或 `mempalace` | 否 |
| `MEMPALACE_WING` | 个人记忆 wing，默认 `bigbox-personal` | 否 |
| `MEMPALACE_PALACE_PATH` | 自定义 palace 路径 | 否 |
| `MEMPALACE_PYTHON` | 隔离 MemPalace 环境的 Python 路径 | 使用侧车时 |
| `MEMPALACE_COMMAND` | 隔离环境的 `mempalace` 命令路径 | 使用侧车时 |
| `MEMPALACE_BACKGROUND_INGEST` | 后台异步处理持久 Outbox | 否 |
| `MEMPALACE_TIMEOUT_SECONDS` | 侧车命令超时 | 否 |
| `MEMPALACE_SHUTDOWN_TIMEOUT_SECONDS` | 应用退出时等待Worker的秒数 | 否 |
| `MEMPALACE_WAKE_UP_MAX_CHARACTERS` | L0/L1 核心记忆字符预算 | 否 |
| `DATABASE_URL` | PostgreSQL 连接地址 | 第二阶段 |
| `QDRANT_URL` | Qdrant 服务地址 | 第二阶段 |
| `QDRANT_API_KEY` | Qdrant API Key | 第二阶段 |
| `N8N_WEBHOOK_URL` | n8n Webhook 地址 | 集成时 |
| `WEB_HOST` | Web Console 监听地址，默认 `127.0.0.1` | 否 |
| `WEB_PORT` | Web Console 端口，默认 `8000` | 否 |
| `WEB_AUTH_ENABLED` | 本机 Web API 会话令牌保护，默认 true | 否 |

`.env` 已被 Git 忽略，不要把真实密钥提交到仓库。

## 配置 Qwen3.8 主 Agent

Qwen3.8 Token Plan 的 Key 以 `sk-sp-` 开头，必须使用 Token Plan 专属端点，不能和
按量付费 DashScope Base URL 混用：

```dotenv
LLM_PROVIDER=qwen
QWEN_API_KEY=在控制台重新生成的密钥
QWEN_BASE_URL=https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1
QWEN_MODEL=qwen3.8-max
QWEN_DECISION_MODEL=qwen3.6-flash
QWEN_REASONING_EFFORT=medium
QWEN_TEMPERATURE=0.6
```

`LLM_PROVIDER=auto` 时的优先级是 Qwen → OpenAI → 本地模式。Manager 会首先使用
Qwen3.8 分析目标和约束，Router 再选择专业 Agent，专业 Agent 复用主模型完成执行。
`qwen3.8-max` 负责主 Agent 的复杂推理；Router、Planner 和 Verifier 使用独立的
非思考 `qwen3.6-flash`，避免结构化决策与深度思考互相干扰并隔离决策成本。

## 启动

### 桌面应用（推荐）

Windows 直接双击项目根目录中的 `启动 Bigbox.bat`。Bigbox 会在独立桌面窗口中打开，
自动选择可用的本机端口；不需要打开浏览器，也不需要记住端口号。关闭桌面窗口后，
对应的后台服务会一并停止。桌面端会自动注入一次性会话令牌。

也可以从命令行启动：

```powershell
python main.py --desktop
```

### 命令行

交互模式：

```powershell
python main.py
```

然后输入：

```text
帮我制定一个AI创业计划
```

执行链为：

```text
Manager Agent
  -> Router: writing
  -> Creative Agent
  -> structured result
```

单次运行适合测试或自动化调用：

```powershell
python main.py --once "帮我制定一个AI创业计划"
```

输出包括 Manager 接单结果、路由信息、执行 Agent、运行模式和最终内容。
`--once` 不提供交互审批界面，因此风险操作会自动拒绝，不会无限等待。

### 本地发布

发布只允许从干净工作树执行。脚本会依次运行全量测试、Ruff、编译检查、PyInstaller
打包和真实 `--once` smoke test，然后生成逐文件 SHA-256 清单；它只打印 tag/push
建议，不会自行发布：

```powershell
python scripts/build_release.py
```

产物位于 `release/Bigbox-AI-Agent-<version>/`，校验信息位于同名
`.MANIFEST.json`。正式 CLI、Web、Desktop 入口统一为根目录 `main.py`。

## Web Console

Web Console 默认通过 `POST /api/ag-ui` 使用
[AG-UI](https://docs.ag-ui.com/) 的 SSE 事件协议。当前支持：

- `RUN_STARTED` / `RUN_FINISHED` / `RUN_ERROR`
- `STEP_STARTED` / `STEP_FINISHED`
- `TEXT_MESSAGE_START` / `TEXT_MESSAGE_CONTENT` / `TEXT_MESSAGE_END`
- `STATE_SNAPSHOT`
- `bigbox.routing` 自定义路由事件

原有 `POST /api/chat` JSON 接口继续保留，供 CLI、n8n 和旧客户端兼容使用。
Final Response 节点通过模型原生 `astream` 发送多个 `TEXT_MESSAGE_CONTENT`；
provider 不支持流式且尚未发送内容时降级为单块回复。普通高频进度在队列满时按类型
合并，审批、最终回复、错误和结束事件不会丢弃。

启动本地控制台：

```powershell
python main.py --web
```

命令会输出带一次性 `token` 的初始地址；请打开该完整地址。页面加载后会把令牌保存到
当前标签页的 `sessionStorage` 并从地址栏移除。直接访问无令牌 API 会返回 401。

控制台提供：

- Qwen/OpenAI/本地 Provider 的配置值、实际运行值、降级链和可验证能力状态
- MemPalace/本地 Memory 状态
- 浏览器对话输入
- Router 任务类型、目标 Agent 和路由原因
- Memory 命中数量
- 最近任务档案
- FastAPI 调试文档：`http://127.0.0.1:8000/api/docs`
- 模型控制舱：切换 Qwen/OpenAI/Local、模型 ID、推理力度和温度

模型控制舱可以更新本地 API Key。读取配置时后端只返回“已配置/未配置”，永远不会把
Key 原文发回浏览器；Key 输入框留空会保留现有值。

配置了 Key 只代表客户端可以构造，不代表端点、模型 ID、认证或 Token Plan 套餐已经
可调用。模型页的“检测当前模型”会在用户点击后借用当前 Runtime generation，发起一次
极小模型请求，并把成功、超时、认证、模型不存在、限流或网络失败等脱敏结果保存到本机
`model_probes.sqlite`。普通页面加载和 `GET /api/status` 只读取最近证据，不联网，也不
消耗 Token；配置切换成功后旧探测证据会失效。

`LLM_PROVIDER=auto` 且两套 Key 都已配置时，运行时会为 Specialist 构造
`Qwen -> OpenAI` 候选链。主 Provider 在真实调用中失败才会进入备用 Provider；两边绑定
完全相同的本轮最小工具集合。备用 Provider 一旦接手，同一任务后续工具轮次继续使用它，
不会反复重试已失败的主 Provider。显式选择 `qwen` 或 `openai` 时不会跨 Provider；用户
取消也不会被误判成故障重试。最终任务结果保留 `model_fallback` 证据，进度面板会显示
实际切换路径。

模型与集成配置使用事务化 Runtime generation：

1. 后端先生成并验证候选 `Settings`，不会提前修改当前配置。
2. 所有 `.env` 变化先写入同目录临时文件。
3. 候选 Runtime 成功启动后，才用一次原子替换提交 `.env` 并发布新 generation。
4. 候选构建、启动或持久化失败时，旧配置会重新启动；API 返回 503，不回显密钥。
5. 如果 Chat 或 AG-UI 任务仍持有 Runtime lease，配置保存返回 409，配置保持不变；
   等任务结束后可重试。权限、Skill、MCP 等已经持久化的能力变更会标记为 deferred，
   并在最后一个活动任务结束后重建。
6. 相同配置返回 `status="skipped"`，不重建 Runtime，也不写 `.env`。

`GET /api/status`、模型页和集成页会显示当前 generation、phase、活动 lease 数和
deferred 状态；模型诊断同时返回无密钥指纹、Provider 候选链和最近探测状态。这些字段
不包含 Key、提示词、模型回复或 Provider 原始错误文本。

默认只监听本机回环地址并使用每进程随机会话令牌。该令牌只解决同一台机器上其他进程
误调用本地 API 的问题，不替代 HTTPS、限流或防火墙；不要把 `WEB_HOST` 改为
`0.0.0.0` 暴露到公网。

## v0.3 安全与审批边界

- 新安装默认只授权 `AGENT_WORKSPACE`；额外目录必须在能力中心显式添加。
- 读取类工具可直接执行；未标注工具按高风险处理并默认要求审批。
- 文件写入、受控命令和本机委托在授权不明确时审批；删除、完整命令和外部写入始终审批。
- Web 与交互 CLI 可批准或拒绝；拒绝、超时、取消及无 Broker 都按不执行处理。
- 审批参数只存在于当前进程内；审批索引以不含参数的形式写入
  `BIGBOX_MEMORY_DIR/approvals.sqlite`。重启后旧审批不能直接批准，用户必须显式恢复原 run，
  系统重新执行权限链并生成新的实时审批 ID。
- `WEB_AUTH_ENABLED=false` 仅用于受信任的兼容环境，不建议日常关闭。

### Run checkpoint 与恢复

启用 `CHECKPOINT_ENABLED` 后，节点边界写入
`BIGBOX_MEMORY_DIR/checkpoints.sqlite`。失败的 run 可使用原 `run_id` 从最近节点边界继续；
已完成的同 ID 请求直接返回持久 state，不会重复执行。`GET /api/runs/{run_id}` 可查询
`running`、`waiting`、`failed`、`recoverable` 或 `complete` 状态。启动时遗留的 running
run 按是否存在节点快照自动归为 recoverable 或 failed。它不重放进行中的网络请求、外部
子进程或旧审批；待审批 run 只能从节点边界显式恢复并重新审批。

## Memory API

```python
from memory.memory import MemoryManager

memory = MemoryManager("memory/data")
memory.save_user_info({"name": "Bigbox", "goal": "构建个人AI操作系统"})
memory.add_knowledge("profile.md", "# 我的知识库")
matches = memory.search_knowledge("知识库")
history = memory.get_conversations(limit=10)
```

`MEMORY_BACKEND=auto` 是默认设置：配置 `MEMPALACE_PYTHON` 后启用隔离侧车；若
MemPalace 直接安装在 Bigbox 环境中，也可兼容启用；两者都没有时回退本地 JSONL。
每次任务前，从个人 wing 加载 L0/L1 核心记忆，并在该 wing 内执行 L3 语义召回；
每次任务后把原始 transcript 写入持久 Outbox，由后台侧车异步建索引。

默认不在交互请求中运行较重的 embedding。可以定期批量索引：

```powershell
.mempalace-venv\Scripts\mempalace.exe mine memory/mempalace_inbox --mode convos --wing bigbox-personal
```

默认设置 `MEMPALACE_BACKGROUND_INGEST=true` 后会自动异步调用官方 CLI。无论
MemPalace 是否可用，本地 JSONL 审计记录都会保留。

`VectorMemory` 只服务 MemPalace 对话记忆；Qdrant 只能实现独立的
`KnowledgeIndex`，其内容来自 `memory/knowledge/` Markdown 派生索引。Markdown
始终是精选知识事实源，且实验开关默认关闭。结构化任务与审计数据未来可迁移到
PostgreSQL；连接信息已进入 Settings，但当前不主动连接外部数据库。

## 添加新的 Agent

1. 在 `agents/` 创建继承 `BaseAgent` 的类。
2. 在 `core/graph.py` 的 `agents` 字典注册实例。
3. 在 `AgentRouter` 中增加任务类型映射。
4. 为 LangGraph 增加节点、条件路由和到 `END` 的边。
5. 添加路由和图执行测试。

```python
from core.agent import BaseAgent


class FinanceAgent(BaseAgent):
    def __init__(self, model=None):
        super().__init__(
            name="finance_agent",
            role="财务Agent",
            system_prompt="你负责预算、现金流和财务风险分析。",
            model=model,
        )
```

## 添加工具

当前 Work Agent 会自动加载：

- `list_workspace_files` / `read_workspace_file` / `write_workspace_file`
- `run_project_command`
- `delegate_to_codex`（检测到本机 Codex CLI 时）
- `delegate_to_factory_droid`（检测到 Factory Droid CLI 时）
- `delegate_to_kimi_code`（检测到 Kimi Code CLI 时）
- `delegate_to_cursor_cloud`（配置 Cursor Cloud API Key 后）
- `get_cursor_cloud_usage`（查询 Cursor 官方 Token 用量）
- `read_web_page`
- `call_n8n_webhook`（配置 `N8N_WEBHOOK_URL` 后）
- `mcp__<server>__<tool>`（能力中心中 MCP server 完成真实 initialize 后）
- `fetch_wechat_article`（发现并启用受信的 `fetch-wechat-article` Skill 后）

项目命令不经过 shell，只允许工作区 Python 脚本、pytest、Ruff、compileall 与只读 Git
命令。文件工具禁止访问 `.env`、`.git` 和 Context Engine 会话数据。Codex 使用
`workspace-write` 沙箱运行；写入和执行类工具只会提供给当前权限策略指定的 Manager 或
Work Agent。

每个任务可在输入框旁切换 `Plan` / `Build`。模式随任务持久化并由分叉继承：Build 继续
按照用户本轮明确意图签发最小 ToolGrant；Plan 则在服务端强制只读，即使消息中出现修改、
执行、删除、推送或发布要求，也不会把相应工具绑定给模型。任务运行中、存在排队消息或
可恢复检查点时不能切换模式，避免恢复时扩大既有授权。

权限中心可选择代码任务由“知知”主 Agent 直接完成，或交给 Work Agent。新安装和旧版
默认配置使用主 Agent 直接执行，避免工具已经挂载却仍被固定路由转交；选择 Work Agent 时
可同时卸载主 Agent 的工作区工具。这个选项只改变执行归属，不扩大 ToolGrant、目录范围、
命令模式或审批权限。权限热加载期间，普通 API 请求持有运行时 generation 租约，旧数据库
会等最后一个响应结束后再关闭，不会因配置重建打断任务列表或会话详情读取。

主 Agent 的运行提示词与这条策略使用同一语义：执行归属为 Manager 且工具已绑定时必须
直接完成具体产出，不能再以“协调 Agent”为由声称只有读取权限。明确修改、执行或权限诊断
请求由确定性动作护栏直接进入执行路由，不再先调用一次随后必定被丢弃的决策模型。

多个桌面窗口各自保留当前选中的任务，不会互相抢焦点；任务变更和运行完成通过不含正文的
浏览器失效事件即时通知其他窗口。服务端轮询仍用于发现手机与自动任务变更，但后台窗口降为
30 秒一次，回到前台立即刷新，避免多个窗口重复压测任务索引和 SQLite。

任务侧栏支持鼠标拖拽和 `Alt+↑/↓` 键盘排序。浏览器只提交移动任务及前/后锚点，服务端按
同项目、置顶、归档 lane 计算完整顺序并写回权威 Session JSON；分页页面不会提交残缺数组。
多文件更新先写无正文 journal，进程中断后启动自动回放；摘要 SQLite 删除重建后顺序不丢，
另一个桌面窗口会通过同一失效通道立即看到新顺序。

任务菜单的“移”可把完整任务迁移到另一个已授权项目，也可解绑为个人对话；任务还可以直接
拖到目标项目标题。迁移不是侧栏换组：服务端用任务 revision 和唯一迁移 ID 做冲突检查与
幂等提交，并在整个检查/写入期间阻断新运行和新关联对象。目标选定后先显示关联对象预检：
未完成 Goal 可按新项目做语义重启并保持暂停；Automation 会先暂停、改绑目标项目，再恢复原
启用状态；干净 worktree 可在保留 Git 分支的前提下清理。每项都要单独勾选，正在运行的
Goal/Automation，以及脏、失联或错误 worktree 仍会封锁。各存储都保存同一 move ID，进程在
Session 写入前后中断都能继续，不重复重置 Goal。成功后保留消息、标题、置顶、归档、分叉/
接力来源和摘要，但强制回到 Plan，清空任务临时权限、已选文件和 worktree 别名；迁移收据
只保存不透明项目 ID，不复制绝对路径。

权限中心还支持用户级细粒度规则：按授权根目录填写禁止路径和只读路径，并以参数数组前缀
设置允许或禁止的命令。禁止规则优先；路径规则同时检查用户输入路径与符号链接解析后的
真实路径，不能通过链接别名绕过。规则保存在用户配置目录而不是项目仓库，变更审计只记录
哈希和数量，不复制路径或命令内容。启用路径规则后，无法逐路径证明安全的 MCP、受管 Git
和本机/云端编码委派会从运行时撤下；普通命令也必须有显式允许前缀。配置损坏时文件与命令
能力默认封锁，重新保存有效规则后才恢复。

单个任务还可保存一层临时收缩规则：选择更小的目录范围，追加禁止/只读路径，并进一步
收窄命令允许或禁止前缀。它只能减少用户级权限，不能加入全局授权范围外的目录，也不能
覆盖全局禁止规则。规则随任务和分叉快照持久化，自动任务复用目标任务的同一版本；任务
运行中、有排队消息或存在可恢复检查点时禁止修改。受管 worktree 会把源项目范围映射到
隔离副本，但不会借此扩大目录权限。每次拦截会产生不含路径和命令原文的结构化说明，页面
实时显示并在任务恢复后继续可见；损坏的任务规则在执行、会话接口和页面三处统一封锁。

任务规则拦截一次具体文件或命令调用时，用户可以在运行中的审批卡片选择“仅允许这一次”。
例外绑定当前 run、工具调用和完整参数指纹，只忽略最初命中的一条任务规则；另一条任务规则、
全局禁止、授权目录外、Plan 模式、损坏配置、工具内置保护和动作账本都不能被绕过。自动任务
使用自动拒绝审批，因此不会自行扩大权限。权限页的“规则试算”复用同一服务端检查器但不
执行工具；命中历史按任务持久化并支持范围、结果、规则和工具筛选，只保存 run 哈希、规则
指纹和结构化结果，不保存路径、命令或参数原文。

当前任务规则可以保存为可复用模板。模板只复制任务级目录、禁止/只读路径及命令前缀，
不保存 Plan/Build、审批结果、单次例外或工具参数；应用时会按当前全局与管理员边界重新校验。
部署方还可通过 `MANAGED_PERMISSION_POLICY_PATH` 指定普通用户接口无法修改的只读 JSON 策略，
对目录、路径规则、命令模式、Manager 工具访问和执行归属设置最大权限。配置路径存在但文件
缺失或无效时，文件、命令、委派、MCP 和受管 Git 统一 fail closed。

管理员策略示例：

```json
{
  "allowed_roots": ["C:\\Projects"],
  "denied_paths": ["**/*.key", "private/**"],
  "read_only_paths": ["docs/published/**"],
  "allowed_commands": [["python", "-m", "pytest"], ["git", "status"]],
  "denied_commands": [["git", "push"]],
  "max_command_mode": "controlled",
  "manager_access_allowed": false,
  "forced_execution_owner": "work"
}
```

Hook 与 Codex 一样按层累积读取：个人 `~/.codex/hooks.json` 和 `config.toml`、当前项目
`.codex/hooks.json` 和 `config.toml`、`MANAGED_HOOK_CONFIG_PATH` 指定的管理员配置，以及
可信插件声明的 Hook。个人、项目和插件命令按完整定义哈希单独信任；项目 `.codex` 层还需
独立信任，文件变化后自动失效。管理员 Hook 由部署策略信任并在界面标为锁定，普通用户
不能停用。JSON 与 TOML 同层同时声明时不会互相覆盖，而是全部加载并显示合并警告。

项目面板可以设置仅保存在 Bigbox 本机的项目默认 Plan/Build；它不会在仓库中创建隐藏
配置或弄脏 Git 工作区。任务没有用户显式模式时才采用项目默认值，用户对单个任务的选择
始终优先。面板同时展示当前目录真正生效的全局、仓库根和逐层
`AGENTS.md` / `AGENTS.override.md`，包括优先顺序、来源、截断状态和内容哈希；这一视图
与 Agent 运行时共用同一个规则加载器。项目默认同样适用于自动任务和受管 worktree 的
源项目，任务列表会标明 Plan/Build 及“项目默认”来源。

项目规则编辑器只允许修改所选项目内的 `AGENTS.md` 或 `AGENTS.override.md`，全局规则
保持只读。每次写入必须先由服务端生成 unified diff，再使用与预览内容绑定的一次性凭证
明确确认；基准 SHA-256 会阻止覆盖预览后的外部修改。实际写入复用任务级和全局文件权限，
Plan 模式、活动/排队/可恢复任务以及只读或禁止路径都会拒绝，成功后执行同目录原子替换、
立即失效规则缓存，并只审计路径及前后哈希而不保存规则正文。

成功编辑的规则正文另存于独立的本机版本表，用于恢复，不混入值无关审计表；每个目标文件
按内容哈希去重并最多保留 100 版。历史列表只显示时间、大小和哈希，用户载入某一版后仍需
重新预览当前文件到历史内容的 diff 并确认，恢复不会绕过当前任务模式、权限或并发校验。
单个历史版本和某一规则文件的全部本机历史都可显式确认删除；清理只作用于恢复材料，
不会修改当前生效的规则文件，删除记录与值无关审计在同一个 SQLite 事务中提交。

项目目录另有保存在 Bigbox 本机数据库的随机 `project_id`，不会向仓库写标记文件。聊天
Session 同时保存规范化路径和该 ID；目录移动且只有一个同源 checkout 时 ID 可以续用，
多个 checkout 同时存在则拒绝根据来源猜选。可选 `portable_key` 只是一段由去凭据 Git
origin 计算的 SHA-256，不保存或返回远端 URL。项目列表批量解析身份共用一次 SQLite
连接。加密手机连接器优先传递 opaque ID，并从返回值剥离 Windows 绝对路径；项目规则的
查看、历史、diff、确认写入和清理直接复用桌面 API，所以移动端不会获得额外文件权限。

每台 Bigbox 安装还有随机持久的 `project_host_id`。来自另一台电脑的项目引用不会凭
portable key 自动落到某个目录：客户端先读取所有同源候选，用户明确选择并确认后才保存
`外部 host/project -> 本机 project_id` 映射。映射可以查看和确认删除，新增、改绑、删除
都留下只含 ID、哈希和时间的审计；portable key 改变或映射不存在时项目访问立即失败。

移动连接器不再局限于固定的 `remote-mobile` 对话。手机可分页搜索权威任务列表、读取最多
200 条公开用户/助手消息、继续指定任务，以及改名、置顶、归档、切换 Plan/Build、分叉和
删除。所有动作调用桌面已有 Session API，因此活动/排队/recoverable、归档前删除等边界
保持一致。移动任务视图采用字段白名单，不返回任务权限、execution trace、工具结果或本机
项目路径；项目上下文只携带 opaque project/host ID、portable key 和项目内相对路径。

Android 客户端直接展示这份权威任务目录，可打开并继续指定任务，也可重命名、置顶、归档
恢复、切换 Plan/Build、分叉和确认删除。项目迁移先发送 revision-bound 预检，手机明确展示
Goal 语义重启、Automation 改绑和干净 worktree 清理影响后才允许确认；执行使用唯一 move ID
复用桌面事务。外部 host/project 仍只经显式绑定解析，缺少绑定时返回加密的结构化错误，不会
降级为路径传输或 portable key 猜选。预检和结果白名单不包含 Goal run/lease/evidence、Automation
prompt/pending execution、worktree 路径/repo root、任务权限或 execution trace。

跨主机 Session 接力同样经由加密连接器，但不会复制整份 Session JSON。源主机只导出最多
200 条公开用户/助手消息、标题、源模式、项目外部身份和相对路径，并以规范 JSON 的
SHA-256 校验完整性；checkpoint、审批、Goal、摘要、工具结果、执行轨迹、任务权限和绝对
路径都不进入接力包。目标主机必须先显式绑定源项目身份，随后以 transfer ID 派生的确定性
任务 ID 原子创建新任务；重试返回同一任务，不覆盖已有任务。导入任务总是从 Plan 模式和
空任务权限开始，源 Build 模式只作为来源信息保留，须由用户在目标主机重新确认执行边界。

未完成 Goal 可以在同一个内容接力上继续移交。桌面端“移交”会下载一个 JSON 接力文件并
原子暂停源 Goal，避免两台电脑的自动续跑同时推进；目标端“导入目标”先验证项目绑定、
Session/Goal 双层 revision 和完整性，再创建 Plan 模式任务与 paused Goal。若源任务存在
recoverable checkpoint，接力包只记录 `semantic_restart`、是否可恢复以及最后公开节点名，
不复制 checkpoint channel、pending write、run ID、审批或工具状态。目标机检查后须手动点击
“恢复”才会开始新一轮。跨 Session JSON 与 Goal SQLite 的写入由持久 pending 记录衔接，
进程中途退出后会在下次启动自动补齐；目标已有未完成 Goal 时标记冲突且不覆盖，用户清除
原 Goal 后可对同一接力包幂等重试，也可明确丢弃冲突接力以清除暂存内容。桌面导入发现
外部项目尚未绑定时会列出所有本机同源 checkout，必须由用户在对话框中点选后才建立映射；
即使只有一个候选也不自动选择。手机连接器也提供 Goal 查看、创建、编辑、暂停/恢复及
确认式接力，返回字段不含 lease、continuation run ID、原始证据或本机路径。

### 用户级 Skills 与跨会话能力

Bigbox 从当前用户的 `.codex/skills`、`.agents/skills` 和 `.cursor/skills` 扫描 Skill。
启停状态写入 `%APPDATA%\Bigbox-AI-Agent\config\capabilities.json`，因此不属于某个
聊天会话；当前会话、新建会话和应用重启后读取的是同一份能力清单。能力中心修改 Skill
状态后会自动重建运行时，下一轮请求立即生效。

Skill 被扫描到不等于其中的任意脚本都会执行。Bigbox 只为具有受信适配器的 Skill 注册
工具；适配器固定脚本入口、参数、域名、超时、输出上限和风险等级。当前
`fetch-wechat-article` 适配器只允许读取 `https://mp.weixin.qq.com/s/...`，使用参数数组
调用本机 Node，不经过 shell。未知 Skill 仍可在能力中心查看和启停，但不会自动获得代码
执行权限。

运行时的工具目录是用户级的；每轮 `allowed_tools` 只是根据当前请求签发的最小权限 Grant，
不会改变能力是否已安装。

### Codex 兼容插件

能力中心会只读识别用户 Codex 插件缓存中的 `.codex-plugin/plugin.json`，也可从当前项目
或显式授权目录把本机插件原子复制到 Bigbox 的管理目录。安装不等于信任：新插件默认
停用，必须由用户把信任绑定到当前插件全内容的 SHA-256 指纹后才能启用；任何文件变化
都会使信任失效并停止有效加载。也可登记 Ed25519 发布者公钥，让信任绑定到通过签名验证
的当前内容；撤销发布者密钥会立即停用所有依赖该密钥的插件并重建运行时。Bigbox 不接收
或保存发布者私钥。

安装、信任、取消信任、启停和移除均写入持久化安全记录。移除只会把 Bigbox 自己管理
的副本移动到其 `.trash`，不会改动 Codex 缓存或任意外部插件目录。只有“可信且启用”的
插件会贡献 Skill、`.app.json` 注册映射和 `.mcp.json` server；App 仅映射到底层 MCP，
不会作为脚本执行。插件 MCP 使用稳定只读 ID 接入既有审批链，环境值只允许 `${ENV_VAR}`
引用，公开接口不会返回环境值。能力中心还会发现项目 `.agents/plugins/marketplace.json`、
兼容 `.claude-plugin/marketplace.json` 及个人 `~/.agents/plugins/marketplace.json`：Git 来源
解析并记录完整 commit SHA，NPM 来源先解析精确版本、用 `npm pack --ignore-scripts` 下载，
再校验 registry 的 SHA-512 并以拒绝链接、设备和路径穿越的方式解包。安装通过临时目录
核验后原子复制，下载来源收据持久化；同一来源的已安装副本若被修改不会伪装为幂等成功，
新提交或新版本与旧版并存，且仍从“未信任、未启用”开始。
引用且公开接口永不返回实际值。无同名本地 MCP 的 App 会明确显示需要外部注册连接。

插件生命周期 Hook 使用第二层、按定义哈希绑定的命令信任；插件本身可信不会自动授权其
Hook。能力中心逐条显示事件、匹配范围、命令、同步/后台模式、超时与当前定义哈希，可独立
信任和停用。支持 `SessionStart`/`SessionEnd`、`UserPromptSubmit`、`PreToolUse`、
`PermissionRequest`、`PostToolUse`、`PreCompact`/`PostCompact`、`SubagentStart`/
`SubagentStop` 和 `Stop`。多个同步匹配项并行运行；后台 Hook 每个会话最多并发 8 个且不能
批准、拒绝或改写触发操作。Hook 在真实项目目录运行，只收到缩减后的环境；输入、输出、
超时和上下文均有硬上限，超时或输出超限会终止整个进程树。`PreToolUse` 改写后的参数必须
重新经过风险、任务/全局权限、审批和动作账本。归档和永久删除只触发一次同步
`SessionEnd`；执行记录只持久化状态、耗时和输入输出哈希，不保存正文。

Kimi Code 默认保留 CLI 自身的权限确认，不开启自动授权。只有用户明确要求修改项目，
且工具调用传入 `allow_edits=true` 时才启用 `--auto`；集成不会使用 `--yolo`。

```python
from tools.registry import ToolRegistry

registry = ToolRegistry()


def create_task(title: str) -> dict[str, str]:
    """Create one work task."""
    return {"title": title, "status": "created"}


registry.register_function(
    create_task,
    name="create_task",
    description="创建一条工作任务",
)
```

`ExternalAPITool` 可作为 n8n、Codex、Factory.ai 和其他 Web API 的统一 JSON 连接基础；
生产环境应增加域名白名单、重试、速率限制、审批与审计。

MCP server 配置只是连接授权，不代表其工具自动可信。Bigbox 默认把所有 MCP tool 标为
外部执行并逐次审批，不采信 server annotation 降低风险；只有显式设置
`MCP_REQUIRE_APPROVAL=false` 后，逐 server 配置的只读工具白名单才免审批。stdio 只执行
解析后的 executable 与参数，不经过 shell；子进程只继承 SDK 的基础环境白名单和用户
显式配置的环境变量。HTTP/SSE 仅接受 `http/https`，非 loopback URL 会在能力中心标出
“外部数据连接”。reset 与 shutdown 会关闭 session、transport 和 stdio 子进程。

MCP 当前锁定稳定 v1：`mcp>=1.28,<2`。版本依据和真实 stdio spike 见
[`docs/MCP_SDK_DECISION.md`](docs/MCP_SDK_DECISION.md)。

## 测试

```powershell
python -m pytest -q
python -m ruff check .
python -m compileall -q core agents config memory tools context capabilities web usage evals mobile
python -m pytest -q mobile/relay/tests
python -m evals.runner --mode rule --strict
```

`.github/workflows/ci.yml` 在 `windows-latest` 的 Python 3.11 与 3.13 上执行同一组必过命令。
Linux/Python 3.13 目前只作为非阻断观察任务，不代表项目已经正式支持 Linux。

决策规则的可重复评测：

```powershell
python -m evals.runner --mode rule
python -m evals.runner --mode rule --output evals/reports/rule.json
```

首批 38 条人工期望和解释见 `evals/`。生成的 report 含请求文本和时效性指标，默认不进入
Git；LLM shadow 尚未实现时会明确返回 `status="unavailable"`，不会伪造在线评测结果。

curated knowledge 的 20 条准入评测：

```powershell
python -m evals.knowledge_runner
python -m evals.knowledge_runner --output evals/reports/knowledge.json
```

其中 10 条为字面查询、10 条为同义改写。只有 hybrid 提高同义查询 recall@5 且不明显
损伤字面查询时才会得到 `admitted=true`；依赖、模型或后端不可用时状态为
`unavailable`，检索继续使用 Markdown 词法回退。当前测量与不开默认开关的原因见
[`docs/QDRANT_KNOWLEDGE_EXPERIMENT.md`](docs/QDRANT_KNOWLEDGE_EXPERIMENT.md)。

## v0.8 可信执行边界

- Session JSON/JSONL 继续是会话与审计事实源；Checkpoint 只保存图恢复状态。
- MemPalace 与 Qdrant 都是可降级派生侧车，失败不影响本地权威记录和正常执行。
- Tool Catalog 只表示能力存在；Tool Grant 才表示本轮可调用，审批不能扩大 Grant。
- Action Ledger 独立记录有副作用动作及恢复状态，不替代 Session、Checkpoint 或 Outbox。
- Android 仍通过端到端加密 Relay 使用 Bigbox；Relay 仅保留密文并执行 TTL、配额和
  存储 readiness 检查。

## 开源、隐私与贡献

Bigbox AI Agent 使用 [MIT License](LICENSE) 开源。贡献流程见
[CONTRIBUTING.md](CONTRIBUTING.md)，社区行为约定见
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)，安全漏洞请按
[SECURITY.md](SECURITY.md) 私密报告。

仓库不会包含本机 `.env`、Session、JSONL 审计记录、MemPalace inbox/outbox、运行日志、
Checkpoint、Action Ledger、上传附件或构建产物。Fork、Issue 和 Pull Request 中也不要
提交这些内容。将 Web Console 或 Relay 暴露到公网前，部署者必须替换示例凭据并自行配置
TLS、访问控制、速率限制和备份策略。

## 参考

- [LangGraph 官方概览](https://docs.langchain.com/oss/python/langgraph/overview)
- [LangChain Tools 官方文档](https://docs.langchain.com/oss/python/langchain/tools)
- [ChatOpenAI 官方集成文档](https://docs.langchain.com/oss/python/integrations/chat/openai)
- [MemPalace 官方 Python API](https://mempalaceofficial.com/reference/python-api.html)
- [Qwen Token Plan 快速开始](https://platform.qianwenai.com/docs/token-plan/quickstart)
- [Qwen 文本生成模型](https://platform.qianwenai.com/docs/developer-guides/getting-started/text-generation-models)
