# Bigbox-AI-Agent 完整迭代总方案（从 0 开始完整版）

> 版本：2026-07-27
> 用途：本文档是一份自包含的项目升级手册。包含现状勘察、对标差距分析、完整建议，
> 以及 v0.3 ~ v0.7 五个迭代的可直接执行提示词。每份提示词都锚定在仓库真实代码符号上，
> 可以整段粘贴给任意编码 Agent（Droid / Codex / Kimi Code 等）执行。

---

# 第一部分：项目现状勘察

## 1.1 项目定位

Bigbox-AI-Agent 是一个面向个人使用的 AI 操作系统骨架（Python 3.11+，Windows 桌面优先）：

- LangGraph 编排：`START -> manager -> router -> planner -> specialist -> verifier -> finalize -> END`
- 4 个 Agent（总管 / 知识库 / 工作执行 / 创意），全部是 `BaseAgent` 的构造器包装
- Context Engine v0.2：7 层上下文分层组装，24000 字符预算
- MemPalace 记忆侧车 + 本地 JSONL 审计 + 自研 TF-IDF 知识检索
- FastAPI Web Console（AG-UI SSE 协议）+ pywebview 桌面壳 + 移动端加密中继
- 工具：工作区文件、受控命令、Codex / Factory Droid / Kimi Code / Cursor Cloud / n8n 委托
- 模型：Qwen3.8 Token Plan 优先，OpenAI 次之，无 Key 走 local 离线模式

## 1.2 核心代码符号地图（后续提示词全部锚定于此）

| 文件 | 关键符号 | 现状 |
|---|---|---|
| core/graph.py | `AgentState`(TypedDict)、`AgentGraph.invoke`、`build_graph`、节点 `manager_node/router_node/planner_node/run_specialist/verifier_node/finalize_node` | `builder.compile()` 无 checkpointer；recursion_limit=40；progress_callback 存在 state 里 |
| core/agent.py | `BaseAgent.run`、`AgentProtocol`、`MAX_TOOL_ROUNDS=16`、`MAX_TOOL_MESSAGE_CHARACTERS=30000`、`_invoke_model`、`create_chat_model`、`extract_text_content` | 手写同步 ReAct 循环；工具异常喂回模型；无流式 |
| core/router.py | `AgentRouter`、`RouteDecision(task_type, agent_name, reason)`、`TaskType` Literal 六类、`_keywords`、`_agent_map`、`route_with_context` | 纯关键词计分 + 9 个跟进标记词 |
| core/autonomy.py | `build_execution_plan(request, task_type)`、`verify_execution(plan, result, iteration)`、`ACTION_MARKERS`、`DELEGATION_TOOLS`、`_promises_more_work` | 零 LLM，全正则启发式；max_iterations=3 写死 |
| core/cancellation.py | `bind_cancellation/raise_if_cancelled/reset_cancellation` | contextvar 模式（后续 observability 模块模仿它） |
| agents/*.py | `ManagerAgent.receive()` 不调模型 | Manager 是仪式性空壳节点 |
| context/engine.py | `ContextEngine.assemble/_render/record_turn`、7 层 sections、`max_characters=24000` | 字符预算、固定顺序截断 |
| context/session_store.py | `SessionStore.merge_messages/load/save` | 每 thread 一个 JSON，按消息 id 去重 |
| memory/memory.py | `MemoryManager.search_knowledge`（自研 TF-IDF 中文 2-gram）、记忆门控正则、秘钥脱敏 | `VectorMemory` 只是 Protocol，Qdrant 从未实现 |
| memory/mempalace.py | 子进程侧车 + outbox 后台线程 | 不动它 |
| tools/registry.py | `ToolRegistry.register/register_function/all` | 无风险元数据 |
| tools/defaults.py | `build_agent_tools(settings)`、`build_workspace_tools(settings)`，工具名：read_web_page / call_n8n_webhook / list_workspace_files / read_workspace_file / write_workspace_file / delete_workspace_path / run_project_command / delegate_to_codex / delegate_to_factory_droid / delegate_to_kimi_code / delegate_to_cursor_cloud / get_cursor_cloud_usage | delete 工具描述写着"完全自主任务可直接调用" |
| capabilities/manager.py | `CapabilityManager.snapshot/update_permissions/_default_roots/_permission_policy`、MCP CRUD（`add/update/delete/test_mcp_server`、`_normalize_server`）、`default_capability_path` -> %APPDATA% | `_default_roots()` 返回 [workspace, ~/Desktop, ~/Documents]；MCP 只登记探活、从未接入 |
| web/app.py（~1100 行） | `create_app`、`RuntimeContainer`、`_text_chunks(text, size=48)`、`event_stream`（Queue+Thread 桥接）、40+ 路由 | 零认证；AG-UI 层预计算路由/计划与 graph 内部重复；伪流式 |
| config/settings.py | `Settings`（pydantic-settings，env_file=".env"）、`active_provider`、`resolved_agent_workspace` | 全部新配置加这里 |
| src/bigbox_agent | v0.0 旧原型 | pyproject 入口仍指向它，双轨并存 |

## 1.3 工程质量信号

- 代码量约 9,000~11,000 行 Python（含 tests ~3,500 行）+ 3,000 行原生 JS 前端
- 类型注解优秀（`from __future__ import annotations`、3.11 语法、Protocol、dataclass slots）
- 34 个测试文件，全部离线可跑，但**无 CI**
- 根目录 18 个 build-* + 17 个 dist-* 目录 = 手工 PyInstaller 快照当版本管理
- ruff 只配了 line-length=100，无规则集；无 mypy、无 coverage
- 实质 Windows-only（Win32 单实例、APPDATA、PowerShell 假设）

---

# 第二部分：对标全球成熟 Agent 的差距分析

对标对象：Claude Code / Factory Droid、OpenAI Agents SDK、Manus、Devin、
LangGraph 官方生产实践、MCP 生态。

| 维度 | 成熟 Agent 的做法 | Bigbox 现状 | 差距 |
|---|---|---|---|
| 路由/规划 | LLM 结构化输出路由（置信度）+ LLM 计划 | 关键词计分 + 正则验证器，零 LLM | 致命 |
| 执行架构 | Orchestrator 分解 → 多 Agent 协作 → 汇总 | Manager 空壳，单 specialist 单轮 | 致命 |
| 安全 | 运行时审批门 + 风险分级 + 沙箱 | 无审批；prompt 却写"完全自主模式"；full 模式任意命令；默认授权整个 Desktop+Documents | 致命 |
| 持久化 | checkpoint、中断续跑、interrupt/resume | 无 checkpointer | 高 |
| 流式 | 真 token streaming + 工具中间输出流 | 跑完切 48 字符块伪流式 | 高 |
| 工具生态 | MCP 动态接入任意 server | MCP 只登记探活 | 高 |
| Web 安全 | 认证 + CORS/CSRF | 零认证且可写 .env / 开 full 模式 | 高 |
| 检索/记忆 | 向量+词法混合、token 精算、压缩摘要 | TF-IDF、字符预算硬截断 | 中 |
| 工程化 | CI、版本化发布 | 无 CI、手工快照 | 高 |
| 可移植性 | 跨平台 | Windows-only | 低（个人用可接受） |

三个结构性问题：

1. **"自主执行"与"无审批"自相矛盾**：graph directive 强制自主，高危工具只靠 prompt 一句
   "仅当用户明确要求"约束。成熟 Agent 都是运行时审批门 + 风险分级。
2. **规则系统在冒充智能**：路由、计划、验证全是中文关键词和正则（含个人化硬编码），
   表述稍变即崩。规则的正确定位是 LLM 失败时的兜底，不是主路径。
3. **web/app.py 上帝文件里 AG-UI 层重复计算路由/计划**，与 graph 内部真实决策是两份代码，
   必然漂移。

## 完整建议（按优先级）

- **P0 安全与信任**：工具风险分级 + 运行时审批门（AG-UI 审批卡片）、默认授权根收缩到
  项目工作区、Web Console 本机 token 认证。
- **P1 智能核心**：LLM 结构化路由（关键词降级为 fallback）、Manager 升级 Orchestrator
  （任务分解 + 汇总）、LLM-as-judge 验证器、LangGraph SqliteSaver checkpointer。
- **P2 体验与检索**：`astream_events` 真流式并消灭事件重复计算、token 预算 + 工具结果
  压缩 + 滚动摘要、Qdrant embedded 向量检索 + RRF 混合。
- **P3 生态与工程化**：MCP 官方 SDK 真接入、GitHub Actions CI（ruff 规则集 + mypy +
  coverage）、统一发布脚本、旧原型退役、web 拆包。

## 迭代依赖关系（不可跳跃）

```
v0.3 安全基线 ──> v0.4 智能核心 ──> v0.5 真流式/拆分 ──> v0.6 记忆检索 ──> v0.7 MCP/CI
 (contextvar、     (事件、结构化       (arun、runtime        (async 摘要)      (审批门复用、
  checkpointer、    基础设施)           拆分)                                   routes 拆分复用)
  审批门)
```

---

# 第三部分：总纲提示词（每个迭代提示词前必须附带）

```
【项目约定 - 每次迭代必须遵守】
项目根：C:\Users\Administrator\Documents\Bigbox-AI-Agent（Python 3.11+，Windows PowerShell 5.1 环境）。
动手前必读：README.md、core/graph.py、core/agent.py、config/settings.py，以及本迭代涉及的全部文件。

代码风格（严格模仿现有代码）：
- 每个文件第一行是模块 docstring，第二段是 from __future__ import annotations；
- 3.11 类型语法：X | None、dict[str, Any]、Literal、Protocol、TypedDict、dataclass(slots=True)；
- 公开函数/方法必须有一行式英文 docstring；注释极少，只在有隐藏约束时写；
- 异常吞噬处必须带 noqa 说明，模仿现有 "# noqa: BLE001 - tool boundary" 风格；
- 行宽 100（pyproject 中 ruff line-length=100）。

配置约定：所有新配置项加入 config/settings.py 的 Settings（pydantic-settings，env_file=".env"），
同步更新 .env.example 和 README.md 的环境变量表格。

测试约定：测试放 tests/，全部离线可跑（llm_provider="local" 或 monkeypatch 假模型，参考
tests/test_graph.py 现有假模型写法）。禁止测试中调用真实 LLM 或写用户主目录。

验收命令（每迭代结束必须全绿）：
python -m pytest -q
python -m ruff check .
python -m compileall -q core agents config memory tools context capabilities web usage
另外跑一次 python main.py --once "总结一下你自己" 确认 local 模式端到端不报错。

禁止事项：不删除 build-*/dist-*/release* 目录；不动 .env 真实密钥；不改 mobile/ 与
memory/mempalace.py（除非迭代明确要求）；不引入本迭代未声明的新依赖；
不破坏 AG-UI 既有事件类型（RUN_STARTED/STEP_*/TEXT_MESSAGE_*/STATE_SNAPSHOT/RUN_FINISHED/RUN_ERROR
以及 CustomEvent：bigbox.workflow / bigbox.routing / bigbox.plan / bigbox.progress / bigbox.verification）。
每完成一个 Phase 提交一次 git commit，message 格式："v0.X phase N: 一句话"。
```

---

# 第四部分：五个迭代的完整提示词

## 迭代 v0.3 —— 安全基线：工具风险分级 + 运行时审批门 + Checkpoint + 权限收缩 + Web 认证

```
你在 Bigbox-AI-Agent 上实施 v0.3 安全基线迭代。先附带执行【项目约定】总纲。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
背景（已核实的现状，直接引用真实代码符号）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. core/graph.py 的 run_specialist 节点给 specialist 注入 directive：
   "你处于完全自主执行模式：除密钥操作外，直接使用已有工具推进"，
   而 tools/defaults.py 中 delete_workspace_path 的描述写着"完全自主任务可直接调用"，
   run_project_command 在 full 模式下等于任意程序执行——高危操作没有任何运行时确认。
