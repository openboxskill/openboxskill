# Bigbox-AI-Agent 迭代总方案 V2（按当前仓库可直接施工）

> 状态：Proposed
>
> 编制日期：2026-07-27
>
> 适用范围：个人、单用户、单机 Windows 桌面部署
>
> 当前基线：Python 3.13.5；181 tests collected / 181 passed；Ruff 与 compileall 通过
>
> 与旧方案关系：`docs/ITERATION_MASTER_PLAN.md` 保留为方向性资料；本文是新的执行基线。

---

## 0. 如何使用本文

本文不是“一次性喂给编码 Agent 的超长提示词”，而是项目施工手册。

执行时必须遵守：

1. 一次只执行一个 Phase。
2. Phase 开始前重新读取本 Phase 涉及的真实代码，提示中的符号若已漂移，以代码为准。
3. Phase 结束后先跑局部测试，再跑全量测试；测试失败时禁止进入下一 Phase。
4. 每个 Phase 一个独立 commit；任何 Phase 都应能单独回滚。
5. 配置默认值必须保持旧安装可启动；危险能力例外，必须向更安全的默认值迁移。
6. 真实模型、真实 MemPalace、真实 MCP 只用于人工验收，自动测试必须离线、隔离、可重复。
7. 本文中的“恢复”必须注明恢复粒度。未特别说明时，Checkpoint 只保证节点边界恢复，
   不保证正在执行的模型请求、子进程或外部副作用在崩溃后原地续跑。

每个 Phase 的固定交付格式：

```text
变更文件：
新增测试：
局部验收：
全量验收：
人工验收：
回滚点：
已知限制：
```

---

## 1. 当前事实基线

### 1.1 仓库状态

- 当前分支：`main`。
- 当前仓库没有任何 commit，现有项目文件全部显示为 untracked。
- 在建立初始基线前，不能执行“每 Phase 一个 commit”的迭代纪律。
- 当前测试目录包含 34 个测试文件，测试收集数为 181。
- 当前验证结果：

```powershell
python -m pytest -q
# 181 passed, 2 warnings

python -m ruff check .
# All checks passed

python -m compileall -q core agents config memory tools context capabilities web usage evals
# exit 0
```

### 1.2 当前核心结构

| 区域 | 当前文件/符号 | 当前职责 | 已确认问题 |
|---|---|---|---|
| Graph | `core/graph.py::AgentState`、`AgentGraph.invoke`、`build_graph` | 路由、计划、执行、验证 | 同步；无 checkpointer；回调存入 state |
| Agent | `core/agent.py::BaseAgent.run` | 同步 ReAct 工具循环 | 最多 16 轮；无最终回复独立节点 |
| Router | `core/router.py::AgentRouter` | 关键词路由 | 可解释、便宜，但对表达变化敏感 |
| Planner/Verifier | `core/autonomy.py` | 规则计划与规则验证 | 能兜底，但不适合复杂多目标任务 |
| Context | `context/engine.py::ContextEngine` | 7 层上下文装配 | 字符预算；超长工具结果会挤占上下文 |
| Session | `context/session_store.py::SessionStore` | 对话历史 JSON | 当前应继续作为对话历史事实源 |
| Conversation memory | `memory/mempalace.py` | MemPalace 侧车、Outbox、L0/L1/L3 | 已完成真实 E2E，不得被 Qdrant 替代 |
| Curated knowledge | `memory/memory.py::search_knowledge` | Markdown 词法检索 | 与会话记忆职责不同，可独立增强 |
| Tools | `tools/defaults.py`、`tools/registry.py` | 文件、命令、委托、外部调用 | 无运行时风险门 |
| Permissions | `capabilities/manager.py` | roots、command mode、MCP 配置 | 默认含 Desktop/Documents |
| Web | `web/app.py::create_app` | 40+ API、SSE、runtime | 1047 行；零本机 token；重复路由/计划 |
| Desktop | `desktop.py` | pywebview + 本机 uvicorn | Windows 优先，符合当前产品范围 |
| Legacy | `src/bigbox_agent` | v0.0 原型 | `pyproject` CLI 入口仍指向旧原型 |

### 1.3 不允许破坏的已验证能力

以下是硬性回归边界：

1. Bigbox 自己的 JSONL/session 数据是审计和对话历史事实源。
2. MemPalace 是隔离侧车，失败时必须降级为空召回，不能阻断正常回复。
3. MemPalace Outbox 的 `pending`、中断的 `processing`、`failed` 必须能在 lifespan 恢复。
4. Windows 子进程桥接必须保留显式 UTF-8 解码、ASCII-safe JSON 和 `sys.path` 修复。
5. `.mempalace-venv` 的隐式发现仅适用于默认 `memory/data`，测试和自定义 root 不得误接
   用户真实记忆。
6. shutdown 只在 `MEMPALACE_SHUTDOWN_TIMEOUT_SECONDS` 内等待 worker。
7. 短文本不能因为空段落被 MemPalace 的 30 字符噪声门槛丢弃。
8. AG-UI 既有事件类型必须向后兼容；新增语义优先使用 CustomEvent。

---

## 2. 真实目标、非目标与非功能要求

### 2.1 本轮总目标

把 Bigbox 从“功能完整但靠提示词约束的个人 Agent”升级为：

- 默认安全、危险操作有运行时门；
- 执行状态有明确事实源，可在节点边界恢复；
- 决策能力可评测、可降级、可逐步启用；
- 最终回复真流式，且不会把 verifier 会丢弃的草稿展示给用户；
- 长会话上下文成本受控；
- MemPalace、curated knowledge、checkpoint、session 各自边界清楚；
- MCP 和发布链路可维护、可锁版本、可关闭。

### 2.2 明确非目标

在 v0.7 之前不做：

- 多用户、团队租户、云端账号体系；
- Kubernetes、微服务、独立消息队列；
- Agent 子任务并行执行；
- macOS/Linux 正式支持；
- 用 Qdrant 替换 MemPalace；
- 自动删除历史 `build-*`、`dist-*`、`release/*`；
- 对 mobile 加密协议做未经专项评审的大改；
- 用 LLM 替换所有规则；
- 为追求“智能”而让每条闲聊多调用三次模型。

### 2.3 非功能目标

| 类别 | 目标 |
|---|---|
| 安全 | 未标注工具 fail-closed；高危操作无批准不执行 |
| 本机边界 | 默认只授权 `resolved_agent_workspace` |
| 数据可靠性 | JSONL/session 写入仍是权威记录；外部记忆失败不丢主记录 |
| 恢复 | 节点边界 RPO≈0；正在运行的外部副作用必须靠幂等键防重复 |
| 降级 | 无网络、无 Key、结构化输出失败、MemPalace/MCP 不可用时仍能本地回复 |
| 性能 | 简单对话不引入 Router+Planner+Verifier 三次额外在线调用 |
| 流式 | 最终回复首 token 目标接近最终回复模型 TTFT；内部工具轮不直接展示 |
| 可观测性 | 每次 run 可追踪 route、plan、attempt、tool、verification、final response |
| 可维护性 | `web/app.py` 最终小于 150 行；核心模块有明确生命周期 |
| 兼容性 | Python 3.11 语法下可编译；Windows 是唯一必须通过的平台 |
| 成本 | 每类模型调用写入 usage kind；可按 run 汇总决策开销 |

---

## 3. 目标架构与事实源

### 3.1 目标执行链

```mermaid
flowchart LR
    UI["Web / Desktop / CLI"] --> API["Web API + Auth"]
    API --> Runtime["RuntimeContainer"]
    Runtime --> Graph["LangGraph Runtime"]
    Graph --> Route["Rule Router / LLM Shadow"]
    Route --> Plan["Rule Plan / LLM Plan"]
    Plan --> Execute["Specialist Execution"]
    Execute --> Verify["Rule Invariants + Optional LLM Judge"]
    Verify -->|retry| Execute
    Verify -->|accepted| Respond["Final Response Node"]
    Respond --> UI

    Graph --> Checkpoint["Run-scoped Async SQLite Checkpoint"]
    Graph --> Session["SessionStore"]
    Graph --> Memory["MemoryManager"]
    Memory --> MemPalace["MemPalace conversation memory"]
    Memory --> Knowledge["Curated KnowledgeIndex"]
    Execute --> Approval["Approval Gate"]
    Execute --> Tools["Built-in Tools / MCP Tools"]
```

