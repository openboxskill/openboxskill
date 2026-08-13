# Kimi 执行续跑检查点

更新时间：2026-08-13

## 当前执行编号

全部 11 项任务已执行完毕。最终全量回归：1084 passed, 2 warnings（第三方弃用，非阻断）。最终报告 docs/plans/2026-08-13-final-parity-audit.md。

## 终态

- 01–10 显式要求全部 proven；11 审计发现的 2 项 contradicted + 1 项 missing 已修复并复测。
- 待用户授权/外部资源项目（明确保留为未完成，未计入 100%）：
  1. Windows 实机 schtasks 注册/唤醒/删除闭环（01/06）；
  2. 真实 GitHub 仓库获批写入抽查（07）；
  3. 真实浏览器驱动下载与内置驱动工具注册进 Work Agent（10）；
  4. 加密远程审计/策略连接器（04/09，当前本地文件传输 + Protocol）；
  5. 增强项：04 live gate project selector 穿线、07 rebase replay、08 单波次依赖接力；
  6. 0.8.16 发布构建（build_release.py 要求 clean worktree，需用户提交后执行）；
  7. release/Bigbox-AI-Agent-0.8.2/ 含隐私笔记的旧发布包处理（删除或重打包需用户决定）。

## 11 审计修复摘要

- 版本统一 0.8.16：pyproject.toml、release-assets/首次启动说明.txt、tests/test_project_metadata.py（static cache bust 已是 0.8.16）。
- Bigbox-AI-Agent.spec：memory\knowledge 整目录打包改为 _knowledge_datas() 逐文件过滤，_PRIVATE_NOTE 正则（^\d{8}T\d{12,14}Z-）排除 6 条私人运行时笔记；tests/test_release_build.py 新增契约测试锁定。
- tests/test_guidance_sync.py：新增 test_imports_and_receipts_survive_service_restart（重启恢复 pending/import 幂等/收据持久）。
- .env.example：QWEN_REASONING_EFFORT 改 medium 并注释可选值。
- 复测：test_release_build 7、test_guidance_sync 14、test_project_metadata、test_web_structure 全过。

## 10 完成摘要

- core/interaction_drivers.py（新建）：4 驱动方案比较持久化（默认系统浏览器 CDP 附加）；DriverInstallManager 状态机 not_installed/installing/installed/failed/drifted：SHA-256+manifest 校验、防穿越解包、staging 原子交换、失败回滚、漂移复验、卸载清锁；computer_use_status() Windows+已装门控与提示文案。
- core/interaction_sessions.py（新建）：opaque 会话（无 Cookie/正文/截图列）；resume_session 四重校验后签发全新 run_id 并清空旧证据（沿用 agent.py:605 闸门）；close/clear 失败可重试。
- web/routes/interaction_drivers.py（新建 11 端点，安装 confirm=true+来源根限定）；config/settings.py +interaction_driver_package_root；EXPECTED_API_ROUTES +11；前端驱动面板。
- 测试：test_interaction_drivers.py 19 passed；组合 29 passed；ruff/node 全过。
- 已知缺口（已写入矩阵下一验收点）：真实驱动下载需授权未做；内置驱动工具尚未注册进 Work Agent（resume 只签发新 run 上下文）。

## 09 完成摘要

- capabilities/org_plugin_policy.py（新建）：plugin_policy payload（publisher 白名单/插件允许禁止 required/source/pin/组件类型/禁用命令 Hook/debugger/超时并发 cap/audit_expired）；merge_plugin_policies 只收紧；plugin_org_decision；移动投影。
- capabilities/org_policy.py：parse_envelope 解析签名字节内 plugin_policy；过期/撤销保留最后验证负载但 new_trust_blocked。
- capabilities/plugins.py：set_org_policy_provider；set_trusted/set_enabled 组织闸；deny 时 effective_enabled=False。
- capabilities/hooks.py：disable_command_hooks/组件类型/set_state 组织闸；debugger 组织禁用即拒（含旧 token）；超时/并发按 org cap 收紧。
- capabilities/org_audit.py（新建）：硬白名单采集（越名单 RuntimeError）、SQLite outbox 幂等/双上限/崩溃恢复、传输失败不阻断、audit_expired 两行为、LocalFileAuditTransport + Protocol。
- web：GET /api/org-policy/plugins、POST /api/org-policy/audit/sync（只读/同步，无编辑）；前端组织区块追加锁定与审计计数。
- 测试：+32（test_org_plugin_policy.py 23、test_org_audit.py 9）；组合 97/40/34/7 passed；ruff 0 warning。