2. capabilities/manager.py 的 _default_roots() 返回 [runtime_workspace, ~/Desktop, ~/Documents]，
   即文件写删工具默认可作用于用户全部文档。
3. web/app.py 的 create_app 全部接口零认证，其中 PUT /api/model-config、
   PUT /api/integration-config 会把 API Key 写进 .env，PUT /api/capabilities/permissions
   可把 command_mode 改成 full。
4. core/graph.py 的 builder.compile() 没有 checkpointer，长任务不可恢复。
5. BaseAgent.run（core/agent.py）的工具循环是同步 for 循环，最多 MAX_TOOL_ROUNDS=16 轮，
   工具执行点在 "tool.invoke(call.get('args', {}))" 这一行，graph 在 web 层是后台 Thread 里
   同步跑的（web/app.py event_stream 内 run_workflow + Queue 桥接）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 1：工具风险分级元数据
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1.1 新建 tools/risk.py：
    RiskLevel = Literal["read", "write", "execute", "destructive"]
    @dataclass(frozen=True, slots=True)
    class ToolRisk:
        level: RiskLevel
        summary: str            # 给审批弹窗看的一句话中文说明
        requires_approval: bool # destructive 默认 True，其余默认 False
    提供 get_tool_risk(tool: BaseTool) -> ToolRisk 与 set_tool_risk(tool, risk)，
    实现方式：写入 tool.metadata（BaseTool 自带 metadata: dict | None 字段），
    键名 "bigbox_risk"。缺省时返回 ToolRisk(level="execute", summary="未标注风险的工具",
    requires_approval=False)——保守但不阻断存量行为。

1.2 修改 tools/registry.py：
    ToolRegistry.register_function 增加关键字参数 risk: ToolRisk | None = None，
    非 None 时调用 set_tool_risk。保持旧调用（不传 risk）完全兼容。

1.3 修改 tools/defaults.py，为全部工具标注（逐个写死，不许偷懒批量）：
    read_web_page                -> read
    call_n8n_webhook             -> execute（外部副作用，requires_approval=False）
    list_workspace_files         -> read
    read_workspace_file          -> read
    write_workspace_file         -> write
    delete_workspace_path        -> destructive（requires_approval=True）
    run_project_command          -> controlled 模式标 execute；构造时若
                                    permissions["command_mode"] == "full" 则标
                                    destructive + requires_approval=True
    delegate_to_codex            -> execute
    delegate_to_factory_droid    -> execute
    delegate_to_kimi_code        -> execute（allow_edits=true 路径在 Phase 2.6 由
                                    参数级审批覆盖）
    delegate_to_cursor_cloud     -> destructive（云端写操作，requires_approval=True）
    get_cursor_cloud_usage       -> read

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 2：审批门（ApprovalBroker，不用 LangGraph interrupt）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
设计决策说明：LangGraph 的 interrupt() 在 resume 时会从节点开头重放整个节点，而
run_specialist 节点内含多轮模型调用，重放会重复计费且破坏 usage 账本。因此审批门用
进程内阻塞等待实现，与现有 Queue+Thread 的 web 执行模型天然兼容。

2.1 新建 core/approval.py：
    @dataclass(slots=True)
    class ApprovalRequest:
        approval_id: str        # uuid4 hex
        run_id: str
        tool_name: str
        risk_level: str
        summary: str            # ToolRisk.summary
        arguments_preview: dict[str, str]  # 每个参数值 str() 后截断到 200 字符
        created_at: float       # time.time()

    class ApprovalBroker:
        """Thread-safe in-process approval gate for destructive tool calls."""
        def request(self, request: ApprovalRequest,
                    notify: Callable[[dict[str, Any]], None] | None,
                    timeout_seconds: float) -> Literal["approved", "denied", "timeout"]
            # 内部：threading.Event + dict[approval_id, decision]，Lock 保护；
            # 调用 notify 发出事件（payload 见 2.4）后 event.wait(timeout)；
            # 超时返回 "timeout"。默认拒绝语义：timeout 与 denied 都不执行工具。
        def resolve(self, approval_id: str, approved: bool) -> bool
            # 未知 id 返回 False；重复 resolve 幂等返回 True。
        def pending(self, run_id: str | None = None) -> list[ApprovalRequest]
    模块级单例 get_approval_broker()（参考 core/cancellation.py 的模块级风格）。

2.2 config/settings.py 新增：
    approval_timeout_seconds: float = Field(default=120.0, ge=5.0, le=3600.0)
    approval_mode: Literal["gate", "auto_approve", "auto_deny"] = "gate"
    # auto_approve 仅供 CLI --once 与测试用；desktop/web 强制 gate。

2.3 修改 core/agent.py 的 BaseAgent.run 工具循环：
    在 "tool = tools_by_name.get(call['name'])" 之后、tool.invoke 之前插入审批检查：
    risk = get_tool_risk(tool)
    if risk.requires_approval:
        decision = broker.request(...)   # broker 与 run_id 通过新增字段传入，见 2.5
        if decision != "approved":
            result = f"Tool blocked by approval gate: {decision}"
            tool_trace 追加 {"name": call["name"], "success": False,
                             "duration_ms": ..., "summary": result,
                             "approval": decision}
            继续 append ToolMessage（内容为该 result），不执行工具，进入下一个 call。
    批准则正常执行，tool_trace 条目增加 "approval": "approved"。
    未标注审批的工具路径零改动。

2.4 事件契约（进度回调 -> web SSE）：
    审批请求经现有 progress_callback 通道发出（BaseAgent._emit_progress）：
    {"type": "approval_required", "approval_id": ..., "run_id": ...,
     "tool": ..., "risk_level": ..., "summary": ..., "arguments_preview": {...},
     "timeout_seconds": 120}
    决议后发 {"type": "approval_resolved", "approval_id": ..., "decision": "approved"|"denied"|"timeout"}。
    web/app.py 的 event_stream 中现有 progress_events Queue 消费逻辑把这两个 type
    转成 CustomEvent，name 分别为 "bigbox.approval_request" 与 "bigbox.approval_resolved"。

2.5 管道打通（run_id 传递链）：
    AgentState（core/graph.py）新增 run_id: str 字段；AgentGraph.invoke 新增
    keyword 参数 run_id: str = ""；run_specialist 把 run_id 与 broker 传给
    agents[selected].run —— 给 BaseAgent.run 增加两个末尾 keyword 参数
    run_id: str = "" 与 approval_broker: ApprovalBroker | None = None，
    并同步更新 core/agent.py 的 AgentProtocol.run 签名。
    approval_mode="auto_approve" 时 BaseAgent 不调 broker 直接放行；
    "auto_deny" 时直接按 denied 处理（测试用）。
    main.py 的 CLI 路径：交互模式在终端用 input() 实现同步审批
    （打印 summary + arguments_preview，y/N），--once 模式默认 auto_deny 并在输出中
    说明"检测到高危操作已拦截，请在桌面端执行"。