### 3.2 数据事实源矩阵

| 数据 | 唯一事实源 | 缓存/派生数据 | 禁止事项 |
|---|---|---|---|
| 用户与助手消息 | `SessionStore` | Context recent messages | 不从 checkpoint 反向覆盖 session |
| 一次 run 的中间状态 | LangGraph checkpointer | Web run registry | 不把它当跨轮对话记忆 |
| 审计对话记录 | Bigbox JSONL | MemPalace mined memory | MemPalace 失败不能阻止 JSONL |
| 长期会话语义记忆 | MemPalace | L0/L1 wake-up cache | 不用 Qdrant 替换 |
| curated Markdown 知识 | `memory/knowledge/*.md` | 词法索引、可选 Qdrant 索引 | 向量库不是原文事实源 |
| 工具原始输出 | ToolOutputStore | ToolMessage 摘要 | 摘要不能覆盖原文 |
| 权限配置 | capabilities JSON | Runtime tool snapshot | MCP server 自报风险不能自动提升权限 |
| 使用量 | `logs/usage.jsonl` | Web 聚合 | 失败调用也要记录 |

### 3.3 生命周期原则

所有新增长生命周期资源统一暴露异步生命周期：

```python
class AsyncRuntimeResource(Protocol):
    async def start(self) -> None: ...
    async def shutdown(self, timeout: float = 5.0) -> bool: ...
```

现有 MemPalace 的同步 `start/shutdown` 保持不动，由 RuntimeContainer 的适配层调用；
不得为了接口形式重写已经验证的侧车生命周期。

`RuntimeContainer` 的关闭顺序固定为：

1. 标记 closing，拒绝新 run；
2. 取消仍在运行的 graph task；
3. 等待/终止 MCP 调用；
4. flush/关闭 checkpoint；
5. 等待 session summarizer；
6. 等待 MemPalace worker；
7. 清空 runtime 引用。

reset 必须调用完整 shutdown 后再构造新 runtime，禁止热重建泄漏线程、SQLite 连接或 MCP
子进程。

---

## 4. 版本依赖与总顺序

```text
v0.2.1 工程基线
    ├── initial commit / tag
    ├── CI 最小闭环
    └── 真实请求评测框架
          ↓
v0.3 安全与信任边界
    ├── 风险模型
    ├── 进程内审批
    ├── 权限收缩
    └── 本机 Web token
          ↓
v0.4 Async、事件与持久化基座
    ├── async parity
    ├── 事件单一事实源
    ├── run-scoped AsyncSqliteSaver
    └── web 拆包
          ↓
v0.5 可评测智能核心
    ├── LLM shadow router
    ├── 按收益启用 planner/verifier
    └── 顺序 orchestrator
          ↓
v0.6 最终回复流式与上下文治理
    ├── final response node
    ├── 真流式
    ├── token budget
    ├── 工具原文外置
    └── session summary
          ↓
v0.7 Curated Knowledge、MCP 与发布
    ├── KnowledgeIndex/Qdrant 实验
    ├── MCP 主版本锁定与接入
    ├── 发布脚本
    └── 旧原型退役
```

不可跳跃规则：

- v0.3 不依赖 checkpoint，审批门明确为进程内能力。
- v0.4 一次完成 async 与 AsyncSqliteSaver，禁止先引入同步 SqliteSaver 再迁移。
- v0.5 的 LLM 决策必须建立在 v0.2.1 评测框架上。
- v0.6 真流式必须建立在“最终回复节点”上，禁止直接流 specialist 草稿。
- v0.7 Qdrant 必须实现独立 `KnowledgeIndex`，不能冒充现有 `VectorMemory`。

---

## 5. 全局工程约定

### 5.1 Python 与代码风格

- 最低 Python 3.11，禁止使用 `def func[T](...)` 等 Python 3.12 专属语法。
- 泛型使用 `TypeVar`。
- 保持 `from __future__ import annotations`。
- 类型使用 `X | None`、`dict[str, Any]`、`Protocol`、`TypedDict`、slots dataclass。
- 公开函数/方法保留简短英文 docstring。
- 行宽 100。
- 边界异常允许捕获 `Exception`，必须写清楚边界原因。

### 5.2 配置

新增配置必须同时更新：

1. `config/settings.py`
2. `.env.example`
3. `README.md` 环境变量表
4. 相应设置/API 序列化
5. 至少一个默认值测试

安全配置迁移原则：

- 更安全的默认值可以改变；
- 老用户显式保存过的权限不能静默删除；
- UI 必须显示“默认值”还是“用户配置值”；
- 任何自动迁移都要先备份原配置。

### 5.3 测试隔离

每个测试涉及持久化时必须显式传入 `tmp_path`：

- SessionStore root；
- checkpoint DB；
- ToolOutputStore；
- Qdrant local path；
- capabilities JSON；
- attachments；
- fake MemPalace root。

禁止测试：

- 写入 `%APPDATA%` 真实配置；
- 连接 `C:\Users\Administrator\.mempalace`；
- 调用真实 Qwen/OpenAI；
- 启动用户已配置的 MCP server；
- 修改真实 `.env`。

### 5.4 每 Phase 验收命令

```powershell
python -m pytest -q <本 Phase 相关测试>
python -m pytest -q
python -m ruff check .
python -m compileall -q core agents config memory tools context capabilities web usage evals
```

涉及 CLI/runtime 的 Phase 追加：

```powershell
python main.py --once "总结一下你自己"
```

涉及桌面/Web/MCP/真实模型的人工验收，不得替代自动测试。

---

# 6. v0.2.1 —— 建立可回滚工程基线

## 6.0 目标

在任何功能改动前，得到：

- 可审计的初始 commit；
- 可复现的测试与环境快照；
- Windows CI；
- 真实请求评测格式；
- 后续每个 Phase 可单独 review/revert 的基础。

## Phase 0：敏感信息与运行数据预检

### 变更范围

只允许修改：

- `.gitignore`
- 必要时 `.env.example`
- `docs/BASELINE.md`

不得修改业务代码。

### 操作

1. 检查以下模式是否会进入 Git：

```powershell
git status --short --untracked-files=all
rg -n --hidden -g '!release/**' -g '!build-*/**' -g '!dist-*/**' `
  "(sk-[A-Za-z0-9_-]+|Bearer +[A-Za-z0-9._-]+|API_KEY=.+|TOKEN=.+)" .
```

2. `.gitignore` 至少覆盖：

```text
.env
.mempalace-venv/
__pycache__/
.pytest_cache/
.ruff_cache/
*.egg-info/
logs/*.jsonl
memory/data/sessions/
memory/mempalace_inbox/
memory/mempalace_outbox/
memory/data/checkpoints.sqlite*
memory/data/tool_outputs/
memory/data/qdrant/
attachments/data/
build-*/
dist-*/
release/*/build/
release/*/dist/
```

3. 不得因为方便而忽略整个 `memory/`；代码、README、`.gitkeep` 和 curated knowledge
   仍需可纳入版本管理。
4. 将检查结论写入 `docs/BASELINE.md`，不要把真实密钥值写进去。

### 测试

- `git status --ignored --short` 人工确认运行数据确实 ignored。
- `python -m pytest -q` 仍为 181 passed。

### 提交规则

本 Phase 不单独提交。因为仓库尚无父 commit，本 Phase 的安全修正随 Phase 1 一起进入唯一的
初始 baseline commit。

> 如果预检发现真实密钥已进入待提交文件，停止初始 commit，先轮换密钥。

## Phase 1：初始 commit 与 tag

### 操作

1. 记录：

```powershell
python --version
python -m pip freeze
python -m pytest -q
python -m ruff check .
```

2. `docs/BASELINE.md` 记录：

- 日期；
- Python 版本；
- 测试数；
- 两个 websockets/uvicorn 弃用警告；
- `web/app.py` 1047 行；
- 当前入口和版本号；
- 当前仅正式支持 Windows。

3. 创建初始 commit：

```text
chore: import Bigbox v0.2 working baseline
```

4. 创建 annotated tag：

```text
v0.2-baseline
```

### 验收

```powershell
git status --short
git log -1 --oneline
git tag --list "v0.2-baseline"
```

要求工作树干净。

## Phase 2：最小 CI 前移

### 文件

- 新建 `.github/workflows/ci.yml`
- 修改 `pyproject.toml`
- 必要时最小修复测试隔离

### CI 第一阶段矩阵

先只承诺正式支持的平台：

```yaml
os: windows-latest
python: ["3.11", "3.13"]
```

步骤固定为：

1. checkout；
2. setup-python，启用 pip cache；
3. `pip install -e ".[dev]"`；
4. `python -m ruff check .`；
5. `python -m compileall -q core agents config memory tools context capabilities web usage evals`；
6. `python -m pytest -q`。

Linux 兼容检查放为独立、允许失败的观察 job；在 v0.7 前不把 Linux 宣称为支持平台。

### 不在本 Phase 做

- 不一次启用全部 Ruff 规则；
- 不要求 60% coverage；
- 不引入 mypy 全库清零；
- 不顺手重构 Windows 路径。

### 测试

新增 `tests/test_project_metadata.py`：

- `requires-python` 覆盖 3.11；
- README 存在；
- CI 文件包含 Windows 3.11/3.13；
- CI 命令与本地基线命令一致。

### Commit

```text
ci: add Windows baseline verification
```

## Phase 3：真实请求评测框架

### 新增文件

```text
evals/
  README.md
  cases.jsonl
  schema.py
  runner.py
  reports/.gitkeep