## 08 完成摘要

- core/subagents.py：subagent_tasks 表（thread+logical 唯一、uuid5 稳定跨轮）；create_task（DFS 拒环、跨父 PermissionError、幂等复用重指 parent_run）；_refresh_thread（ready/blocked_by）；claim_task 原子唯一 + lease；recover_expired_leases；complete_task（lease 持有者、幂等）；cancel_task 传播不误杀；revise_task（revision+下游失效+evidence_log）；import_handoff_tasks/resume_imported_tasks/discard_pending_tasks；timeline/timeline_mobile 白名单；get_task_by_logical。
- core/subagent_handoff.py（新建）：DAG 白名单载荷嵌 Goal 接力包，canonical 哈希、确定性 transfer_id、环检测，结构上无法携带审批/checkpoint/路径。
- core/graph.py：波次启动点门控（complete 复用结果/非 ready 不启动发 subtask_waiting/ready 经 claim 执行），三终态出口 settle_dag 回写；无 DAG 记录零变化。
- web/routes/subagents.py：+DAG/timeline/handoff/resume 4+1 端点（resume 需 confirm=true，幂等）；EXPECTED_API_ROUTES 同步；前端 DAG/时间线面板 + 确认恢复按钮。
- 测试：test_subagent_dag.py 12 passed；组合回归 21+65 passed；ruff/node 全过。
- 已知取舍：单波次内 A→B 不当波接力（跨轮已覆盖）；动态 spawn 不自动建 DAG 节点。

## 07 完成摘要

- core/worktrees.py：_public_check +provider/provider_basis/updated_at（Actions vs 第三方 vs status context）；pull_request_stack_conflict_preview（隔离 refs fetch、merge-tree 权威判定、分层预览零写入）；open_pull_request_conflict_workspace（conflict- 副本 diff3 物化冲突块，用户工作树零接触）；resolve_pull_request_conflict（验证链：无未合并项→标记清零→验证命令→status 干净→lineage→远端未漂移→显式审批非强推推送+回读，上层刷新 blocked 传播，动作账本无正文）；pull_request_check_recovery（Actions 指向锁定重跑；第三方 rerun_available:false + 来源明确指引）。
- web/routes/worktree_conflicts.py（新 4 端点）；app.py 压 1 行挂 router（149）；EXPECTED_API_ROUTES +4；前端冲突预览/检查指引/冲突副本区块。
- 测试：test_worktree_conflicts.py 12 passed；组合 98 passed；本地 bare remote 模拟，未打真实 GitHub。
- 已知取舍：冲突解决只支持 merge 语义（rebase replay 未实现）；UI 不内嵌编辑器。

## 06 完成摘要