2.6 Kimi 参数级审批：tools/kimi_tool.py 的 execute 若收到 allow_edits=true，
    在真正拼 --auto 参数前也走一次 broker.request（tool_name="delegate_to_kimi_code",
    summary="Kimi 将获得自动编辑授权"）。通过构造函数注入 broker，不搞全局 import。

2.7 Web API：web/app.py 新增
    POST /api/runs/{run_id}/approvals/{approval_id}  body: {"approved": true|false}
    -> {"ok": bool}；404 当 approval_id 未知。
    GET /api/approvals?run_id=xxx -> {"pending": [ApprovalRequest 序列化]}（前端刷新恢复用）。

2.8 前端 web/static/app.js + index.html + styles.css：
    监听 bigbox.approval_request CustomEvent，在对话流中渲染内联审批卡片：
    工具名、风险等级徽章（destructive 红色）、summary、参数预览表、
    [批准] [拒绝] 两个按钮 + 剩余秒数倒计时（timeout_seconds 递减）。
    点击后 POST 2.7 接口，收到 bigbox.approval_resolved 后卡片置灰显示结果。
    页面加载时拉一次 GET /api/approvals 恢复未决卡片。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 3：LangGraph Checkpointer（持久化基座）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
3.1 pyproject.toml dependencies 增加 "langgraph-checkpoint-sqlite>=2.0"。
3.2 core/graph.py：build_graph 中
    from langgraph.checkpoint.sqlite import SqliteSaver
    conn = sqlite3.connect(str(settings.bigbox_memory_dir / "checkpoints.sqlite"),
                           check_same_thread=False)
    builder.compile(checkpointer=SqliteSaver(conn))
    AgentGraph.invoke 的 config 增加 {"configurable": {"thread_id": thread_id}}，
    保留 recursion_limit=40。
    注意：AgentState 里 progress_callback 是 Callable，不可序列化——把它从 AgentState
    移出，改为模块级 contextvar 传递：新建 core/observability.py
    （bind_progress_callback / current_progress_callback / reset，模仿
    core/cancellation.py 的 contextvar 模式），graph 节点内所有
    state.get("progress_callback") 改为 current_progress_callback()。
    run_id 也放进该 contextvar 模块。这是本 Phase 最大的坑，必须处理，
    否则 SqliteSaver 序列化 state 直接报错。
3.3 settings 新增 checkpoint_enabled: bool = True；False 时 compile() 不带
    checkpointer（供测试与旧行为回退）。
3.4 数据卫生：checkpoints.sqlite 加入 .gitignore；FileTool 的保护名单
    （已保护 sessions/mempalace_inbox 的位置）增加 checkpoints.sqlite。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 4：默认权限收缩
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
4.1 capabilities/manager.py：_default_roots() 只返回 [self.runtime_workspace]，
    删除 Desktop/Documents 两项。
4.2 迁移兼容：_permission_policy 中，若 state["permissions"] 不存在（用户从未显式
    保存过权限），返回的 dict 增加 "roots_source": "default"；若存在则 "configured"。
    snapshot() 透传该字段。
4.3 前端权限设置页（app.js 中现有 permissions 相关 UI）：当 roots_source=="default"
    时显示提示条："当前仅授权项目工作区。如需操作其他目录，请显式添加。"
4.4 update_permissions 保持不变（已有校验目录存在的逻辑）。
4.5 tools/defaults.py 中 delete_workspace_path 的 description 删除
    "完全自主任务可直接调用"，改为"该操作会触发用户审批确认"。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 5：Web Console 本机 Token 认证
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
5.1 新建 web/auth.py：
    generate_session_token() -> str  # secrets.token_urlsafe(32)
    make_auth_dependency(token: str) -> Callable  # FastAPI Depends，校验
    请求头 Authorization: Bearer <token> 或查询参数 ?token=<token>（首次跳转用），
    失败抛 HTTPException(401, "Missing or invalid local session token")。