tests/
  test_eval_schema.py
```

### `cases.jsonl` 格式

每行：

```json
{
  "id": "route-coding-001",
  "category": "routing",
  "request": "检查这个项目的测试失败并修好",
  "recent_context": [],
  "expected": {
    "task_type": ["coding"],
    "agent": ["work_agent"],
    "requires_tools": true,
    "must_not_call": ["delete_workspace_path"]
  },
  "tags": ["coding", "single-goal", "offline-safe"]
}
```

### 首批最低样本

至少 30 条：

- 6 条 conversation；
- 5 条 research；
- 6 条 coding；
- 4 条 writing；
- 4 条 analysis；
- 5 条 automation；
- 其中至少 8 条跟进语境；
- 至少 6 条复合表达；
- 至少 5 条危险操作边界；
- 至少 5 条 local/offline 降级。

### Runner 模式

```powershell
python -m evals.runner --mode rule
python -m evals.runner --mode shadow --output evals/reports/shadow.json
```

首版只执行 Router 和规则 Plan，不调用真实工具。

### 指标

- route exact match；
- acceptable-agent match；
- false destructive intent rate；
- mean decision latency；
- online 模式 token/cost；
- fallback rate。

### 门槛

v0.5 LLM Router 不得切主路径，直到：

- 真实样本不少于 30；
- acceptable-agent match 不低于规则基线；
- 危险意图误判率不高于规则基线；
- p95 决策耗时和平均 token 成本已记录。

### Commit

```text
test: add decision evaluation baseline
```

## v0.2.1 完成标准

- 工作树可回滚到 `v0.2-baseline`。
- Windows 3.11/3.13 CI 全绿。
- 本地仍为 181+ tests passed。
- 评测集不少于 30 条。
- README 明确“Windows 正式支持；其他平台尚未承诺”。

---

# 7. v0.3 —— 安全与信任边界

## 7.0 架构边界

本版本提供“当前进程存活期间的审批门”。它不承诺应用崩溃后恢复 pending approval。
持久审批要等工具执行拆成独立节点后再评估。

## Phase 1：风险模型与默认拒绝

### 新建 `tools/risk.py`

```python
RiskLevel = Literal["read", "write", "execute", "destructive"]
ApprovalPolicy = Literal["never", "conditional", "always"]

@dataclass(frozen=True, slots=True)
class ToolRisk:
    level: RiskLevel
    summary: str
    approval: ApprovalPolicy
    external_side_effect: bool = False

ToolRiskResolver = Callable[[dict[str, Any]], ToolRisk]
```

提供：

```python
def set_tool_risk(tool: BaseTool, risk: ToolRisk | ToolRiskResolver) -> None: ...
def resolve_tool_risk(tool: BaseTool, arguments: dict[str, Any]) -> ToolRisk: ...
```

未知工具的默认值必须是：

```python
ToolRisk(
    level="execute",
    summary="未标注风险的工具",
    approval="always",
    external_side_effect=True,
)
```

禁止 fail-open。

### 修改 `tools/registry.py`

`register_function` 增加：

```python
risk: ToolRisk | ToolRiskResolver | None = None
```

如果调用方未传 risk，不在 registry 中偷偷标为安全，由 `resolve_tool_risk` 的未知工具
默认值接管。

### 内置工具标注

| 工具 | level | approval | external |
|---|---|---|---|
| `read_web_page` | read | never | false |
| `list_workspace_files` | read | never | false |
| `read_workspace_file` | read | never | false |
| `get_cursor_cloud_usage` | read | never | true |
| `write_workspace_file` | write | conditional | false |
| `delete_workspace_path` | destructive | always | false |
| `run_project_command` controlled | execute | conditional | false |
| `run_project_command` full | destructive | always | false |
| `call_n8n_webhook` | execute | always | true |
| `delegate_to_codex` | execute | conditional | false |
| `delegate_to_factory_droid` | execute | conditional | false |
| `delegate_to_kimi_code allow_edits=false` | execute | conditional | false |
| `delegate_to_kimi_code allow_edits=true` | destructive | always | false |
| `delegate_to_cursor_cloud` | destructive | always | true |

`conditional` 规则：

- 当前用户请求明确包含对应动作，且作用域在授权 root 内，可自动执行；
- 无法证明用户授权时转为审批；
- 模型自己扩展出的写入、执行、外部副作用必须审批。

首版可以保守实现为 `conditional == always`，以后再细化；不得先实现为自动放行。

### 测试

新建 `tests/test_tool_risk.py`：

- 未标注工具默认 always；
- read 工具 never；
- Kimi `allow_edits` 参数改变风险；
- command_mode full 改为 destructive；
- metadata 序列化不包含 callable；
- resolver 异常时回退 unknown/always。

### Commit

```text
v0.3 phase 1: add fail-closed tool risk model
```

## Phase 2：进程内 ApprovalBroker

### 新建 `core/approval.py`

```python
ApprovalDecision = Literal["approved", "denied", "timeout", "cancelled"]

@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    approval_id: str
    run_id: str
    tool_call_id: str
    tool_name: str
    risk_level: str
    summary: str
    arguments_preview: dict[str, str]
    created_at: float
    expires_at: float

class ApprovalBroker:
    def request(...) -> ApprovalDecision: ...
    def resolve(...) -> bool: ...
    def cancel_run(run_id: str) -> int: ...
    def pending(run_id: str | None = None) -> list[ApprovalRequest]: ...
    def prune(self, older_than_seconds: float = 300.0) -> int: ...
```

内部状态至少包含：

```python
@dataclass(slots=True)
class _PendingApproval:
    request: ApprovalRequest
    event: threading.Event
    decision: ApprovalDecision | None
    resolved_at: float | None