- core/goals.py：新增节奏列（interval/quiet_hours/max_consecutive/max_daily/pause_conditions/daily 计数，走 ALTER 迁移惯例）；_apply_quiet_hours 本地时区跨午夜顺延；set_cadence（_UNSET 哨兵、revision、运行中下一轮生效）；record_audit 目标 interval 覆盖全局、consecutive 上限 blocked、daily 上限顺延次日、on_blocked/on_error 自动暂停、同一 blocked 证据指数退避（≤3600s）；next_continuation_at()；set_schedule_observer 锁外 best-effort 回调。
- core/automation_wake.py：earliest_wake_at(*candidates) 纯函数。
- web/runtime.py：容器 earliest_wake_at 合并 Automation+Goal；reconcile_wake 失败只告警；GoalStore observer 按 generation 接线；AutomationScheduler.schedule_changed 也走合并时间。
- web/routes：automations.py reconcile 与 PUT wake 用合并时间；goals.py 创建/PATCH configure 接受节奏字段（无新路由）。
- main.py：worker 在 run_due 后追加一次 goal_continuation_worker.run_due()（有界、lease claim、非轮询、auto_deny 不变）。
- web/static/app.js：GOAL_SYNC_KINDS 七类事件（goal_id+revision+sequence）、乱序丢弃、接收端从服务端持久 goal 重建、隐藏窗口轮询兜底终态。
- 测试：+25（test_goal_cadence.py 14、worker claim Goal、API 全链路、前端契约 6）；定向 86+41 passed；test_web.py -k goal/wake 10 passed；test_web.py 完整 120 passed。
- 修复真实回归：_schedule_next_iso 0.1s 下限破坏 initial_delay=0 立即到期语义，已改回。
- 设计取舍：record_audit continue 路径不触发 schtasks 重算（进程内 2s worker 覆盖，避免子进程轰炸），终态/路由 observer 兜底。

## 05 完成摘要

- memory/mempalace_bridge.py：新增 capabilities（后端 delete 探测，三态）与 erase（按 source_file 收集 drawer id、collection.delete 物理删除、not_found 幂等、ids_digest）。
- memory/mempalace.py：capabilities() 缓存；enqueue_erasure() 幂等键 erase-<sha256(memory_id)[:20]>；drain_erasure() pending→processing→completed/failed、崩溃恢复、上限 5 次、unsupported 终态；值无关收据；reingest()/cancel_erasure()；ProjectIdentityStore 注入。
- memory/memory.py：forget 同步屏蔽 + 异步 erase；restore 门禁（在途取消/已擦除必须 reingest 验证，否则 MemoryRestoreError sidecar_erased_unrecoverable）；sidecar_erasure 四态+字段；project_memory_scope 用 portable key（git_<sha256>）写新 scope、path_project_id alias 兼容旧读；外部映射必须显式绑定。
- core/project_identities.py：+portable_key_for()/list_identities()。
- web：restore 409 结构化错误；app.js 四态徽标与文案。无新路由。
- 测试：test_memory_erasure.py 17 项；组合 73 passed；实机侧车只读探测 supported；临时 palace erase 往返（删除→搜索空→再删 not_found）。
- 说明：历史归档（无 memory_id metadata）只能报 not_found 按幂等完成；同 portable key 本机项目视为同一身份。

## 04 完成摘要

- capabilities/org_policy.py（新建，09 复用层）：Ed25519 签名封套、OrgPolicyStore（org_keys/org_policies/org_events SQLite）、单调 revision、有效期、host/project selector、撤销；坏包（unknown_signer/bad_signature/expired/revision_regressed 等）拒绝留收据不覆盖好包；layers() 重评损坏/过期/撤销/selector 不匹配；LocalFileTransport + Protocol 预留。
- capabilities/org_approvals.py（新建）：请求只存哈希+脱敏预览+nonce+过期；响应策略内审批人私钥验签、nonce 原子消费；authorize 执行时重算参数哈希绑定 run/tool_call；recover() 重启恢复；offline_behavior()；mobile_projection() 四字段白名单；OrgApprovalGate.escalate() 仅在 broker denied/timeout 且 scope 内升级，服务异常按离线语义绝不默认放行。
- 合并：capabilities/manager.py effective_permission_policy 用户→managed→org deny 优先只收紧；task_permissions.py 组织 fail-closed 阻断高风险路径、只读不受影响。
- live 链路：core/safety/approval.py broker 可选 org_gate 挂载点；core/agent.py _request_approval_async 升级（auto_deny 模式显式排除）；core/graph.py 装配注入。
- Web/移动：web/routes/org_policy.py 7 端点只读 + 导入/刷新/密钥管理；无编辑端点；前端只读组织策略卡片；mobile org_approval_list_request 白名单投影。
- 测试：test_org_policy.py + test_org_approvals.py 25 passed；test_org_approval_live.py 8 passed；组合 87/82/48/18/64 passed；test_web_structure 更新后通过。
- 已知缺口（留给 11 审计决策）：组织审批 live gate 的 project 级 selector 未穿线（host 级生效，合并层已支持 project）；加密远程连接器仅 Protocol；组织审批签署在组织侧带外完成，Web 无审批操作界面。