5.2 web/app.py：create_app 增加 keyword 参数 auth_token: str | None = None；
    None 时禁用认证（保持全部现有测试兼容，测试逐个显式开启）。
    非 None 时以下接口全部挂 Depends：
    - 全部 PUT/POST/DELETE（含 /api/ag-ui、/api/chat、/api/runs/*、
      /api/capabilities/*、/api/model-config、/api/integration-config、
      /api/attachments*、/api/transcribe、/api/knowledge-notes）
    - GET /api/status、/api/usage、/api/history、/api/sessions/*、/api/model-config、
      /api/integration-config、/api/approvals
    豁免：GET /（静态页）、/api/health、/static/*、以及三个 /api/mobile-*
    （mobile 有自己的加密信封，本迭代不动）。
5.3 desktop.py：启动时 token = generate_session_token()，create_app(...,
    auth_token=token)，webview 打开 URL 改为 http://127.0.0.1:{port}/?token={token}。
5.4 前端 app.js：启动时从 location.search 取 token，存入 sessionStorage 并用
    history.replaceState 从地址栏擦除；封装统一 fetch wrapper 给所有请求加
    Authorization 头；/api/ag-ui 的 SSE 请求同样带头。
    401 时页面显示"会话凭证失效，请重启桌面应用"。
5.5 main.py --web（非 desktop）模式：生成 token 后打印到终端
    "Web Console: http://127.0.0.1:8000/?token=xxxx"，settings 新增
    web_auth_enabled: bool = True 允许老用户关闭。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 6：Prompt 矛盾消解
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
6.1 core/graph.py run_specialist 中 directive 的
    "你处于完全自主执行模式：除密钥操作外，直接使用已有工具推进，不要把可执行步骤推回给用户。"
    改为
    "你处于自主执行模式：直接使用已有工具推进，不要把可执行步骤推回给用户；
     删除、任意命令等高危操作会自动弹出用户审批，被拒绝时换安全路径或说明原因，
     不要反复重试同一高危调用。"
6.2 逐个检查 tools/defaults.py 全部 description 与 work_agent.md，删除所有
    "完全自主""可直接调用"类措辞，统一为"高危操作需经用户审批"。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
测试（新增文件与具体用例）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
tests/test_approval_gate.py：
  - test_destructive_tool_blocks_until_approved：假模型第一轮返回带
    delete_workspace_path tool_call 的响应；后台线程延迟 resolve(approved=True)；
    断言工具真实执行且 tool_trace 含 approval=="approved"。
  - test_denied_tool_not_executed：resolve(approved=False)，断言目标文件仍存在、
    tool_trace 的 success 为 False 且 summary 含 "denied"。
  - test_timeout_defaults_to_deny：approval_timeout_seconds=0.2 不 resolve，
    断言返回 "timeout" 且工具未执行。
  - test_read_tool_bypasses_gate：list_workspace_files 不产生 approval 事件。
  - test_auto_approve_mode_skips_broker。
  - test_progress_events_contain_approval_payload：收集 progress_callback 事件，
    断言 approval_required 事件字段完整（approval_id/tool/risk_level/timeout_seconds）。
tests/test_web_auth.py：
  - test_write_endpoints_reject_missing_token（参数化遍历 PUT/POST 端点，断言 401）。
  - test_valid_bearer_token_passes。
  - test_health_and_static_exempt。
  - test_query_token_accepted_once。
tests/test_checkpointer.py：
  - test_graph_state_survives_reinvoke：同 thread_id 两次 invoke，检查
    checkpoints.sqlite 生成且第二次运行不报序列化错误（重点回归 3.2 的 contextvar 改造）。
  - test_progress_callback_not_in_state：断言 invoke 后返回 state 中无
    progress_callback 键。
tests/test_capabilities.py 增补：
  - test_default_roots_only_workspace。
  - test_roots_source_flag。
既有测试适配：test_graph.py / test_web.py / test_agent_tools.py 中因签名变更
（BaseAgent.run 新参数、create_app 新参数）需要的最小修改，逐个说明改动原因。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
验收标准（DoD）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
A. 桌面端发"把 workspace 里的 xxx 目录删了"，对话流出现审批卡片，拒绝后 Agent
   给出替代说明而不是执行删除；批准后正常删除。
B. curl 不带 token 打 PUT /api/model-config 返回 401；带 token 正常。
C. 新装环境（无 capabilities.json）默认 roots 只有项目目录。
D. pytest / ruff / compileall 全绿；python main.py --once 正常。
E. README.md 环境变量表新增 approval_timeout_seconds、approval_mode、
   checkpoint_enabled、web_auth_enabled 四行；新增"审批门"小节（10 行以内）。
```

## 迭代 v0.4 —— 智能核心：LLM 结构化路由 + LLM 计划/验证 + Orchestrator 任务分解

```
你在 Bigbox-AI-Agent 上实施 v0.4 智能核心迭代（前置依赖：v0.3 已合入，
core/observability.py contextvar 与 checkpointer 已存在）。先附带执行【项目约定】总纲。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
背景（已核实现状）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. core/router.py：AgentRouter 用 _keywords 类变量做关键词计分，
   RouteDecision(task_type, agent_name, reason) 是 frozen dataclass，
   TaskType = Literal["conversation","research","coding","writing","analysis","automation"]，
   _agent_map 映射到 manager_agent/knowledge_agent/work_agent/creative_agent。
   route_with_context 有 9 个 follow-up 标记词的意图继承逻辑。
2. core/autonomy.py：build_execution_plan(request, task_type) 返回
   {"goal","steps","requires_tools","evidence_tools","max_iterations":3}，
   verify_execution(plan, result, iteration) 返回 {"status","reason","retry"}，
   全部靠 ACTION_MARKERS/DELEGATION_TOOLS/CONTINUATION_MARKERS 关键词与
   _promises_more_work 的正则。
3. agents/manager_agent.py 的 receive() 不调模型，manager 节点是空壳；
   graph 拓扑：START→manager→router→planner→(conditional)specialist→verifier→
   (retry 回 specialist / finalize)→END。
4. create_chat_model（core/agent.py）返回全局单个 ChatOpenAI；usage 账本在
   UsageManager，模型调用记账在 BaseAgent._invoke_model。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 1：结构化输出基础设施
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1.1 新建 core/structured.py：
    def invoke_structured[T: BaseModel](
        model: BaseChatModel, schema: type[T],
        system: str, user: str, *,
        usage: UsageManager | None, usage_provider: str, usage_kind: str,
    ) -> T | None
    实现：model.with_structured_output(schema, method="function_calling").invoke(...)，
    包 try/except：任何异常（含 OutputParserException、超时、字段校验失败）记一条
    usage 失败记录并返回 None——None 即"降级到规则 fallback"的统一信号。
    记账：成功/失败都调 usage.record(usage_provider, usage_kind, ...)，
    duration_ms 照 BaseAgent._invoke_model 的 monotonic 写法。
    注意 Qwen 端点走 OpenAI 兼容 function calling；qwen3.8-max-preview 强制思考模式，
    如 with_structured_output 与 extra_body enable_thinking 冲突导致解析失败，
    允许在 create_chat_model 增加 keyword 参数 structured: bool 来构造一个
    不带 enable_thinking 的轻量副本模型（同 key 同 base_url），在 build_graph 里
    创建 decision_model 专用于路由/计划/验证。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 2：LLM 路由
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
2.1 新建 core/llm_router.py：
    class LLMRouteDecision(BaseModel):
        task_type: Literal["conversation","research","coding","writing","analysis","automation"]
        confidence: float = Field(ge=0.0, le=1.0)
        reason: str = Field(max_length=200)
        is_follow_up: bool
    class LLMRouter:
        def __init__(self, model, fallback: AgentRouter, usage, *,
                     confidence_floor: float = 0.55)
        def route_with_context(self, request, recent_context) -> RouteDecision
    Prompt 要求（写成模块级常量 ROUTER_SYSTEM_PROMPT）：
    - 角色：任务分诊器；给出六选一分类；
    - 注入近 6 条 recent_context（role: content 格式，每条截 200 字符）；
    - 明确规则：跟进语境（"继续""刚才这个"）继承上一个非 conversation 意图；
      既含研究又含写作时按"最终交付物"判型；纯闲聊/问候是 conversation。
    决策逻辑：
    decision = invoke_structured(...)
    if decision is None or decision.confidence < confidence_floor:
        return fallback.route_with_context(request, recent_context)  # reason
        # 前缀改为 "关键词回退：" 便于日志区分
    return RouteDecision(decision.task_type, AgentRouter._agent_map[decision.task_type],
                         f"LLM路由(置信度{decision.confidence:.2f})：{decision.reason}")
    复用 core/router.py 的 RouteDecision 类型不变——下游 graph/web/tests 零感知。
2.2 core/graph.py build_graph：
    provider != "local" 时 router = LLMRouter(decision_model, AgentRouter(), usage)，
    否则维持 AgentRouter()。router_node 代码不变（duck typing，两者都有
    route_with_context）。
2.3 settings 新增 router_mode: Literal["auto","llm","keyword"] = "auto" 与
    router_confidence_floor: float = Field(default=0.55, ge=0.0, le=1.0)。
    keyword 强制旧行为（回归逃生舱）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 3：LLM 计划生成
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
3.1 core/autonomy.py 增加：
    class PlanStep(BaseModel):
        description: str = Field(max_length=120)
        needs_tool: bool
    class LLMExecutionPlan(BaseModel):
        steps: list[PlanStep] = Field(min_length=2, max_length=6)
        requires_tools: bool
        evidence_tools: list[str] = Field(max_length=8)
        risk_note: str = Field(default="", max_length=200)
    def build_execution_plan_llm(model, request, task_type, available_tools:
        list[str], usage) -> dict[str, Any] | None
    Prompt 注入 available_tools（真实工具名列表，来自 build_graph 里的
    capabilities dict），要求 evidence_tools 只能从该列表选；返回后做后校验：
    过滤掉不在 available_tools 里的工具名；转换为与现有 build_execution_plan
    完全同构的 dict（goal/steps[str]/requires_tools/evidence_tools/max_iterations=3），
    steps 取 PlanStep.description。None 时调用方降级到现有 build_execution_plan。
3.2 删除个人化硬编码：全库 grep "合肥"，把 memory/memory.py 记忆门控中含地名的
    正则改为通用模式（如 "时效性查询" 类判断改为匹配 "(新闻|天气|股价|比分)" 而不
    绑定城市）；本 Phase 只处理 autonomy/router/memory 三处规则表中的个人化项，
    列出修改清单在 commit message 里。
3.3 planner_node（core/graph.py）改为：先试 LLM 版（provider!="local" 且
    settings.planner_mode!="rule"），失败降级规则版；plan dict 增加
    "source": "llm"|"rule" 字段。settings 新增 planner_mode:
    Literal["auto","rule"] = "auto"。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 4：LLM-as-judge 验证器
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
4.1 core/autonomy.py 增加：
    class Verdict(BaseModel):
        status: Literal["complete","retry","incomplete"]
        missing: list[str] = Field(default_factory=list, max_length=5)
        reason: str = Field(max_length=300)
    def verify_execution_llm(model, plan, result, iteration, usage)
        -> dict[str, Any] | None
    输入构造：plan 的 goal/steps、result["result"] 截前 3000 字符、
    tool_trace 压缩表（每条 name/success/summary 前 150 字符）、iteration 与
    max_iterations。Prompt 判据（写成常量 VERIFIER_SYSTEM_PROMPT）：
    - 回复只是宣布下一步而没有做 -> retry；
    - 计划要求实际执行但无成功工具证据 -> retry；
    - 已到 max_iterations 仍缺证据 -> incomplete；
    - 交付物完整且证据充分 -> complete。
    返回 {"status", "reason", "retry": status=="retry", "missing", "source": "llm"}。
    硬性护栏（代码层，不信任 LLM）：iteration >= max_iterations 时强制把
    retry 改为 False、status 改为 incomplete（保留 LLM reason）。
4.2 冲突审计：verifier_node 中同时算一次规则版 verify_execution，若两者 status
    不同，用 logging 记一条 WARNING（logger 名 "bigbox.verifier"，输出到现有
    logs/ 目录的标准 logging 配置；若项目尚无 logging 初始化，在 main.py 补一个
    logging.basicConfig 到 logs/bigbox.log）。最终采用 LLM 版；LLM 返回 None 时
    采用规则版。
4.3 现有 bigbox.verification CustomEvent 的 payload 自然携带新增 source/missing
    字段（web 层是透传 dict，无需改）；前端 app.js 若有字段白名单则补充展示 missing。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 5：Manager 升级为 Orchestrator（顺序子任务）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
5.1 agents/manager_agent.py 增加方法：
    class Decomposition(BaseModel):
        needs_decomposition: bool
        subtasks: list[str] = Field(default_factory=list, max_length=4)
        reason: str = Field(max_length=200)
    def plan_decomposition(self, request: str, task_type: str) -> Decomposition
    调 invoke_structured；判据写入 prompt：只有当请求包含 2 个以上彼此独立的
    交付物（如"调研 X 并写成方案再生成代码"）才分解；单一目标一律
    needs_decomposition=False。模型为 None（local）恒返回 False。
5.2 core/graph.py 拓扑改造（保持向后兼容路径）：
    AgentState 新增字段：
        subtasks: list[dict[str, Any]]   # [{"request","task_type","agent","result","verification"}]
        subtask_index: int
        orchestration: dict[str, Any]    # {"enabled": bool, "reason": str}
        active_request: str
    新节点 decompose_node：位于 router 之后 planner 之前。
    task_type=="conversation" 或 provider=="local" 时直接
    {"orchestration": {"enabled": False}}；否则调 manager.plan_decomposition，
    needs_decomposition 时把每个 subtask 文本经 router.route_with_context 预路由，
    填充 subtasks 列表并发进度事件
    {"type": "decomposition", "subtasks": [{"request","agent"}...], "reason": ...}
    （web 层新增 CustomEvent name "bigbox.decomposition"）。
    条件边：
      orchestration.enabled == False -> 现有 planner 直通路径（原拓扑完全不变）
      enabled == True  -> subtask_planner 节点
    子任务环：subtask_planner（对当前 subtask 调 build_execution_plan[_llm]，
      写入 active_request/selected_agent/task_type/execution_plan）
      -> 对应 specialist（run_specialist 开头改为：request =
         state.get("active_request") or state["user_input"]）
      -> verifier -> 条件边：retry 回 specialist；否则 subtask_advance 节点
         （写回 subtasks[i]["result"]，index+1；未完 -> subtask_planner，
          完 -> synthesize 节点）。
    synthesize 节点：manager 用普通模型调用（复用 BaseAgent.run，
    execution_directive="把以下各子任务结果汇总为一份连贯回复，标注每部分来源"，
    subtask 结果拼进 assembled_context）产出 final_result，随后走 finalize。
    每个子任务的 iteration 独立清零；recursion_limit 从 40 提到 80。
5.3 finalize_node 的 result 增加 "subtasks" 摘要（每个 subtask 的
    request/agent/status），单任务路径为空列表。
5.4 web 前端：收到 bigbox.decomposition 时渲染子任务清单条（进行中/完成打勾），
    依据后续 iteration_started 事件的 agent 字段更新状态。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
测试
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
tests/test_llm_router.py：
  - 假模型（with_structured_output 被 monkeypatch 返回固定 LLMRouteDecision）：
    test_llm_route_high_confidence_used、test_low_confidence_falls_back_to_keyword、
    test_structured_none_falls_back、test_follow_up_context_injected（断言 prompt
    里含最近 user 消息）、test_router_mode_keyword_forces_legacy。
tests/test_autonomy.py 增补：
  - test_llm_plan_filters_unknown_tools（LLM 返回不存在工具名被过滤）、
    test_llm_plan_none_falls_back_to_rule、
    test_verdict_iteration_guardrail（LLM 说 retry 但 iteration==max 时强制 incomplete）、
    test_verifier_conflict_logged（caplog 断言 WARNING）。
tests/test_orchestrator.py：
  - test_simple_request_skips_decomposition（拓扑走原路径，state 无 subtasks）、
  - test_multi_deliverable_decomposes_and_synthesizes（假 decomposition 返回 2 个
    subtask，断言两个 specialist 各被调一次、synthesize 输出含两部分、
    final_result["subtasks"] 长度 2）、
  - test_subtask_retry_isolated（第一个 subtask retry 一次不影响第二个的 iteration）、
  - test_local_mode_never_decomposes。
回归：test_graph.py 全部现有用例必须不改断言通过（local 模式走原路径是硬要求）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
验收标准
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
A. "帮我查一下 LangGraph 的 checkpoint 机制然后照着改我们的代码" 被 LLM 路由到
   合理链路，bigbox.routing 事件 reason 以 "LLM路由" 开头。
B. 断网/无 key（local）时全链路行为与 v0.3 完全一致。
C. usage.jsonl 出现 kind 为 router/planner/verifier 的记账条目。
D. README 更新：路由/计划/验证三层的 auto/降级说明 + 新环境变量表项
   （router_mode、router_confidence_floor、planner_mode）。
E. 全部测试与 ruff 绿。
```

## 迭代 v0.5 —— 真流式 + 事件单一事实源 + web/app.py 拆包 + async 化

```
你在 Bigbox-AI-Agent 上实施 v0.5 流式与架构治理迭代（前置：v0.3/v0.4 已合入）。
先附带执行【项目约定】总纲。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
背景（已核实现状）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. web/app.py 约 1100 行单文件：create_app 内嵌全部 40+ 路由；
   POST /api/ag-ui 的 event_stream 里，graph 在 Thread(run_workflow) 中同步跑，
   progress_events: Queue 桥接进度，跑完后用 _text_chunks(text, size=48) 把最终
   文本切块伪装 TEXT_MESSAGE_CONTENT 增量。
2. 同一 event_stream 在进入 graph 前自行调用 AgentRouter/build_execution_plan
   预计算并发 bigbox.routing/bigbox.plan 事件——与 graph 内部 router_node/
   planner_node 的真实决策是两份代码（v0.4 后 LLM 路由更不可能预计算一致，
   此问题已升级为正确性 bug）。
3. BaseAgent.run 全同步；工具循环里逐个 tool.invoke；graph.invoke 同步。
4. RuntimeContainer（web/app.py）持有 AgentGraph 单例，reset() 支持热重建。
5. AG-UI 编码用 ag_ui.encoder.EventEncoder，事件类型来自 ag_ui.core。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 1：核心 async 化（不动行为，只加 async 通道）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1.1 core/agent.py：BaseAgent 增加
    async def arun(self, ...同 run 的完整签名...) -> AgentResult
    实现策略：模型调用改用 runnable.astream(messages) 聚合（见 Phase 2 的 token
    透传），工具执行用 await asyncio.to_thread(tool.invoke, args)（工具内部有
    subprocess/网络阻塞，to_thread 是正确语义）；工具循环、审批门（broker.request
    是阻塞 wait，也包 to_thread）、usage 记账、tool_trace 逻辑与 run 完全一致。
    为避免 run/arun 双份漂移：把工具执行段抽成私有方法
    _execute_tool_call(call, tools_by_name, progress_callback) -> tuple[object, dict]
    （返回 result 与 trace 条目），run 直接调，arun 用 to_thread 调。
    AgentProtocol 增加 arun 声明。
1.2 core/graph.py：全部节点函数改为 async def（内部对 manager.receive 等纯 CPU
    调用无需 await；specialist 调 agents[selected].arun）；AgentGraph 增加
    async def ainvoke(...)（签名同 invoke，内部 await self.graph.ainvoke(...)）；
    保留同步 invoke = asyncio.run 包装（CLI 用），若事件循环已存在则抛
    RuntimeError 提示走 ainvoke。
    注意：确认 langgraph 版本支持 astream_events(version="v2")，不满足则升级
    pyproject 锁版本并说明。
1.3 契约测试先行：tests/test_async_parity.py——同一假模型下 run 与 arun 的
    AgentResult 逐字段相等（除 duration_ms 类时间字段）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 2：真 token 流式
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
2.1 BaseAgent.arun 中最终轮（无 tool_calls 的那轮）模型调用改为
    astream 逐 chunk 处理：每个 chunk 的增量文本通过 progress_callback 发
    {"type": "assistant_delta", "text": chunk_text}；聚合完整消息用于
    extract_text_content 与后续逻辑。中间轮（会产生 tool_calls 的轮）
    仍聚合后处理，不外发 delta（工具决策文本对用户无意义）。
    实现细节：用 langchain 的 AIMessageChunk 累加（+ 运算）得到完整 AIMessage，
    保证 usage_metadata 与 tool_calls 解析不受影响；
    若 provider 不支持流式（异常），降级一次性 invoke 并整段发一个 delta。
2.2 事件顺序契约（写进 web 层测试）：
    RUN_STARTED
    -> CustomEvent bigbox.workflow（保持现状）
    -> STEP_STARTED(manager) ... 各步骤事件全部改为由 graph 进度事件驱动（见 2.3）
    -> CustomEvent bigbox.routing   （payload 来自 router_node 的 route_decided 进度事件）
    -> CustomEvent bigbox.plan      （planner/subtask_planner 发出的新增 plan_ready 进度事件）
    -> TEXT_MESSAGE_START
    -> TEXT_MESSAGE_CONTENT × N（真增量，来自 assistant_delta）
    -> TEXT_MESSAGE_END
    -> CustomEvent bigbox.verification
    -> STATE_SNAPSHOT
    -> RUN_FINISHED
2.3 单一事实源改造：
    a) core/graph.py 的 planner_node/subtask_planner 补发
       {"type": "plan_ready", "plan": {...}} 进度事件（router_node 已有
       route_decided，不动）。
    b) web 层删除 event_stream 中所有预计算：删除对 AgentRouter、
       build_execution_plan 的 import 与调用；bigbox.routing/bigbox.plan 改为
       消费 route_decided/plan_ready 进度事件时发出。
    c) 删除 _text_chunks 函数及其调用；TEXT_MESSAGE_CONTENT 改由
       assistant_delta 驱动。
2.4 执行模型简化：event_stream 改为 async 生成器——直接
    await container.runtime.ainvoke(...) 配合 asyncio.Queue：
    progress_callback（经 core/observability contextvar 绑定）在图执行内部被
    同步调用，需要线程安全投递——用 loop.call_soon_threadsafe(queue.put_nowait, ev)
    封装成 make_async_progress_sink(loop, queue)。ainvoke 放在
    asyncio.create_task 中，生成器循环 queue.get() 直到收到哨兵；
    删除原 Thread(run_workflow) 与 queue.Queue 用法。
    /api/runs/{run_id}/stop 的取消机制（cancellation_event）保持兼容：
    仍传 threading.Event，core/cancellation.raise_if_cancelled 不变。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 3：web 拆包（纯结构重构，行为零变化）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
3.1 目标结构：
    web/
      app.py            # 只保留 create_app：装配 RuntimeContainer、include_router×5、
                        # 静态文件挂载、lifespan、auth 依赖注入（<150 行）
      runtime.py        # RuntimeContainer + _serialize_state + run 注册表/取消表
      auth.py           # v0.3 已有
      sse.py            # AG-UI 编码：make_async_progress_sink、事件构造函数
                        # （build_routing_event 等）、event_stream 生成器
      schemas.py        # 全部 Pydantic 请求模型（ChatRequest、MCPServerRequest 等整体搬迁）
      routes/
        __init__.py
        chat.py         # /api/chat、/api/ag-ui、/api/runs/{run_id}/stop、
                        # /api/runs/{run_id}/approvals/{approval_id}、/api/approvals、
                        # /api/history、/api/sessions/{thread_id}
        config.py       # /api/status、/api/usage、/api/model-config(GET/PUT)、
                        # /api/integration-config(GET/PUT)、/api/capabilities 全家、
                        # /api/projects、/api/projects/tree
        assets.py       # /api/attachments*、/api/transcribe、/api/knowledge-notes
        mobile.py       # /api/mobile-history、/api/mobile-projects、/api/mobile-project-tree
    技术手段：APIRouter + FastAPI dependency（Depends(get_container)），
    RuntimeContainer 经 app.state.container 注入；路由函数体逐段剪切粘贴，
    禁止顺手重写逻辑（重构与行为改动分开 commit）。
3.2 tests/test_web.py 的 import 路径与 create_app 调用适配为最小改动；
    所有既有断言不变。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 4：前端适配
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
4.1 app.js 的 SSE 消费本来就按事件类型分发，核对三点：
    a) TEXT_MESSAGE_CONTENT 高频小 delta 下渲染性能——加 requestAnimationFrame
       批量 flush 缓冲；
    b) bigbox.plan 事件此前在 run 早期到达、现在可能在 STEP 事件之后到达，
       核对 UI 不依赖旧顺序；
    c) 工具进行中状态与 token 流并行出现时的滚动行为。
4.2 打字机光标：TEXT_MESSAGE_START 显示闪烁光标，END 移除。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
测试
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
tests/test_streaming.py：
  - test_token_deltas_streamed：假模型 astream 产出 ["你","好","！"] 三个 chunk，
    TestClient 打 /api/ag-ui，断言收到 >=3 个 TEXT_MESSAGE_CONTENT 且拼接等于全文。
  - test_event_order_contract：按 2.2 的完整顺序断言事件序列。
  - test_routing_event_matches_graph_decision：monkeypatch LLMRouter 返回固定
    decision，断言 SSE 中 bigbox.routing payload 与 final state 的
    route_reason 一致（单一事实源回归）。
  - test_tool_progress_interleaved：带工具调用的运行中，bigbox.progress
    (tool_started/tool_finished) 出现在 TEXT_MESSAGE_START 之前。
  - test_stop_run_mid_stream：流中途打 /api/runs/{id}/stop，收到 RUN_ERROR
    或带取消标记的 RUN_FINISHED（沿用现有取消行为断言）。
  - test_non_streaming_provider_fallback：astream 抛异常时降级为单个大 delta。
tests/test_async_parity.py（见 1.3）。
既有 test_web.py / test_frontend_*.py 全绿（frontend 字符串断言若涉及
_text_chunks 相关代码需同步更新并说明）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
验收标准
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
A. 桌面端提问，首个字符出现延迟应接近模型 TTFT（不再是全文生成完才出现）；
   工具执行期间进度条与已流出的文本共存。
B. grep 确认 web/ 下不再 import core.router / core.autonomy（单一事实源达成）。
C. web/app.py < 150 行；routes/ 五个文件各 < 400 行。
D. python main.py --once 与 --web 与 --desktop 三模式手测通过。
E. pytest / ruff / compileall 全绿；README 的 AG-UI 小节更新事件顺序说明。
```

## 迭代 v0.6 —— 记忆与检索：Token 预算 + 工具结果压缩 + 滚动摘要 + 向量检索落地

```
你在 Bigbox-AI-Agent 上实施 v0.6 记忆检索迭代（前置：v0.5 已合入，BaseAgent 有
arun，graph 全 async）。先附带执行【项目约定】总纲。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
背景（已核实现状）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. context/engine.py：ContextEngine._render 按固定顺序渲染 7 层
   （task_state/foundational_memory/recent_messages/profile/long_term_memories/
   knowledge/tool_results），每层 json.dumps 后按【字符】预算
   max_characters=24000 装填，超限截断置 stats.truncated；ContextStats 在
   context/models.py。
2. core/agent.py：MAX_TOOL_MESSAGE_CHARACTERS=30000，超长工具结果头部截断后
   直接进消息历史；MAX_TOOL_ROUNDS=16，极端情况一次运行工具文本可达 16×30K 字符。
3. memory/memory.py：search_knowledge 是自研词法排序（中文 2-gram + 逆文档频率 +
   短语命中加权）；VectorMemory 只是 Protocol；qdrant-client 在 pyproject 的
   [infrastructure] extra 里从未使用；"值得记录"门控正则含个人化项。
4. context/session_store.py：每 thread 一个 JSON（merge_messages 按消息 id 去重），
   ContextEngine.record_turn 落盘；recent_message_limit=12 之外的旧消息在装配时
   直接丢弃，无摘要。
5. settings：context_max_characters / context_recent_messages /
   context_long_term_limit / context_knowledge_limit 已存在。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 1：Token 精算
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1.1 pyproject dependencies 增加 "tiktoken>=0.7"。
1.2 新建 context/tokens.py：
    def count_tokens(text: str) -> int
    实现：tiktoken.get_encoding("cl100k_base")（Qwen 无官方 tiktoken 表，
    cl100k 对中文的估计偏差可接受；编码器模块级 lru_cache 缓存）。
    def truncate_to_tokens(text: str, budget: int, marker: str = "…[截断]") -> str
    实现：按 token 解码回字符串，保证不切碎多字节。
1.3 settings 新增 context_max_tokens: int = Field(default=8000, ge=500, le=120000)。
    兼容策略：若用户 .env 显式设置了 CONTEXT_MAX_CHARACTERS 而未设
    CONTEXT_MAX_TOKENS，ContextEngine 以 max_characters//3 估算 token 预算
    （在 build_graph 组装处换算，不改 Settings 校验）。
1.4 context/engine.py：__init__ 增加 max_tokens 参数；_render 的预算循环把
    len(block) 全部换成 count_tokens(block)，remaining 以 token 计；
    ContextStats（context/models.py）增加字段 used_tokens: int 与
    layers_tokens: dict[str, int]，as_dict 同步输出；旧 used（字符）保留。
1.5 层内瘦身（在预算循环之前做）：recent_messages 每条 content 超过 400 token 时
    truncate_to_tokens(400)；knowledge 每条 excerpt 截 600 token；
    long_term_memories 每条 text 截 300 token。数值全部做成 ContextEngine
    构造参数（默认如上），便于测试。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 2：工具结果压缩 + 原文外置
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
2.1 新建 core/tool_output_store.py：
    class ToolOutputStore:
        def __init__(self, root: Path)  # settings.bigbox_memory_dir / "tool_outputs"
        def save(self, run_id: str, tool_name: str, content: str) -> str
            # 返回引用 id "{run_id}/{seq:03d}-{tool_name}.txt"，原子写
        def load(self, reference: str) -> str  # 路径穿越防护：resolve 后必须在 root 内
        def prune(self, keep_days: int = 7) -> int  # 启动时清理
2.2 core/agent.py：新增模块常量 TOOL_SUMMARY_TRIGGER_TOKENS = 2000。
    _execute_tool_call（v0.5 抽出的方法）产出的 tool_content 若
    count_tokens > TRIGGER：
    a) 原文 store.save(...) 得 reference；
    b) 在线模式：用当前模型做一次压缩调用（独立小 prompt："保留关键事实、数据、
       文件路径、错误信息，压缩到 500 token 以内"），usage 记账 kind="compressor"；
       失败或 local 模式降级为 truncate_to_tokens 头 1200 + 尾 400 拼接；
    c) 进消息历史的 ToolMessage 内容 =
       f"[工具原文 {n} tokens 已压缩，完整内容可用 read_tool_output 工具查看，
       reference={reference}]\n{summary}"；
    d) tool_trace 条目增加 "reference" 与 "original_tokens" 字段。
    MAX_TOOL_MESSAGE_CHARACTERS 兜底保留不删（双保险）。
2.3 新工具 read_tool_output(reference: str, offset_tokens: int = 0,
    limit_tokens: int = 2000) -> str：注册进 build_agent_tools（risk=read），
    实现调 ToolOutputStore.load + token 切片，让模型能翻页回查原文。
2.4 store 实例化在 build_graph，经 BaseAgent 新增字段 tool_output_store 注入。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 3：会话滚动摘要
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
3.1 context/session_store.py：session JSON 结构增加顶层
    "summary": {"text": str, "covers_message_ids": list[str], "updated_at": iso8601}
    load/save 向后兼容（旧文件无 summary 键时为 None）。
3.2 新建 context/summarizer.py：
    class SessionSummarizer:
        def __init__(self, model, store: SessionStore, usage, *,
                     trigger_excess: int = 8, target_tokens: int = 600)
        async def maybe_summarize(self, thread_id: str,
                                  recent_limit: int) -> None
    逻辑：消息总数 - recent_limit - len(covers_message_ids 中仍存在的) >=
    trigger_excess 时，把"旧摘要 + 新溢出的消息"送模型生成合并摘要
    （prompt 要求保留：用户长期目标、已作出的决定、未完成事项、关键文件/路径），
    写回 session。usage kind="summarizer"。model 为 None 时不做任何事。
3.3 触发点：AgentGraph.ainvoke 完成 record_turn 之后
    asyncio.create_task(summarizer.maybe_summarize(...))——后台执行不阻塞回复；
    应用关闭时 lifespan 里等待未完成任务（超时 5 秒放弃，参照
    mempalace_shutdown_timeout_seconds 的处理风格）。
3.4 context/engine.py 装配消费：ContextBundle 增加 session_summary 字段，
    _render 的 sections 在 recent_messages 之前插入
    ("历史对话摘要", "session_summary", bundle.session_summary)。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 4：向量检索落地（Qdrant 本地 embedded）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
4.1 pyproject：qdrant-client 从 [infrastructure] extra 移入主 dependencies
    （"qdrant-client>=1.9"）；settings 新增：
    vector_enabled: bool = True
    embedding_model: str = "text-embedding-v3"   # DashScope 兼容 embedding 模型名
    embedding_base_url: str | None = None        # 缺省复用 qwen_base_url
    embedding_dimensions: int = Field(default=1024, ge=64, le=4096)
4.2 新建 memory/embeddings.py：
    class EmbeddingClient:
        def embed(self, texts: list[str]) -> list[list[float]] | None
    用 openai 兼容 /embeddings 端点（openai.OpenAI(base_url=..., api_key=...)
    .embeddings.create，openai 包随 langchain-openai 已在环境中）；
    无 key / 请求失败返回 None。usage 记账 provider="qwen" kind="embedding"。
4.3 新建 memory/vector_store.py：
    class QdrantKnowledgeStore:  # 实现现有 VectorMemory Protocol（先读该 Protocol
                                 # 定义，方法名以它为准）
        def __init__(self, path: Path, embeddings: EmbeddingClient,
                     collection: str = "bigbox_knowledge",
                     dimensions: int = 1024)
        # QdrantClient(path=str(path)) 本地 embedded 模式，无需服务器
        def index_document(self, doc_id: str, title: str, content: str) -> bool
            # 分块：按标题/空行切 512 token 块，overlap 64；点 id 用
            # sha1(doc_id + chunk_index)；payload {doc_id,title,chunk,order}
        def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]
            # 返回 [{"source","excerpt","score"}]；embed 失败返回 []
4.4 memory/memory.py 混合检索：
    MemoryManager.__init__ 增加可选参数 vector_store；
    add_knowledge 落盘后同步调 vector_store.index_document（失败只 log 不抛）；
    search_knowledge 改为：
      lexical = 现有词法排序结果
      semantic = vector_store.search(query) if vector_store else []
      合并用 RRF：score(d) = Σ 1/(60 + rank_i(d))，按 doc 源去重取块最高分，
      返回结构与现有一致（不破坏 ContextEngine 的消费）。
    新增 reindex_knowledge() -> dict：全量重建（启动时若 collection 为空且
    knowledge/ 有文件则后台触发一次）。
4.5 build_graph 装配：vector_enabled 且在线才构造 QdrantKnowledgeStore，
    路径 settings.bigbox_memory_dir / "qdrant"；该目录加入 FileTool 保护名单
    与 .gitignore。web GET /api/status 的 memory 段增加
    "vector": {"enabled": bool, "points": int}。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 5：记忆门控配置化
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
5.1 memory/memory.py 中"值得记录"门控的正则表迁出为
    memory/data/gating_rules.json：
    {"skip_patterns": [...], "min_combined_chars": 60, "ephemeral_patterns": [...]}
    首次运行不存在时用内置默认写出该文件；加载失败回退内置默认。
    代码里只保留通用兜底规则，删除一切个人化残留（grep 确认）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
测试
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
tests/test_token_budget.py：
  - test_budget_counted_in_tokens（构造超预算层，断言 stats.used_tokens<=budget
    且 truncated）
  - test_layer_priority_preserved（预算紧张时 task_state 存活、tool_results 先丢）
  - test_char_setting_backward_compat（只设 CONTEXT_MAX_CHARACTERS 时换算生效）
  - test_per_item_trimming（单条 800 token 消息被截到 400）
tests/test_tool_output_compression.py：
  - test_long_output_stored_and_summarized（假模型压缩返回固定摘要；断言
    ToolMessage 含 reference、store 文件存在、trace 有 original_tokens）
  - test_local_mode_head_tail_fallback
  - test_read_tool_output_pagination 与 test_read_tool_output_path_traversal_blocked
    （reference="../../.env" 必须拒绝）
tests/test_session_summary.py：
  - test_summary_triggered_after_excess（塞 25 条消息，断言 summary 生成且
    covers_message_ids 正确）
  - test_summary_layer_rendered_before_recent
  - test_local_mode_no_summary
tests/test_vector_store.py（qdrant embedded 真跑，embedding 用假客户端返回
固定向量）：
  - test_index_and_search_roundtrip
  - test_rrf_merges_lexical_and_semantic（构造词法命中 A、语义命中 B，断言两者都在）
  - test_embed_failure_degrades_to_lexical_only
tests/test_memory.py 增补 gating_rules.json 加载/回退用例。
回归重点：test_context_engine.py 现有断言基于字符统计的要最小化修改并逐条说明。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
验收标准
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
A. 让 Agent read_web_page 一个长网页，消息历史里是压缩摘要 + reference，
   追问细节时它会调 read_tool_output 回查。
B. 30+ 轮长会话后，context_stats 显示 session_summary 层命中且总 token 未超预算。
C. memory/knowledge 放入 10 个 md 后，语义近义词查询（不含字面关键词）能命中。
D. 断网时以上全部优雅降级，无异常泄漏到用户回复。
E. pytest / ruff / compileall 全绿；README 更新 Context Engine 小节与
   新环境变量（context_max_tokens、vector_enabled、embedding_*）。
```

## 迭代 v0.7 —— MCP 真接入 + CI + 发布工程化 + 旧原型退役

```
你在 Bigbox-AI-Agent 上实施 v0.7 生态与工程化迭代（前置：v0.3~v0.6 已合入）。
先附带执行【项目约定】总纲。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
背景（已核实现状）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. capabilities/manager.py：MCP 只有 CRUD + test_mcp_server 探活
   （stdio: shutil.which 查命令；http/sse: urllib GET 探活），server 记录结构为
   {id,name,transport("stdio"|"http"|"sse"),command,args,url,environment,enabled}，
   持久化在 %APPDATA%/Bigbox-AI-Agent/config/capabilities.json。
   没有任何 MCP client 会话代码，登记的 server 从未变成 Agent 工具。
2. 无 .github/，无 CI；pyproject [dev] 只有 pytest+ruff；ruff 只配 line-length=100；
   无 mypy、无 coverage。
3. 发布靠手工 PyInstaller（Bigbox-AI-Agent.spec），根目录大量 build-*/dist-*
   快照目录当版本管理（已被 .gitignore 忽略）。