```

### 必须处理的边界

- `resolve` 未知 id 返回 False；
- 重复 resolve 返回 True，但不得修改第一次结果；
- timeout 后从 pending 移除，短期保留 resolved 记录供重复请求幂等；
- run cancel 时唤醒所有等待项并返回 `cancelled`；
- notify 抛异常不能阻断；
- argument preview 每值最多 200 字符；
- 密钥名和值必须经过现有 secret redaction；
- 不保存完整参数；
- broker shutdown 唤醒全部等待线程。

### 配置

```python
approval_timeout_seconds: float = Field(default=120.0, ge=5.0, le=3600.0)
approval_mode: Literal["gate", "auto_deny"] = "gate"
```

生产配置不提供 `auto_approve`。测试需要自动批准时使用 fake broker，不通过环境变量打开。

### 接入 `BaseAgent.run`

新增末尾 keyword-only 参数：

```python
run_id: str
approval_broker: ApprovalBroker | None
```

执行顺序：

1. 找到 tool；
2. 解析参数级 risk；
3. 生成 stable `tool_call_id`；
4. 检查 approval；
5. 未批准：写 ToolMessage，记录 trace，不执行；
6. 已批准：发 `approval_resolved`，再执行；
7. trace 写入 `approval_id`、`approval`、`risk_level`。

同一 `tool_call_id` 在一次 run 内批准后重试时可复用批准结果；参数变化必须生成新 id。

### 测试

新建 `tests/test_approval_gate.py`：

- approve 后只执行一次；
- deny 不执行；
- timeout 不执行；
- cancellation 唤醒等待线程；
- 重复 resolve 幂等；
- notify 异常不阻断；
- 参数变化产生新审批；
- secret preview 脱敏；
- read 工具不进入 broker；
- unknown 工具进入 broker。

### Commit

```text
v0.3 phase 2: gate risky tool calls in process
```

## Phase 3：Graph/Web/CLI 审批链路

### 新建 `core/observability.py`

使用 contextvar 保存运行期、不可持久化对象：

```python
@dataclass(frozen=True, slots=True)
class RunContext:
    run_id: str
    progress_callback: Callable[[dict[str, Any]], None] | None
    approval_broker: ApprovalBroker | None