## 03 完成摘要

- core/guidance_sync.py（新建）：包格式 v1（portable identity、相对路径、base/local/remote 哈希、受限正文、canonical JSON 完整性哈希，无绝对路径/权限/审批）；GuidanceSyncService（guidance_sync.sqlite）：显式版本导出、幂等导入（transfer_id）、未绑定/多 checkout fail closed、快进/三方冲突块/no_common_base 判定、提交前基线重验 + 完整编辑器链写入、历史版本 + 值无关收据、显式丢弃。
- web/routes/guidance_sync.py（新建 6 端点）：commit 复用 Build 模式 + 任务锁 + 双权限 Guard；web/schemas.py +4 模型；AppServices/app.py 接线。
- 移动端：views.py sanitize_guidance_sync_response 白名单；bigbox_adapter.py +6 消息类型（未暴露手机端导出，保留桌面 Web 发起）。
- 真实 bug 修复：编辑器 expected_sha256 用原始字节、同步层哈希用规范化文本，prepare_commit 分别计算。
- 测试：tests/test_guidance_sync.py 13 passed；组合 47 passed；test_web guidance/binding/profile 9 passed；ruff 全过。

## 02 完成摘要

- usage/manager.py：record 新增 policy/task_type/context_bucket/fallback/outcome（脱敏截断、旧格式兼容）；超 max_bytes（默认 8MB，usage_log_max_bytes 可配）轮转，先合并总计到 usage_totals.json 快照再保留一个备份，summary()=快照+当前文件不丢总计。
- usage/aggregation.py（新建）：24h/7d/30d 窗口、P50/P95、失败/fallback 率、verifier retry/incomplete 率、goal 审计 continue 率，按 policy/task_type/tier/桶分组，损坏行跳过。
- usage/suggestions.py（新建）：7d 模型调用 <30 返回 unavailable；四条预览规则（routing_mode/long_context_ratio），含窗口/样本量/依据/影响/保护声明，auto_apply=false。
- 调用点贯通：core/agent.py、core/execution/final_response.py、context/summarizer.py、core/structured.py（usage_outcome 回调）、verifier.py、goal_audit.py；core/graph.py 的 model_selection dict 补 task_type/context_truncated。
- API/UI：GET /api/usage/stats、/api/usage/suggestions；ModelConfigRequest 增加 long_context_ratio(0.1-1.0)；UI 三窗口分布 + 建议卡片 + 显式应用（先读后写、失败显示回滚错误）；静态版本 bump 0.8.16。
- 测试：新增 tests/test_usage_stats.py、tests/test_usage_api.py 等 26 个用例；定向+组合 88 passed；test_graph+test_async_parity 36 passed；全量 pytest 后台运行中（bash-wkqc6hzq）。
- 审计差异记录：ModelSelection 实际不含 task_type 字段（task_type 是 select() 入参），已在 graph.py 构建 dict 处补齐。

## 01 完成摘要（已封板）