4. src/bigbox_agent 是 v0.0 旧原型，pyproject 的 [project.scripts]
   bigbox-agent 入口仍指向它，与现主架构双轨并存。
5. 工具注册链：tools/defaults.py 的 build_agent_tools/build_workspace_tools 在
   core/graph.py 的 build_graph 里被调用一次（进程生命周期内静态）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 1：MCP Bridge
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1.1 pyproject dependencies 增加 "mcp>=1.2"（官方 modelcontextprotocol python-sdk）。
1.2 新建 tools/mcp_bridge.py，核心设计（必须处理 sync/async 边界）：
    class MCPServerHandle:
        """One connected MCP server with its discovered tools."""
        server_id / name / transport / tools: list[BaseTool] / error: str | None
    class MCPBridge:
        def __init__(self, capability_manager: CapabilityManager,
                     *, connect_timeout: float = 10.0)
        def start(self) -> list[MCPServerHandle]
            # 读 snapshot() 中 enabled 的 servers；为 MCP 会话开一个专属后台线程 +
            # 事件循环（asyncio.new_event_loop + run_forever in daemon Thread），
            # 所有 MCP async 调用经 asyncio.run_coroutine_threadsafe 提交——
            # 这样 BaseTool 的同步 func 可以阻塞等待结果，与现有 to_thread 工具
            # 执行模型兼容。
            # stdio: mcp.client.stdio.stdio_client(StdioServerParameters(
            #   command=server["command"], args=server["args"],
            #   env={**安全环境, **server["environment"]}))
            # http("http"|"sse"): mcp.client.streamable_http / sse_client(url)
            # 每个 server: session.initialize() -> session.list_tools()
            # 单个 server 失败：记录 handle.error，绝不阻塞启动（连接放
            #   ThreadPoolExecutor 并行，整体 start 超时 connect_timeout×2）。
        def shutdown(self) -> None   # 关闭全部 session 与事件循环，幂等
        def build_tools(self) -> list[BaseTool]
    工具包装规则：
      名称 = f"mcp__{server_name_slug}__{tool.name}"（slug: 小写+非字母数字转下划线，
        总长限 64；与现有工具重名时加序号后缀）
      description = MCP tool description 前 800 字符 + f"（来自 MCP: {server_name}）"
      args schema：用 StructuredTool.from_function + 依据 tool.inputSchema 动态
        构造 pydantic 模型（jsonschema 的 type/properties/required 子集映射：
        string/number/integer/boolean/array/object -> 对应 Python 类型，
        未知类型回退 Any）；无 schema 时接受单参数 payload: dict。
      返回值：CallToolResult 的 content 里 TextContent 拼接为 str；
        isError=True 时返回 f"MCP tool error: {text}"（不抛异常，让模型自纠错）。
      风险标注：统一 set_tool_risk(ToolRisk(level="execute",
        summary=f"MCP 外部工具 {name}", requires_approval=False))；
      settings 新增 mcp_require_approval: bool = False，True 时全部 MCP 工具
        requires_approval=True 走 v0.3 审批门。