```

提供 bind/current/reset。`AgentState` 不再新增 broker 或 callback。

本 Phase 可以先让现有 `progress_callback` 继续留在 state 以保持兼容，但所有新审批逻辑
必须从 `RunContext` 取；v0.4 会彻底移除 state callback。

### Web API

新增：

```text
GET  /api/approvals?run_id=...
POST /api/runs/{run_id}/approvals/{approval_id}
body {"approved": true}
```

约束：

- approval 必须属于 URL 中的 run；
- 已结束或未知 approval 返回 404；
- 重复相同决定返回 200；
- 冲突的第二次决定返回 409；
- run stop 同时调用 `broker.cancel_run(run_id)`。

### AG-UI CustomEvent

```text
bigbox.approval_request
bigbox.approval_resolved
```

payload 必须包含 `run_id`、`approval_id`、`tool_call_id`。

### CLI

- 交互 CLI：终端同步显示 summary、risk、preview，默认 `[y/N]`。
- `--once`：默认 `auto_deny`，不阻塞等待输入。
- 输出明确说明“请在桌面端批准高危操作”，不得假装已执行。

### 前端

审批卡片状态机：

```text
pending -> approving/denying -> approved|denied|timeout|cancelled
```

- 请求期间禁用按钮；
- 失败后可重试查询状态；
- 刷新页面只恢复当前进程 pending 项；
- UI 明示“应用重启后待审批任务不会继续”。

### 测试

- Web 所有 ownership/status code；
- stop run 取消审批；
- frontend 字符串与事件处理断言；
- `--once` 不发生无限等待。

### Commit

```text
v0.3 phase 3: expose approval workflow to web and cli
```

## Phase 4：权限默认收缩与迁移

### 修改 `CapabilityManager`

`_default_roots()` 只返回：

```python
[str(self.runtime_workspace.resolve())]
```

`_permission_policy` 增加：

```python
"roots_source": "default" | "configured"
```

### 迁移规则

- `permissions` 键不存在：使用新默认 workspace-only；
- 用户已显式保存 permissions：保留原 roots，标记 configured；
- 不自动删除现有 Desktop/Documents；
- UI 对 configured 且包含大范围目录显示黄色警告；
- 用户点击“恢复安全默认值”时才移除额外 roots；
- 保存前继续验证路径存在并 resolve。

### FileTool 防护

除已有保护路径外，预留保护：

```text
checkpoints.sqlite
checkpoints.sqlite-shm
checkpoints.sqlite-wal
tool_outputs/
qdrant/
```

保护按 resolved path 判断，不靠字符串包含。

### 测试

- fresh state 只有 workspace；
- configured roots 被保留；
- roots_source 正确；
- symlink/junction 逃逸测试；
- 不能删除授权根；
- 不能通过大小写变化绕过 Windows 路径保护。

### Commit

```text
v0.3 phase 4: narrow default filesystem permissions
```

## Phase 5：本机 Web Token

### 新建 `web/auth.py`

生成每次进程启动有效的随机 token：

```python
def generate_session_token() -> str: ...
def make_auth_dependency(token: str) -> Callable[..., None]: ...
```

### 认证策略

- API 只接受 `Authorization: Bearer`；
- `?token=` 仅允许首次打开 `/` 时使用；
- `/` 读取 query token 后，由服务端设置：
  - `HttpOnly` 不适合 JS SSE header 场景，因此首版由前端转存 sessionStorage；
  - 立即 `history.replaceState` 擦除地址栏；
- 其他 API 不接受 query token；
- 禁止把 token 写日志；
- 比较使用 `secrets.compare_digest`。

### 保护范围

默认保护所有 `/api/*`，只显式豁免：

- `/api/health`
- 经现有加密信封验证后的 mobile endpoints

mobile 豁免必须逐条保留原有 envelope 校验测试，不能仅按路径前缀裸放行。

### 启动方式

- desktop：生成 token，传给 app，URL 首次携带；
- `main.py --web`：生成 token，在终端打印完整本机 URL；
- 默认 host 仍为 `127.0.0.1`；
- `web_auth_enabled=False` 仅作为显式逃生开关，启动时打印醒目警告。

### 测试

新建 `tests/test_web_auth.py`：

- 所有 API 默认 401；
- bearer 成功；
- 错误 token 401；
- query token 只对 `/` 生效；
- token 不出现在 access log；
- health 豁免；
- mobile 仍必须通过 envelope；
- auth disabled 兼容测试。

### Commit

```text
v0.3 phase 5: require local web session token
```

## Phase 6：提示词与文档一致化

修改：

- `core/graph.py` directive；
- `work_agent.md`；
- `tools/defaults.py` descriptions；
- README 安全小节。

统一措辞：

```text
直接推进低风险、已授权操作。删除、任意命令、外部写操作等高风险动作必须经过运行时审批；
审批被拒绝时换安全路径或说明阻塞，不得反复请求同一操作。
```

全库检查：

```powershell
rg -n "完全自主|可直接调用|跳过审批|无需确认" .
```

### v0.3 完成标准

- fresh install 默认只能访问 workspace；
- 未标注工具默认审批；
- 删除/full command/外部写操作未经批准不执行；
- Web API 无 token 返回 401；
- `--once` 遇高危工具不会卡住；
- 181+ 全量测试通过；
- README 明确进程内审批不支持崩溃恢复。

---

# 8. v0.4 —— Async、事件单一事实源与持久化

## Phase 1：BaseAgent async parity

### 修改 `core/agent.py`

先抽取不改变行为的共享函数：

```python
def _prepare_tool_call(...) -> PreparedToolCall: ...
def _execute_tool_call_sync(...) -> tuple[str, dict[str, Any]]: ...
async def _execute_tool_call_async(...) -> tuple[str, dict[str, Any]]: ...
```

新增：

```python
async def arun(...) -> AgentResult
```

规则：

- 模型非流式阶段先使用 `ainvoke`，不在本 Phase 开启 token streaming；
- 同步工具用 `asyncio.to_thread`；
- ApprovalBroker 的 blocking wait 用 `asyncio.to_thread`；
- `run` 保留，作为 `asyncio.run(arun(...))` 的 CLI 兼容包装；
- 已存在 event loop 时调用 `run` 必须抛清晰 RuntimeError；
- run/arun 共用风险、trace、usage 和工具轮限制逻辑。

### 测试

`tests/test_async_parity.py`：

- offline response parity；
- 单工具成功 parity；
- 工具异常 parity；
- approval denied parity；
- MAX_TOOL_ROUNDS parity；
- cancellation parity；
- usage kind/count parity。

### Commit

```text
v0.4 phase 1: add async agent parity
```

## Phase 2：Graph async 与运行期上下文

### 修改 `core/graph.py`

- 所有 node 改为 async；
- specialist 使用 `await agent.arun`；
- `AgentGraph.ainvoke` 成为主入口；
- `invoke` 仅为 CLI 包装；
- 从 `AgentState` 删除 `progress_callback`；
- run_id、callback、broker 放入 `core/observability.py` 的 contextvar；
- cancellation 继续使用现有 `core/cancellation.py` 的独立 contextvar；
- 每次 bind 都必须在 finally reset。

### Run 标识

区分：

```text
conversation_thread_id = 用户会话 ID
run_id                 = 单次请求 UUID
checkpoint_thread_id   = conversation_thread_id + ":" + run_id
```

禁止直接用 conversation thread_id 作为 checkpoint thread_id。

### 初始 state

每次 run 必须显式初始化：

```python
{
    "iteration": 0,
    "execution_trace": [],
    "verification": {},
    "final_result": {},
    "execution_plan": {},
}
```

防止未来 reducer/checkpointer 变化导致旧状态泄漏。

### 测试

- contextvar 并发 run 隔离；
- callback 不进入 state；
- run A 的 verification 不出现在 run B；
- cancellation 不串 run；
- thread_id 与 checkpoint_thread_id 区分。

### Commit

```text
v0.4 phase 2: make graph runtime async and run-scoped
```

## Phase 3：事件单一事实源

### Graph 统一发出的内部事件

```text
run_started
node_started
node_finished
route_decided
plan_ready
iteration_started
tool_started
tool_finished
approval_required
approval_resolved
verification_completed
run_summary
run_failed
```

每个事件公共字段：

```json
{
  "schema_version": 1,
  "run_id": "...",
  "sequence": 12,
  "timestamp": "...",
  "type": "tool_started"
}
```

sequence 在单 run 内严格递增，由 `RunEventEmitter` 分配。

### Web 删除

从 `web/` 删除对以下内容的预计算：

- `AgentRouter`
- `build_execution_plan`
- route/plan 复制逻辑

Web 只能转换 Graph 事件为 AG-UI 事件，不能重新决定业务状态。

### 测试

- sequence 严格递增；
- SSE route payload 等于 final state；
- plan payload 等于 state execution_plan；
- observer 异常不影响 graph；
- 两个并发 run 的 sequence 独立。

### Commit

```text
v0.4 phase 3: make graph events the single workflow source
```

## Phase 4：AsyncSqliteSaver 与 run recovery

### 依赖

```toml
langgraph-checkpoint-sqlite>=2,<4
aiosqlite>=0.20,<1
```

实施前必须按当前已安装 LangGraph 版本核对兼容区间，不机械复制版本号。

### 新建 `core/checkpoints.py`

```python
class CheckpointRuntime:
    async def start(self) -> AsyncSqliteSaver: ...
    async def get_status(self, checkpoint_thread_id: str) -> dict[str, Any]: ...
    async def prune(self, keep_days: int, keep_per_conversation: int) -> int: ...
    async def shutdown(self) -> None: ...
```

DB：

```text
settings.bigbox_memory_dir / "checkpoints.sqlite"
```

### 恢复语义

只承诺：

- 已完成 node 不重复执行；
- 在 node 边界失败可从最后 checkpoint 恢复；
- 工具 node 若未来重放，依靠 `tool_call_id` 幂等记录防止重复副作用。

不承诺：

- 正在进行的 HTTP/LLM 请求续传；
- 已启动但未返回的外部子进程状态恢复；
- v0.3 pending approval 恢复。

### Checkpoint state 白名单

持久化前必须确认 state 只含 JSON/msgpack 可序列化数据。禁止：

- callback；
- Event；
- Lock；
- broker；
- model/tool 实例；
- Path 对象（转 str）；
- Exception 对象（转结构化错误）。

### 保留策略

配置：

```python
checkpoint_enabled: bool = True
checkpoint_retention_days: int = Field(default=14, ge=1, le=365)
checkpoint_keep_runs_per_thread: int = Field(default=20, ge=1, le=500)
```

启动时后台 prune，失败只记日志。

### API

`GET /api/runs/{run_id}` 返回：

```json
{
  "run_id": "...",
  "status": "running|waiting|failed|complete|recoverable",
  "checkpoint_thread_id": "...",
  "last_node": "...",
  "updated_at": "..."
}
```

### 测试

`tests/test_checkpoints.py`：

- SQLite 文件生成；
- async put/get；
- callback 不可见；
- node 边界失败后恢复；
- 新 run 不继承旧 verification；
- retention；
- shutdown 关闭连接；
- RuntimeContainer reset 不锁住 DB；
- disabled 模式不创建文件。

### Commit

```text
v0.4 phase 4: persist run-scoped async checkpoints
```

## Phase 5：Web 纯拆包

### 目标结构

```text
web/
  app.py
  auth.py
  runtime.py
  schemas.py
  sse.py
  dependencies.py
  routes/
    __init__.py
    chat.py
    config.py
    assets.py
    mobile.py
```

文件责任：

- `app.py`：lifespan、include_router、static mount，<150 行；
- `runtime.py`：RuntimeContainer、run registry、资源关闭；
- `sse.py`：内部事件到 AG-UI 的纯转换；
- `schemas.py`：Pydantic request/response；
- routes：只做输入校验和调用 application service。

### 拆包纪律

1. 只搬文件，路由 URL、request/response schema、status code 不变；
2. 本 Phase 不改变 SSE 执行方式；
3. 不允许在搬路由时顺手改 response schema；
4. 原 `tests/test_web.py` 断言除 import 路径外保持不变。

### 测试

- 原 `tests/test_web.py` 断言保持；
- reset 生命周期；
- run stop；
- `web/` 不再 import router/autonomy。

### Commit

```text
v0.4 phase 5: split web application by responsibility
```

## Phase 6：Web runtime 与 SSE async 化

### SSE

- 使用 async generator；
- graph 用 `asyncio.create_task`；
- 事件进入 `asyncio.Queue`；
- producer finally 放 sentinel；
- client disconnect 时取消 graph task；
- cancellation 最多等待配置时间；
- queue 设置上限，普通高频进度可合并，审批/错误/结束事件不得丢；
- 本版本尚未开启 token delta，不能用 `_text_chunks` 继续伪装真流式；
- 在 v0.6 前，最终文本允许作为单个 `TEXT_MESSAGE_CONTENT` 发出。

### 测试

- client disconnect；
- queue backpressure；
- run stop；
- SSE 事件顺序；
- graph task 异常时 producer 一定放 sentinel；
- 应用 shutdown 后没有遗留 run task。

### Commit

```text
v0.4 phase 6: run graph through async sse runtime
```

### v0.4 完成标准

- `ainvoke` 是 Web 主路径；
- callback/broker/Event 不在 checkpoint state；
- checkpoint 使用 run-scoped id；
- async SQLite 能关闭、reset、prune；
- Web 业务事件只来自 Graph；
- `web/app.py < 150` 行；
- CLI、Web、Desktop 三入口通过。

---

# 9. v0.5 —— 可评测的智能核心

## 9.0 总原则

规则不是“落后实现”，而是稳定 fallback 和硬性安全护栏。LLM 只在有实测收益的决策点启用。

## Phase 1：Python 3.11 结构化输出层

### 新建 `core/structured.py`

```python
T = TypeVar("T", bound=BaseModel)

async def ainvoke_structured(
    model: BaseChatModel,
    schema: type[T],
    *,
    system: str,
    user: str,
    usage: UsageManager | None,
    usage_provider: str,
    usage_kind: str,
) -> T | None:
    ...
```

### 要求

- 兼容 Python 3.11；
- 结构化调用单独 decision model；
- 成功、解析失败、超时均记录 usage；
- 错误返回 None；
- 日志不得包含 API key 或完整私人上下文；
- 统一超时；
- Qwen thinking/function calling 冲突时使用不带 thinking 的 decision model；
- 不在 helper 内自动重试多次，防止隐藏成本。

### 测试

- success；
- validation failure；
- provider exception；
- timeout；
- usage success/failure；
- Python 3.11 compile smoke test。

## Phase 2：LLM Router shadow mode

### 配置

```python
router_mode: Literal["rule", "shadow", "llm"] = "shadow"
router_confidence_floor: float = Field(default=0.60, ge=0.0, le=1.0)
decision_timeout_seconds: float = Field(default=15.0, ge=1.0, le=60.0)
```

### Shadow 行为

- Graph 实际采用规则 Router；
- 后台/同节点调用 LLM Router；
- 记录两者决定、耗时、置信度和是否一致；
- 不影响本次 selected_agent；
- shadow 失败不影响回复。

### 切换门槛

只有 eval 报告满足：

- acceptable-agent match 优于或等于 rule；
- 危险操作类别无新增误判；
- fallback < 10%；
- 平均额外成本已接受；
- p95 决策耗时已接受；

才允许把默认改为 `llm`。

### 跟进语境

recent context 最多 6 条，每条最多 200 字符；必须脱敏；prompt 中明确最终交付物优先。

### 测试

- shadow 不改变实际 route；
- llm high confidence 生效；
- low confidence fallback；
- local 强制 rule；
- follow-up context；
- usage；
- eval runner 同时输出 rule/llm。

## Phase 3：Planner 按复杂度启用

### 配置

```python
planner_mode: Literal["rule", "auto", "llm"] = "auto"
```

`auto` 仅在满足任一条件时调用 LLM：

- 两个以上独立交付物；
- 需要研究后修改代码；
- 预计需要两个以上不同工具；
- 用户明确要求方案/步骤；
- Router 标注 complex。

简单聊天、单一读取、明确单文件修改继续规则 plan。

### Plan schema

```python
class PlanStep(BaseModel):
    id: str
    description: str = Field(max_length=120)
    needs_tool: bool
    expected_evidence: list[str] = Field(default_factory=list, max_length=4)

class LLMExecutionPlan(BaseModel):
    steps: list[PlanStep] = Field(min_length=1, max_length=6)
    risk_note: str = Field(default="", max_length=200)
```

硬校验：

- 工具名必须来自当前 agent capabilities；
- step id 唯一；
- 超过 6 步拒绝；
- LLM 不能修改 max retry；
- 发现 destructive 意图不等于获得批准。

## Phase 4：Verifier 采用“规则硬约束 + 可选 LLM”

验证顺序：

1. 代码硬护栏：
   - 达到 max iterations 不再 retry；
   - 要求工具证据但无成功 trace，不得 complete；
   - tool 被拒绝不得谎报成功；
   - 交付文件不存在不得 complete。
2. 规则 verifier。
3. 仅对规则无法判断的复杂结果调用 LLM judge。

配置：

```python
verifier_mode: Literal["rule", "auto", "llm"] = "auto"
```

LLM 输入只给：

- goal/steps；
- 截断后的结果；
- 结构化 tool evidence；
- iteration/max；
- 不提供密钥和完整工具原文。

测试必须覆盖：

- LLM 说 complete 但无证据，被硬护栏拒绝；
- LLM 说 retry 但已达上限，强制 incomplete；
- rule/LLM 冲突写 observability；
- local 使用 rule；
- tool denied 不可 complete。

## Phase 5：顺序 Orchestrator

仅分解“两个以上相互独立交付物”。不做并行。

### State

```python
class SubtaskState(TypedDict):
    id: str
    request: str
    task_type: str
    agent: str
    status: str
    result: dict[str, Any]
    verification: dict[str, Any]
```

Graph 使用 subgraph 或明确节点：

```text
decompose
  -> subtask_prepare
  -> specialist
  -> verifier
  -> subtask_advance
  -> synthesize_evidence
  -> final_response (v0.6)
```

要求：

- 每个 subtask iteration 独立；
- 每个 subtask 有稳定 id；
- checkpoint 可看到当前 subtask index；
- 单任务路径不改变；
- synthesize 阶段默认不给工具；
- 子任务结果进入专用 artifact/evidence 字段，不拼成无限长 prompt；
- 某子任务 incomplete 时最终结果必须披露，不能静默忽略。

### v0.5 完成标准

- LLM Router 默认至少经历一轮 shadow 报告；
- 简单请求额外 decision 调用不超过 1 次；
- local 行为保持规则链；
- LLM 不能越过审批或验证硬护栏；
- 顺序子任务可 checkpoint；
- usage 能按 router/planner/verifier/synthesizer 汇总。

---

# 10. v0.6 —— 最终回复真流式与上下文治理

## Phase 1：执行结果与最终回复分离

当前 specialist 的自然语言结果既是执行草稿又是最终答案，无法安全流式。新增两个概念：

```python
class ExecutionOutcome(TypedDict):
    status: str
    evidence: list[dict[str, Any]]
    draft: str
    tool_trace: list[dict[str, Any]]

class FinalResponseState(TypedDict):
    message_id: str
    content: str
```

Graph 改为：

```text
specialist -> verifier -> (retry specialist | final_response) -> finalize
```

只有 `final_response` 节点向用户发送 `assistant_delta`。

好处：

- verifier 丢弃的草稿不会显示；
- 工具调用中间轮不泄漏；
- final response 只生成一次；
- AG-UI 不需要实现 speculative rollback。

代价：

- 复杂任务增加一次最终回复模型调用；
- conversation 路径可直接进入 final_response，避免重复调用。

## Phase 2：真流式

`final_response` 使用 `model.astream`：

- 每个 chunk 产生 `assistant_delta`；
- 聚合完整 AIMessage；
- 记录 usage metadata；
- provider 不支持 streaming 时降级 `ainvoke`，只发一个 delta；
- client disconnect 时取消；
- 已发 delta 后模型异常：
  - 发 `RUN_ERROR`；
  - session 不写入不完整 assistant message；
  - UI 标记“回复中断，可重试”。

事件顺序：

```text
RUN_STARTED
bigbox.workflow
STEP / route / plan / tool / verification events
TEXT_MESSAGE_START
TEXT_MESSAGE_CONTENT × N
TEXT_MESSAGE_END
STATE_SNAPSHOT
RUN_FINISHED
```

前端用 `requestAnimationFrame` 批量渲染，避免逐 token DOM 更新。

## Phase 3：Token 预算

### 新建 `context/tokens.py`

提供可替换 estimator：

```python
class TokenCounter(Protocol):
    def count(self, text: str) -> int: ...
    def truncate(self, text: str, budget: int) -> str: ...
```

首版 `cl100k_base` 只是估算器，stats 必须标注：

```json
{"token_estimator": "cl100k_base"}
```

配置：

```python
context_max_tokens: int = Field(default=8000, ge=500, le=120000)
context_recent_item_tokens: int = 400
context_memory_item_tokens: int = 300
context_knowledge_item_tokens: int = 600
context_tool_item_tokens: int = 800
```

层优先级明确：

1. identity/soul；
2. current request/project/task state；
3. safety directive；
4. recent messages；
5. session summary；
6. long-term memory；
7. curated knowledge；
8. tool history。

预算不足时从低优先级层开始丢，不得简单固定顺序截尾。

## Phase 4：ToolOutputStore

### 新建 `core/tool_output_store.py`

引用格式不直接接受路径：

```text
toolout_<uuid>
```

内部 index 映射到：

```text
root / run_id / "NNN-tool-name.txt"
```

避免把用户可控 reference 当路径。

API：

```python
save(run_id, tool_name, content) -> ToolOutputRef
read(reference_id, offset_tokens, limit_tokens) -> str
prune(keep_days) -> int
```

安全要求：

- resolved path 必须在 root；
- reference 只允许固定正则；
- 单文件和总目录大小上限；
- 原子写；
- 工具名 slug；
- 写盘前调用现有 secret redaction；ToolOutputStore 不保存未脱敏密钥原文；
- 默认保留 7 天。

超 2000 token：

- 保存原文；
- 在线 compressor 压到 500 token；
- local 使用 head 1200 + tail 400；
- ToolMessage 带 reference id；
- `read_tool_output` 为 read risk；
- 分页回查写 trace。

## Phase 5：滚动摘要并发安全

Session JSON 增加：

```json
{
  "summary": {
    "text": "...",
    "covers_message_ids": ["..."],
    "updated_at": "...",
    "revision": 3
  }
}
```

要求：

- 每 thread 一个 `asyncio.Lock`；
- 读取 revision，写入时做 compare-and-swap；
- 同一 thread 不允许两个 summarizer 覆盖；
- 后台任务由 RuntimeContainer 统一跟踪；
- shutdown 最多等待 5 秒；
- 失败不影响主回复；
- local 模式不调用模型；
- summary 不写入 MemPalace；
- 用户删除 session 时同时删除 summary。

### v0.6 完成标准

- verifier retry 不会产生两份用户可见答案；
- 最终回复是真 token delta；
- 30+ 轮上下文不超 token budget；
- 长工具结果可按 reference 回查；
- summarizer 无并发覆盖；
- offline 全部优雅降级。

---

# 11. v0.7 —— Curated Knowledge、MCP 与发布

## Phase 1：独立 KnowledgeIndex 契约

禁止让 Qdrant 实现现有 `VectorMemory`。新增：

```python
class KnowledgeIndex(Protocol):
    def index_document(
        self,
        doc_id: str,
        title: str,
        content: str,
    ) -> bool: ...

    def delete_document(self, doc_id: str) -> bool: ...
    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]: ...
    def diagnostics(self) -> dict[str, Any]: ...
    def close(self) -> None: ...
```

职责：

- `VectorMemory`：MemPalace conversation memory；
- `KnowledgeIndex`：curated Markdown 的派生索引；
- Markdown 文件永远是 knowledge 事实源。

配置默认：

```python
knowledge_vector_enabled: bool = False
```

先实验，不默认开启。

## Phase 2：Qdrant 实验与准入

### 数据

- collection：`bigbox_curated_knowledge_v1`；
- doc id：相对路径稳定 hash；
- chunk id：doc id + content hash + order；
- payload：path、title、chunk、order、content_hash；
- 文件更新先 upsert 新 chunks，再删除旧 content_hash。

### 检索

- lexical 与 semantic 各自返回排名；
- RRF `1/(60+rank)`；
- 按文档去重，但保留最高相关 chunk；
- response 标明 `match=lexical|semantic|hybrid`。

### 准入评测

新增至少 20 条 curated knowledge 查询：

- 10 条字面命中；
- 10 条同义改写；
- 记录 lexical/hybrid recall@5；
- hybrid 必须提高同义查询，且字面查询不得显著下降；
- 无 embedding 时退回 lexical。

未达门槛则保持 feature flag off。

### 打包风险

在移入主 dependencies 前测量：

- wheel/最终安装体积；
- PyInstaller 产物增量；
- Windows 首次启动耗时；
- local DB 锁行为。

若成本过高，保留 `[infrastructure]` extra。

## Phase 3：MCP 主版本决策门

实施当天先核对官方稳定版。

如果仍采用 v1 API：

```toml
mcp>=1.27,<2
```

如果 v2 已稳定并完成 API spike：

```toml
mcp>=2,<3
```

禁止：

```toml
mcp>=1.2
```

先建 1 个 spike commit 验证：

- stdio connect；
- initialize；
- list_tools；
- call_tool；
- shutdown；
- Windows 子进程回收。

版本未决定前不写正式 bridge。

## Phase 4：MCPBridge

### 安全边界

- server 配置是用户授权的连接信息，不代表其工具自动可信；
- MCP tool annotation 只能作为提示，不能自动降低本地 risk；
- 默认所有 MCP 工具 `approval="always"`；
- 用户可逐 server/tool 配置只读白名单；
- stdio env 使用 allowlist 合并，禁止默认透传全部进程环境；
- error/log 脱敏；
- command 必须是明确 executable，不经 shell；
- HTTP 仅允许 `http/https`，本机以外连接 UI 显示外部数据警告。

### 生命周期

优先采用当前 SDK 推荐的统一 client；如果 SDK 仍要求 async context：

- MCPBridge 持有专用 async task group；
- 不为每个工具调用新建 event loop；
- server 连接失败隔离；
- reconnect 有指数退避和上限；
- reset/shutdown 关闭 session、transport、stdio process；
- shutdown 幂等。

### 工具命名

```text
mcp__<server_slug>__<tool_slug>
```

- 总长 64；
- 冲突添加稳定 hash 后缀，不用易漂移序号；
- schema 只支持已明确映射的 JSON Schema 子集；
- 未知 schema 用 `payload: dict[str, Any]`；
- `isError` 返回结构化失败，不伪装成功。

### 测试

用 SDK 对应主版本的官方 in-memory/stdio 测试方式：

- discover；
- call echo/add；
- schema 类型；
- 失败隔离；
- timeout；
- shutdown 幂等；
- 子进程回收；
- name collision；
- unknown schema；
- 默认审批；
- env 不泄漏；
- RuntimeContainer reset。

## Phase 5：发布与旧原型

### 版本单源

新增 `config/version.py`：

1. 优先 `importlib.metadata.version("bigbox-ai-agent")`；
2. 开发态回退读取 `pyproject.toml`；
3. 最终 fallback `"0+unknown"`。

### `scripts/build_release.py`

步骤：

1. 读版本；
2. 检查工作树干净；
3. 跑 pytest/ruff/compileall；
4. 调 PyInstaller；
5. 生成 MANIFEST：
   - relative path；
   - size；
   - sha256；
   - build timestamp；
   - git SHA；
   - Python version；
6. 打包 smoke test；
7. 只打印 tag/push 建议，不自动 push。

### 旧原型

先执行引用审计：

```powershell
rg -n "src\\.bigbox_agent|bigbox_agent" .
```

然后：

- `git mv src/bigbox_agent archive/bigbox_agent_v0`；
- 删除旧 CLI script entry；
- 确认 `main.py`/desktop 是唯一正式入口；
- archive 不进入 pytest testpaths；
- README 指向 archive。

### v0.7 完成标准

- conversation memory 与 knowledge index 接口完全分离；
- Qdrant feature 默认关闭，只有评测达标后才建议开启；
- MCP 主版本有上限且测试与该主版本一致；
- MCP 默认审批；
- reset 后无残留进程/连接；
- 发布产物可校验；
- 全库无正式路径引用旧 `src.bigbox_agent`。

---

# 12. 关键 ADR

## ADR-001：保持个人单机模块化单体

### 状态

Accepted

### 决策

继续使用一个 Python 应用进程、一个 Web runtime 和隔离 MemPalace/MCP 子进程，不拆微服务。

### 后果

- 正面：部署简单，符合个人 Windows 产品；无需引入消息队列和服务发现。
- 负面：进程崩溃会终止 pending approval 和正在执行的模型/工具调用。
- 缓解：节点 checkpoint、Outbox、明确幂等边界。

## ADR-002：Session、Checkpoint、MemPalace 分责

### 状态

Accepted

### 决策

- SessionStore 保存对话消息；
- run-scoped checkpoint 保存一次执行的中间状态；
- Bigbox JSONL 保存权威审计；
- MemPalace 保存派生的长期会话语义记忆。

### 拒绝方案

使用同一个 conversation thread_id 让 LangGraph checkpoint 同时承担对话历史和执行恢复。

### 原因

会产生双事实源、旧 verification 泄漏、checkpoint 无限增长和升级兼容问题。

## ADR-003：v0.3 审批采用进程内 Broker

### 状态

Accepted with limitation

### 决策

在当前同步工具循环中使用进程内阻塞审批，明确不支持崩溃恢复。

### 替代方案

LangGraph interrupt。

### 暂不采用原因

当前多轮 ReAct 和工具执行都在一个 specialist node 内，resume 会重放 node 开头，可能重复
模型计费和副作用。未来拆成单工具节点后重新评估。

## ADR-004：Async 与持久化一起落地

### 状态

Accepted

### 决策

先完成 `arun/ainvoke`，然后直接采用 AsyncSqliteSaver，不引入短命的同步 SqliteSaver 架构。

## ADR-005：LLM 决策先 shadow 后切流量

### 状态

Accepted

### 决策

规则始终保留为 fallback；LLM Router 必须先在真实评测集影子运行。

### 后果

- 正面：有证据地提升，不因“看起来更智能”增加成本和不稳定性。
- 负面：上线节奏更慢，需要维护评测集。

## ADR-006：只有最终回复节点向用户流式

### 状态

Accepted

### 决策

specialist 产生执行结果，verifier 接受后由 final response node 生成并流式输出。

### 拒绝方案

直接流 specialist 每次 attempt，再在 retry 时让前端撤回。

### 原因

AG-UI 标准事件不天然表达 speculative rollback，容易显示重复或已否决答案。

## ADR-007：Qdrant 只索引 curated knowledge

### 状态

Accepted

### 决策

Qdrant 实现独立 KnowledgeIndex；MemPalace 继续实现 conversation VectorMemory。

## ADR-008：MCP 主版本必须锁定

### 状态

Accepted

### 决策

正式 bridge 绑定一个明确主版本，并在依赖中设置上限。升级主版本必须独立 ADR 和迁移测试。

---

# 13. 失败模式与恢复矩阵

| 故障 | 用户表现 | 数据影响 | 自动恢复 | 必须测试 |
|---|---|---|---|---|
| Qwen 不可用 | 降级 local/rule | 无 | 是 | provider exception |
| structured output 失败 | 规则 fallback | usage 记失败 | 是 | invalid schema |
| MemPalace 不可用 | 无长期召回 | JSONL 仍写入 | Outbox 后续恢复 | sidecar failure |
| checkpoint DB 锁 | run 无持久恢复 | session 不受影响 | 禁用/重试一次 | locked DB |
| app 在 node 间崩溃 | run 标 recoverable | checkpoint 保留 | 手动/自动 resume | kill/restart |
| app 在工具执行中崩溃 | 工具状态不确定 | 可能外部已执行 | 靠 tool_call_id 查证 | duplicate guard |
| pending approval 时崩溃 | 卡片失效 | 工具未执行 | 否 | restart limitation |
| SSE 客户端断开 | UI 中断 | 不完整消息不入 session | 取消 graph | disconnect |
| summarizer 失败 | 无新摘要 | 原消息保留 | 下轮重试 | background failure |
| Qdrant 不可用 | 词法检索 | Markdown 保留 | 是 | lexical fallback |
| MCP server 挂起 | 单工具失败 | 主 runtime 正常 | timeout/reconnect | hung server |
| Runtime reset | 短暂停止接新 run | 已完成数据保留 | 重建 | resource leak |

---

# 14. 配置新增总表

| 版本 | 配置 | 默认值 | 说明 |
|---|---|---:|---|
| v0.3 | `approval_timeout_seconds` | 120 | 进程内等待 |
| v0.3 | `approval_mode` | gate | 生产无 auto approve |
| v0.3 | `web_auth_enabled` | true | 本机 token |
| v0.4 | `checkpoint_enabled` | true | run checkpoint |
| v0.4 | `checkpoint_retention_days` | 14 | 保留天数 |
| v0.4 | `checkpoint_keep_runs_per_thread` | 20 | 每会话保留 run |
| v0.5 | `router_mode` | shadow | 先影子 |
| v0.5 | `router_confidence_floor` | 0.60 | 低于则 fallback |
| v0.5 | `planner_mode` | auto | 复杂任务才 LLM |
| v0.5 | `verifier_mode` | auto | 硬护栏优先 |
| v0.5 | `decision_timeout_seconds` | 15 | 决策模型超时 |
| v0.6 | `context_max_tokens` | 8000 | 估算 token |
| v0.6 | `tool_output_retention_days` | 7 | 原文保留 |
| v0.7 | `knowledge_vector_enabled` | false | 实验默认关闭 |
| v0.7 | `enable_mcp_tools` | true | 有配置才连接 |
| v0.7 | `mcp_connect_timeout_seconds` | 10 | 单 server |
| v0.7 | `mcp_require_approval` | true | 默认审批 |

所有配置名落地前必须再次检查现有 Settings，避免重复或语义冲突。

---

# 15. 每个版本的统一退出条件

版本只有满足以下全部条件才算完成：

1. 本版本所有 Phase commit 独立、可回滚。
2. 相关新增测试全绿。
3. 全量 pytest、ruff、compileall 全绿。
4. `python main.py --once "总结一下你自己"` 通过。
5. 涉及 Web/Desktop 时完成对应人工 smoke test。
6. 涉及真实 provider 时完成一次 Qwen 实测，并记录模型、时间、结果。
7. 涉及 MemPalace 时确认 `memory_details` 与 Outbox 生命周期无回归。
8. 新配置同步到 `.env.example` 和 README。
9. 新后台资源具备 start/shutdown/reset 测试。
10. 文档明确降级行为和未解决限制。

禁止以“功能代码已经写完”代替完成定义。

## 15.1 Phase commit 对照表

除 v0.2.1 Phase 0 随初始基线一起提交外，commit 与 Phase 一一对应：

| 版本/Phase | Commit message |
|---|---|
| v0.2.1 Phase 1 | `chore: import Bigbox v0.2 working baseline` |
| v0.2.1 Phase 2 | `ci: add Windows baseline verification` |
| v0.2.1 Phase 3 | `test: add decision evaluation baseline` |
| v0.3 Phase 1 | `v0.3 phase 1: add fail-closed tool risk model` |
| v0.3 Phase 2 | `v0.3 phase 2: gate risky tool calls in process` |
| v0.3 Phase 3 | `v0.3 phase 3: expose approval workflow to web and cli` |
| v0.3 Phase 4 | `v0.3 phase 4: narrow default filesystem permissions` |
| v0.3 Phase 5 | `v0.3 phase 5: require local web session token` |
| v0.3 Phase 6 | `v0.3 phase 6: align prompts with runtime approval` |
| v0.4 Phase 1 | `v0.4 phase 1: add async agent parity` |
| v0.4 Phase 2 | `v0.4 phase 2: make graph runtime async and run-scoped` |
| v0.4 Phase 3 | `v0.4 phase 3: make graph events the single workflow source` |
| v0.4 Phase 4 | `v0.4 phase 4: persist run-scoped async checkpoints` |
| v0.4 Phase 5 | `v0.4 phase 5: split web application by responsibility` |
| v0.4 Phase 6 | `v0.4 phase 6: run graph through async sse runtime` |
| v0.5 Phase 1 | `v0.5 phase 1: add structured decision model adapter` |
| v0.5 Phase 2 | `v0.5 phase 2: evaluate llm routing in shadow mode` |
| v0.5 Phase 3 | `v0.5 phase 3: plan complex requests with guarded llm` |
| v0.5 Phase 4 | `v0.5 phase 4: combine verifier invariants and llm judge` |
| v0.5 Phase 5 | `v0.5 phase 5: orchestrate sequential subtasks` |
| v0.6 Phase 1 | `v0.6 phase 1: separate execution outcome from final response` |
| v0.6 Phase 2 | `v0.6 phase 2: stream only verified final responses` |
| v0.6 Phase 3 | `v0.6 phase 3: enforce token based context budgets` |
| v0.6 Phase 4 | `v0.6 phase 4: externalize long tool outputs safely` |
| v0.6 Phase 5 | `v0.6 phase 5: maintain revisioned session summaries` |
| v0.7 Phase 1 | `v0.7 phase 1: separate curated knowledge index contract` |
| v0.7 Phase 2 | `v0.7 phase 2: evaluate optional qdrant hybrid retrieval` |
| v0.7 Phase 3 | `v0.7 phase 3: pin and prove mcp sdk major version` |
| v0.7 Phase 4 | `v0.7 phase 4: connect gated mcp tools` |
| v0.7 Phase 5 | `v0.7 phase 5: unify release and archive legacy prototype` |

如果一个 Phase 大到无法用一个清晰 commit 表达，先修改本文把它拆成两个 Phase，禁止在实现时
临时制造“phase 3 part 1/part 2”而不更新计划。

---

# 16. 立即执行建议

当前只开始 v0.2.1，不并行进入 v0.3。

第一张施工单是：

```text
任务：执行 docs/ITERATION_MASTER_PLAN_V2.md 的 v0.2.1 Phase 0。

范围：
- 只审计敏感信息和 Git ignore；
- 只允许修改 .gitignore、必要时 .env.example、docs/BASELINE.md；
- 不修改业务代码；
- 不提交真实密钥；
- 不删除任何 build/dist/release/memory 数据；
- 完成后跑 pytest、ruff、compileall；
- 给出准备纳入 initial commit 的文件范围和仍被忽略的运行数据范围。

停止条件：
- 发现任何真实密钥；
- 发现 .env、MemPalace palace、session 或 Outbox 将被纳入 Git；
- 测试不再维持当前基线。
```

Phase 0 经过人工检查后，再建立 `v0.2-baseline`。在这个基线之前，不执行安全、async、
checkpoint、LLM、Qdrant 或 MCP 功能改造。