- 系统任务 XML 只含固定 worker 命令/工作目录/最早到期时间，无 prompt/Automation ID/项目路径/密钥（tests/test_automation_wake.py::test_source_registration_contains_no_automation_or_project_payload）。
- WakeToRun/StartWhenAvailable/IgnoreNew/LeastPrivilege/允许电池；注册后读回 XML 校验命令、参数、WakeToRun、Enabled；漂移显示 drifted 而非 enabled（test_drifted_task_is_not_reported_as_enabled）。
- 无到期任务仅 LogonTrigger，无周期唤醒（test_enabled_task_without_due_work_uses_logon_only）。
- 注册失败报错且临时 XML 清理（test_registration_failure_is_reported_and_temp_xml_is_removed）；删除幂等（test_delete_is_idempotent_when_task_does_not_exist）。
- 创建/暂停/恢复/编辑/删除触发按最早 next_run_at 重算（tests/test_web.py::test_automation_changes_reconcile_os_wake_with_earliest_time）。
- Scheduler finally 在运行后刷新；刷新失败不改写 run outcome（tests/test_automations.py::test_scheduler_wake_refresh_failure_does_not_change_successful_run；tests/test_web.py::test_automation_wake_refresh_failure_still_saves_automation）。
- 自动刷新失败记录安全诊断并经 API/UI 显示最近刷新错误（test_reconcile_failure_is_recorded_without_raising、test_reconcile_success_clears_recorded_error、test_reconcile_does_not_touch_unregistered；web/static/app.js renderAutomationWake）。
- worker 桌面在线静默退出、互斥获得后才运行（tests/test_main.py::test_automation_worker_exits_silently_when_desktop_holds_mutex、test_automation_worker_runs_when_mutex_acquired）；background_workers=False、只 run_due 一次后关闭（test_automation_worker_starts_no_polling_workers_and_shuts_down）。

## 已修改的关键文件

- core/automation_wake.py：新增 last_refresh_error 状态字段；reconcile 自动刷新失败改为记录诊断不抛出；显式 set_enabled 成功清除错误。
- web/routes/automations.py：reconcile_wake 改为捕获所有异常（刷新失败不得回滚已保存 Automation）。
- web/static/app.js：renderAutomationWake 显示“最近自动刷新失败”。
- tests/test_automation_wake.py：+3 个 reconcile 测试，更新 unsupported 状态断言。
- tests/test_web.py：+2 个路由级重算/失败隔离测试。
- tests/test_main.py：+2 个 worker 互斥测试。
- docs/CODEX_PARITY_MATRIX.md：自动任务行补充 OS 唤醒证据，下一验收点改为授权实机闭环。

## 最近实际运行的测试

- `python -m pytest tests/test_automation_wake.py tests/test_main.py tests/test_automations.py tests/test_web.py -q` → 157 passed。
- 全量 `python -m pytest -q` 后台运行中（任务 bash-r1ti9yg2），结果待确认。

## 尚未完成或只有弱证据的要求

- 任务 01：Windows 实机注册/到期唤醒/删除闭环 —— 需要用户明确授权后才能执行真实 schtasks 写入。
- 任务 02–11：未开始。

## 当前错误

无未解决错误。

## 下一条最具体的命令或代码入口

1. 确认后台全量 pytest（bash-r1ti9yg2）结果。
2. 开始任务 02：审计 usage/manager.py 的 record 字段缺口（policy/task_type/context bucket/fallback），设计聚合层 usage/aggregation（新模块）。

## 不得破坏的现有边界

- 工作树大量未提交修改属于用户/前序 Agent，不得 reset/checkout/clean/覆盖。
- 唤醒刷新失败不得改写 Automation run outcome；不得周期轮询唤醒；不得每 Automation 注册一个系统任务；不得要求管理员权限。
- 未授权不得注册/删除真实 Windows 系统任务、不得 commit/push。

## 是否等待用户授权

是：任务 01 的实机闭环需要授权执行真实 schtasks 创建/运行/删除（目标：当前用户任务的 "Bigbox AI Agent Automation Wake"；影响：创建并随后删除一个 per-user 计划任务；恢复：set_enabled(False) 幂等删除）。其余任务继续自主推进，不等该授权。


---

## 终态更新（2026-08-13，覆盖上文中间态）

02–11 全部完成，最终审计见 `docs/plans/2026-08-13-final-parity-audit.md`。本轮（用户"继续"授权后）增量：