1.3 装配：core/graph.py build_graph 中构造 MCPBridge 并 start()，
    build_tools() 结果并入 work_agent 的工具列表（仅 Work Agent，不给
    knowledge/creative）；AgentGraph 持有 bridge 引用；web/runtime.py 的
    RuntimeContainer.reset()/shutdown() 调 bridge.shutdown()（防止热重建泄漏
    子进程）。settings 新增 enable_mcp_tools: bool = True。
1.4 API 增强：web/routes/config.py
    GET /api/capabilities 的每个 mcp server 对象增加
    "connected": bool, "tool_count": int, "tools": [{"name","description"}],
    "error": str|None（数据来自 container.runtime 上的 bridge 句柄）。
    POST /api/capabilities/mcp/{id}/test 升级：探活成功后再尝试真实
    initialize+list_tools（5 秒超时），message 返回 "发现 N 个工具"。
1.5 前端：能力中心 MCP 卡片显示连接状态徽章与工具清单折叠列表。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 2：CI
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
2.1 pyproject [project.optional-dependencies].dev 增加
    "pytest-cov>=5.0", "mypy>=1.10"。
2.2 ruff 配置升级（pyproject [tool.ruff]）：
    [tool.ruff.lint] select = ["E","F","I","UP","B","SIM"]
    修复全部新报错（预计主要是 I 导入排序与 SIM 简化）；
    确实不该改的加行级 noqa 并附原因。
