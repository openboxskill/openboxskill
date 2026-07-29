# Bigbox-AI-Agent v0.8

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
- SQLite Action Ledger 在副作用前持久化动作身份，跨进程恢复时拒绝不安全重放
- 超过 2,000 token 的工具原文脱敏外置，并通过 opaque reference 分页回查
- 长会话以 revision + compare-and-swap 维护派生摘要，原始 Session 仍是事实源
- 两个以上显式独立交付物按稳定 subtask id 顺序执行；依赖步骤保持单任务
- 四个职责明确的 Agent：总管、知识库、工作执行、创意
- 用户资料、对话记录、知识文件三类本地记忆接口
- 独立 MemPalace 个人记忆侧车、异步归档与分层语义召回
- 基于 LangChain `StructuredTool` 的工具注册框架
- 默认优先使用 Qwen3.8 Token Plan，其次 OpenAI；无 Key 时进入本地模式
- 本地 FastAPI Web Console：对话、状态、路由轨迹与任务档案
- AG-UI 标准事件流：实时展示运行生命周期、路由、Agent 步骤和最终回复真流式分片
- Runtime generation 与事务化配置：候选运行时验证成功后一次提交，失败自动回滚，
  活动任务不会被配置保存中途关闭
- Context Engine v0.2：分层组装、线程持久化、上下文预算与重启恢复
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

会话保存在 `memory/data/sessions/<thread-id>.json`，因此刷新页面或重启桌面应用后仍能
恢复。默认上下文预算为 8,000 个 `cl100k_base` 估算 token；超过预算时从工具历史等
低优先级层开始丢弃。`context_stats` 会记录估算器、各层 token、被丢弃层和截断状态。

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
Bigbox-AI-Agent/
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
git clone https://github.com/bigboxhavegift/Bigbox-AI-Agent.git
cd Bigbox-AI-Agent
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
| `QWEN_MODEL` | 默认 `qwen3.8-max-preview` | 否 |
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
QWEN_MODEL=qwen3.8-max-preview
QWEN_DECISION_MODEL=qwen3.6-flash
QWEN_REASONING_EFFORT=xhigh
QWEN_TEMPERATURE=0.6
```

`LLM_PROVIDER=auto` 时的优先级是 Qwen → OpenAI → 本地模式。Manager 会首先使用
Qwen3.8 分析目标和约束，Router 再选择专业 Agent，专业 Agent 复用主模型完成执行。
`qwen3.8-max-preview` 是强制思考的预览模型，不适合 Function Calling 结构化决策；
Router、Planner 和 Verifier 因此使用独立的非思考 `qwen3.6-flash`，避免协议冲突并
隔离决策成本。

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

- Qwen/OpenAI/本地 provider 和当前模型状态
- MemPalace/本地 Memory 状态
- 浏览器对话输入
- Router 任务类型、目标 Agent 和路由原因
- Memory 命中数量
- 最近任务档案
- FastAPI 调试文档：`http://127.0.0.1:8000/api/docs`
- 模型控制舱：切换 Qwen/OpenAI/Local、模型 ID、推理力度和温度

模型控制舱可以更新本地 API Key。读取配置时后端只返回“已配置/未配置”，永远不会把
Key 原文发回浏览器；Key 输入框留空会保留现有值。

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
deferred 状态；这些诊断字段不包含配置值或密钥。

默认只监听本机回环地址并使用每进程随机会话令牌。该令牌只解决同一台机器上其他进程
误调用本地 API 的问题，不替代 HTTPS、限流或防火墙；不要把 `WEB_HOST` 改为
`0.0.0.0` 暴露到公网。

## v0.3 安全与审批边界

- 新安装默认只授权 `AGENT_WORKSPACE`；额外目录必须在能力中心显式添加。
- 读取类工具可直接执行；未标注工具按高风险处理并默认要求审批。
- 文件写入、受控命令和本机委托在授权不明确时审批；删除、完整命令和外部写入始终审批。
- Web 与交互 CLI 可批准或拒绝；拒绝、超时、取消及无 Broker 都按不执行处理。
- 审批只存在于当前进程内。应用崩溃或重启后，待审批任务不会恢复或继续执行。
- `WEB_AUTH_ENABLED=false` 仅用于受信任的兼容环境，不建议日常关闭。

### Run checkpoint 与恢复

启用 `CHECKPOINT_ENABLED` 后，节点边界写入
`BIGBOX_MEMORY_DIR/checkpoints.sqlite`。失败的 run 可使用原 `run_id` 从最近节点边界继续；
已完成的同 ID 请求直接返回持久 state，不会重复执行。`GET /api/runs/{run_id}` 可查询
`running`、`waiting`、`failed`、`recoverable` 或 `complete` 状态。它不恢复进行中的网络
请求、外部子进程或待审批操作；这些边界仍按失败关闭处理。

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
`workspace-write` 沙箱运行；写入和执行类工具只提供给 Work Agent。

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