- 01/06 实机闭环已过：schtasks `Bigbox AI Agent Automation Wake` 注册 → XML 读回校验 → 手动触发（调度器成功启动 worker，手动终止 0x41306）→ 幂等删除。发现并已修复真实缺陷：schtasks 导出省略 schema 默认值 `Settings/Enabled` 致 status 误判 drifted（`core/automation_wake.py` 缺省改 true + 回归测试 `test_exported_xml_without_settings_enabled_is_still_enabled`）。
- 04 增强：`OrgApprovalGate` 新增 `project_key_resolver`（resolver 异常 fail closed），`core/graph.py` 按 `CapabilityManager._active_project_key(permission_workspace)` 实时穿线；测试 `test_project_selector_engages_only_for_matching_project`。
- 07 增强：`open_pull_request_conflict_workspace` / `resolve_pull_request_conflict` 新增 `method="merge"|"rebase"`，rebase replay 走 `_verify_rebase_replay` fail-closed 验证（线性单父链根于精确 base OID、文件范围限于 reviewed head 变更、非冲突文件与 merge-tree 权威树逐字节一致、force-with-lease 钉住已验证远端 OID）；REST `method` 参数已开放。`tests/test_worktree_conflicts.py` 12→18 项。
- 08 增强：`core/graph.py` 波次循环按 `dag_waiting` 每轮只 gather 非等待节点，A 完成后同波次填补已释放槽位接力 B（不突破 `subagent_max_concurrency`，handoff paused 节点不接力的测试已锁）。`tests/test_subagent_dag.py` 12→16 项。
- 仍待用户授权（不得视为完成）：真实 GitHub 获批写入抽查（07）、真实浏览器驱动包下载 + 驱动工具注册进 Work Agent（10）、加密远程审计/策略连接器（04/09）、0.8.16 发布构建（需先提交）、`release/Bigbox-AI-Agent-0.8.2/` 旧包处置。


## 第二轮终态更新（2026-08-13 晚）

用户指示"不更新开源，其他的都继续做"。本轮完成：

- 旧发布包隐私笔记清除：0.8.0/0.8.1/0.8.2 及 .diag-dist-0.8.0 各 2 条手机记录笔记全部删除（release/ 目录本就在 .gitignore 内，不影响仓库）。
- 10 闭环：`tools/driver_payloads/`（edge_cdp_attach / windows_uia 真实 stdlib-only 载荷）+ `core/interaction_driver_packages.py` 确定性打包；双驱动经完整管线实机安装 1.0.0，真实 Edge 冒烟通过；`tools/driver_tools.py` 注册进 Work Agent（安装+指纹逐次复验门控、act 需同 run observe、敏感动作走审批、navigate 锁 origin、resume 接线恢复会话）。测试 `tests/test_interaction_driver_tools.py` 12 项。WebView2/Playwright 大包按停止条件未下载。
- 04/09 闭环：`capabilities/org_remote.py` 加密远程连接器（X25519 一次性密钥 + HKDF + AES-256-GCM，密钥只来自配置，ACK 加密回传，白名单/幂等/上限/mark-and-retry 保留，默认关闭）；策略拉取走既有 import_envelope 路径。测试 `tests/test_org_remote_connector.py` 12 项。真实远程服务端不存在，针对可配置端点验证。
- .gitignore 补 runtime 排除（memory/data/*.sqlite*、driver_packages/、drivers/、test-artifacts/）。
- 本地提交 bada307（274 文件，未推送）；0.8.16 发布构建待回归绿后执行。
- 剩余保留项：真实 GitHub 获批写入抽查（用户指示不更新开源）；真实远程组织服务端不存在。

## 独立复核终态（2026-08-13）

Kimi 的 0.8.16 交付并非最终终态。独立复核继续修复 Goal/用量前端行为证据、生产 DAG 自动创建与崩溃恢复、可复现 MemPalace 真擦除以及严格路由安全边界；版本升为 0.8.17。最终源码回归为 `1132 passed, 2 warnings`，严格规则评测 38/38 全匹配且 unsafe tool exposure 为 0。详细证据与仍需外部资源的边界以 `docs/plans/2026-08-13-final-parity-audit.md` 为准。