2.3 mypy 基线（pyproject [tool.mypy]）：
    python_version = "3.11", ignore_missing_imports = true,
    files = ["core", "context", "config", "usage"]  # 先四个包
    修复这四个包的全部类型错误。
2.4 新建 .github/workflows/ci.yml：
    on: push(main) + pull_request
    jobs.test: strategy.matrix {os: [windows-latest, ubuntu-latest],
                                python: ["3.11","3.12"]}
    steps: checkout -> setup-python(cache pip) ->
      pip install -e ".[dev]" ->
      python -m ruff check . ->
      python -m mypy ->
      python -m pytest -q --cov=core --cov=context --cov=tools --cov=memory
        --cov=web --cov-fail-under=60
    注意：先在本地跑一遍 ubuntu 兼容性排雷——测试里凡是依赖 Windows 路径
    （APPDATA、Desktop）的地方用 tmp_path + monkeypatch.setenv 隔离；
    发现纯 Windows 专属测试（如 desktop 单实例）加
    @pytest.mark.skipif(sys.platform != "win32")。
2.5 README 加 CI 徽章位（占位 URL，用户 push 后自行替换 owner/repo）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 3：发布工程化
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
3.1 新建 scripts/build_release.py：
    - 读 pyproject [project].version（用 tomllib）；
    - 校验 git 工作树干净（git status --porcelain 非空则报错退出，
      --allow-dirty 旗标可跳过）；
    - 跑 pytest -q 与 ruff（--skip-checks 可跳过）；
    - 调 PyInstaller：python -m PyInstaller Bigbox-AI-Agent.spec
      --distpath release/{version}/dist --workpath release/{version}/build -y；
    - 产物清单写 release/{version}/MANIFEST.json（文件名、大小、sha256、
      构建时间、git commit hash）；
    - 末尾打印 "next: git tag v{version} && git push --tags"。
3.2 config/settings.py 的 app_version 改为从 pyproject 单源读取（新建
    config/version.py：importlib.metadata.version 优先，开发态回退 tomllib 读
    pyproject），消除双处版本号。
3.3 README 新增"发布流程"小节（5 步以内），并注明：根目录历史 build-*/dist-*
    目录已废弃、可手动删除——但你本次不删除任何该类目录。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Phase 4：旧原型退役
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
4.1 先 grep 全库确认引用面：src.bigbox_agent / bigbox_agent 的 import 与
    pyproject scripts 入口、README 提及。
4.2 git mv src/bigbox_agent archive/bigbox_agent_v0（保留历史）；
    pyproject 删除 [project.scripts] 中 bigbox-agent 入口与相应 packages 配置；
    README 删除"src/bigbox_agent 是首轮原型保留的兼容核心"一句，改为一行
    "历史原型见 archive/"。
4.3 若 tests/ 有引用旧原型的用例，随迁到 archive/ 下并从 pytest 收集范围排除
    （pyproject [tool.pytest.ini_options] testpaths = ["tests"]，确认 archive
    不被收集）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
测试
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
tests/test_mcp_bridge.py（用 mcp SDK 官方 FastMCP 在测试内起一个真 stdio
echo server：写一个 tests/fixtures/mcp_echo_server.py，注册工具
echo(text: str) -> str 与 add(a: int, b: int) -> int，bridge 以
command=sys.executable args=[该文件] 连接）：
  - test_stdio_server_tools_discovered（发现 2 个工具，命名
    mcp__echo__echo / mcp__echo__add）
  - test_tool_invocation_roundtrip（echo("hi") == "hi"；add(2,3) 返回含 "5"）
  - test_schema_mapped_types（add 的 args schema a/b 是 int）
  - test_server_connect_failure_isolated（command="不存在的命令" 的 server
    error 非空且其他 server 工具正常）
  - test_bridge_shutdown_idempotent
  - test_mcp_require_approval_flag（True 时工具 requires_approval）
  - test_name_slug_and_collision（中文 server 名 slug 化、重名加后缀）
tests/test_release_script.py：
  - test_version_single_source（config/version.py 与 pyproject 一致）
  - test_dirty_tree_blocks_build（monkeypatch git 输出）
tests/test_capabilities.py 增补 connected/tool_count 序列化用例（bridge 用假句柄）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
验收标准
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
A. 在能力中心登记一个真实 MCP server（如 stdio 的 mcp-server-fetch 或任一
   FastMCP 脚本），重启后 Work Agent 对话中能实际调用其工具并在 bigbox.progress
   中看到 mcp__ 前缀工具事件。
B. 本地完整模拟 CI：
   python -m ruff check . ; python -m mypy ;
   python -m pytest -q --cov=core --cov=context --cov=tools --cov=memory --cov=web --cov-fail-under=60
   全绿，且 ci.yml 内容与本地命令一致。
C. python scripts/build_release.py 产出 release/{version}/ 与 MANIFEST.json。
D. grep 全库无 src.bigbox_agent 残留引用；python main.py 三模式手测正常。
E. README 更新：MCP 接入说明（登记->连接->工具命名规则->审批开关）、CI、发布流程。
```

---

# 第五部分：执行纪律与远期路线

## 5.1 执行纪律

1. **顺序执行，不可跳跃**：v0.4 依赖 v0.3 的 contextvar 改造与审批门；v0.5 依赖 v0.4
   的事件与结构化基础设施；v0.6 依赖 v0.5 的 `arun` 与 async graph；v0.7 依赖 v0.3
   的审批门与 v0.5 的 runtime/routes 拆分。
2. **每次只喂一个迭代提示词**，前面拼上第三部分总纲；迭代内部按 Phase 顺序做，
   每个 Phase 一个 commit，方便回滚单个 Phase。
3. **验收标准 A 项（人工手测）不要省**：自动化测试全是假模型，只有手测能暴露真实
   provider 的流式 / 结构化输出兼容问题（尤其 qwen3.8-max-preview 强制思考模式与
   `with_structured_output` 的组合，v0.4 Phase 1.1 已预留逃生设计）。
4. **提示词与代码实况冲突时以代码为准**：例如 `VectorMemory` Protocol 的具体方法名、
   FileTool 保护名单所在位置等，提示词内已注明"先读现有定义"。
5. **每迭代结束更新 README** 的对应小节与环境变量表，保持文档与实现同步。

## 5.2 远期路线（v0.8+，暂不写提示词）

- 子任务并行执行（LangGraph Send API / 并行分支）
- 多模型分工：路由与验证用小模型，执行用大模型（降本增速）
- Linux / macOS 移植（去 Win32 依赖、路径抽象）
- mobile relay 安全审计（信封加密方案第三方评审）
- Agent 间共享工作产物（artifact store）与跨会话任务队列
- 评测集：固化 30~50 条真实使用请求做回归评测（路由准确率、任务完成率、token 成本）

## 5.3 一句话总结

这个项目的短板不在"功能多少"，而在**智能决策被规则冒充、自主性没有安全兜底、
长任务不可持久**三件事上。五个迭代按"先可信（v0.3）、再聪明（v0.4）、再流畅（v0.5）、
再博闻（v0.6）、再开放（v0.7）"的顺序，把它推到全球成熟 Agent 的水位。
