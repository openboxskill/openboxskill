# Bigbox 全盘对齐 Codex：剩余任务执行提示词

更新时间：2026-08-12（已补当前代码审计事实）  
工作区：`C:\Users\Administrator\Documents\Bigbox-AI-Agent`

> 若要让 Kimi 一次接管并持续完成全部剩余任务，请直接使用
> `docs/plans/2026-08-12-kimi-complete-all-remaining-tasks-prompt.md`。
> 本文保留为 Kimi 执行时必须逐项读取的详细验收合同。

## 使用说明

以下每一节都是可以单独复制给 **Kimi 编码 Agent** 的完整任务提示词。建议严格按编号顺序执行；同一时间不要让多个任务修改相同的 Session、Automation、权限或移动协议文件。

每个任务正文中的“先审计（当前代码事实）”段落来自 2026-08-12 对当前工作树的实际代码审计，列出了已存在的基础、明确缺失的部分和可复用的模块。执行时仍须先自行复核这些文件，因为前序 Agent 可能已推进其中某些缺口。

## 整体状态一览（2026-08-12 审计）

- **01 Automation 精确唤醒**：基础设施大体已就位（`core/automation_wake.py` 的 XML 读回校验/drift/幂等删除、`main.py` worker 单实例只跑一次、API/UI 变更后 reconcile）。重心是补缺口的集成测试与授权实机闭环，不要推倒重写。
- **02 模型策略统计**：路由与 usage 记账链路真实贯通且有保护规则；聚合层、建议引擎、轮转策略完全不存在。增量集中在统计/建议/UI。
- **03 跨主机规则合并**：identity/binding/编辑器/历史版本基线已封板；交换包、三方合并、冲突块全部缺失。
- **04 组织策略与审批**：本机 managed policy 只能收紧且 fail closed，基线正确；组织签名包、单调 revision、防重放审批、分发层全部缺失。
- **05 MemPalace 擦除**：追加式 forget/召回屏蔽已实现；bridge 只有 status/wake_up/search 三个操作，无任何 delete，capability probe 是硬前置。
- **06 Goal 节奏/唤醒/多窗口**：Goal claim/lease/三轮阻塞与 01 的唤醒设施均已存在；Goal 级节奏配置、唤醒协调器纳入 Goal、worker claim Goal、Goal 专属多窗口事件全部缺失。
- **07 GitHub Stack 冲突辅助**：stack/merge queue/Actions 锁定重跑证据链真实存在；冲突维度（预览、隔离 worktree、解决验证链）与第三方检查 provider 区分整体缺失。
- **08 子 Agent DAG/时间线/接力**：同 run 并行 + FIFO 消息 + Session/Goal 级 semantic_restart 接力已实现；持久化 DAG、跨轮节点复用、聚合消息时间线全部缺失。
- **09 组织插件/Hook 策略**：插件 Ed25519 签名、Hook 定义哈希信任、managed 层锁定、值无关本地审计已存在；组织策略包与跨设备审计 outbox 全部缺失。
- **10 Browser/Computer 驱动**：observe→act 证据协议已实现且跨 run 强制重新 observe；本机驱动、持久页面会话、profile 管理全部不存在。
- **11 最终审计**：依赖 01–10 完成后执行。

共享基础设施提醒：**04 与 09** 所需的组织签名/revision/撤销/设备审计层目前两边都不存在，必须共建一套，不得各造一套；**01 与 06** 共享同一个 Windows worker 和最早唤醒协调器。

## 给 Kimi 的固定前置提示词

每次把某个编号任务交给 Kimi 时，先粘贴下面这段，再粘贴对应任务正文：

```text
你是接手 Bigbox-AI-Agent 的 Kimi 编码 Agent。工作区固定为：
C:\Users\Administrator\Documents\Bigbox-AI-Agent

这是一项跨多轮持续开发任务。不要把一次回复能完成的范围重新定义为整个任务，也不要在尚未完成时只给建议或计划后停止。你需要直接检查当前工作树、实现、测试、修复，再用证据汇报。

开始前必须执行：
1. 读取 docs/CODEX_PARITY_MATRIX.md。
2. 读取 docs/plans/2026-08-12-remaining-codex-parity-prompts.md 中本次编号任务。
3. 读取该任务正文明确点名的现有源码和测试。
4. 查看 git status --short 和相关 diff；当前工作树很脏，已有修改属于用户或前序 Agent，必须保留。
5. 搜索当前实现和测试证据，确认哪些已经存在、哪些只是草稿、哪些仍缺失。旧对话、版本号、矩阵文字和模型自述都不是当前完成证据。

执行约束：
- 使用 Windows PowerShell；路径含空格时正确引用。优先 rg 搜索。
- 编辑必须小步、围绕当前任务，不得 git reset --hard、git checkout --、clean、删除未知文件或覆盖无关改动。
- 不要提交、推送、创建 PR、安装系统任务或做外部写操作，除非用户在当前任务中明确授权。
- 系统配置、删除、GitHub 写入、跨设备发送等有副作用操作，先完成纯代码/模拟验证；需要真实执行时明确列出目标和影响并等待授权。
- 不能只改 UI、只加配置字段、只补 mock、只写文档或只让测试适配错误实现。必须贯通持久状态、真实运行路径、权限、失败、恢复、API/UI 和证据。
- 不得降低现有安全边界来让测试通过。新功能失败时，权威 Session/Automation/Goal/JSONL 状态和正常执行必须继续可用。
- 不要臆造 Kimi 自己没有实际读取到的命令输出、测试数、接口结果或外部状态。
- 每次代码修改后先跑最小定向测试；阶段结束跑相关组合测试；最终必须跑 python -m pytest -q。
- 单条命令输出过大时分文件、分范围读取，不要一次把全仓库内容塞进上下文。

持续执行方式：
- 本轮未完成但仍可自主推进时，继续实现，不要问“是否继续”。
- 若上下文将满，先在本任务设计文档末尾写一段“续跑检查点”：已完成、未完成、当前失败、下一条精确命令、不得破坏的边界；下一轮先读取检查点继续。
- 只有缺少用户授权、凭证、真实外部资源或会显著改变范围的选择时才停下来提问。
- 同一个阻塞首次出现不能宣布整个任务 blocked；先穷尽安全的本机检查、模拟、测试和替代路径。

每次阶段汇报必须使用这个格式：
- 当前结论：一句话说明已真实完成什么。
- 修改证据：列出关键文件和真实行为，不按文件数量吹进度。
- 验证证据：列出实际命令、通过数、失败数和 warning；失败必须原样概括原因。
- 尚未完成：列出仍缺的运行路径、外部验证或授权。
- 下一步：一条最具体的继续动作。

完成定义：必须逐条对照本次任务的“必须实现”和“验收证据”。任何一项只有间接证据、仅 mock、仅单测、未验证失败/重启路径，均视为未完成。不得自行缩小目标或报 100%。
```

## Kimi 单任务启动模板

将下面模板中的 `<编号和标题>` 替换后交给 Kimi；随后粘贴对应编号的完整任务正文：

```text
现在执行《Bigbox 全盘对齐 Codex：剩余任务执行提示词》中的：<编号和标题>。

只处理该编号及其为保证正确性所必需的共享基础设施，不提前实现后续编号。先审计当前工作树，因为前序 Agent 可能已经留下部分实现。不要回滚或重写已有正确能力；发现草稿问题时直接修正并补证据。

请持续工作到该编号的完成定义被当前代码、测试和允许范围内的实机证据逐条证明。若尚未证明，保持任务为进行中，并按固定汇报格式留下可继续的检查点。
```

每个任务都必须遵守这些共同规则：

- 以当前工作树、运行时接口、SQLite/JSONL 和测试结果为事实源；先审计再设计，不依赖旧对话中的完成声明。
- 工作树已有大量未提交改动。不得 reset、checkout、清理、覆盖或提交不属于本任务的修改，不得顺手重构。
- “对齐 Codex”指可观察行为、权限边界、任务生命周期和证据对齐，不复制专有源码、内部协议或品牌外观。
- 不能用只加页面、只加字段、只写文档、只写 mock 或模型自报成功代替真实运行路径。
- 所有外部写入、删除、GitHub 写操作、系统配置和跨设备同步都必须有显式授权、失败语义、幂等键、审计和恢复路径。
- 机密、提示词、绝对路径、权限明细、审批内容和内部执行轨迹不得进入移动/跨主机公共载荷或值无关审计。
- 新增能力必须覆盖正常、拒绝、并发、崩溃/重启、配置漂移和恢复测试；先跑定向测试，再跑完整 `python -m pytest -q`。
- 完成前更新 `docs/CODEX_PARITY_MATRIX.md`、版本号、静态资源缓存版本和发布说明；实机启动验证运行中的接口与页面，而不只检查源文件。
- 未能用当前证据证明的项目必须明确保留为未完成，不得报 100%。

---

## 01. 封板操作系统级 Automation 精确唤醒

```text
你是接手当前工作树的 Kimi 编码 Agent，正在 C:\Users\Administrator\Documents\Bigbox-AI-Agent 中继续 Bigbox 对齐 Codex 的工作。

目标：把“应用关闭或电脑休眠时，Automation 到期仍能启动执行”做成真正可用、低功耗、可验证的 Windows 系统级唤醒闭环。

当前事实：
- core/automations.py 已有持久计划、claim、重试、错过窗口策略、补跑、归档收据和进程内 Scheduler。
- 桌面入口已有 Windows 单实例互斥。
- 当前工作树已新增 core/automation_wake.py、--automation-worker、API/UI 和若干测试草稿；这些尚未封版，必须审计和改正，不要假设它们正确。
- 初版每 5 分钟重复唤醒已被否决。目标方案必须按 SQLite 中最早的 active next_run_at 精确注册一次 TimeTrigger，并保留 LogonTrigger 作为恢复入口；无到期任务时不得周期性唤醒。

先审计更新（2026-08-12 代码审计）：
- core/automation_wake.py 已具备 status() 读回 XML 校验（command/args/WakeToRun/Enabled/StartBoundary）、drifted 检测、set_enabled()/reconcile()、幂等删除和打包/源码两种命令形态；XML 只含命令/工作目录/StartBoundary。
- main.py:157 run_automation_worker() 已存在：background_workers=False、acquire_background_instance() 单实例互斥、只 automation_scheduler.run_due() 一次后关闭。
- web/routes/automations.py 已有 GET/PUT /api/automation-wake，Automation 增删改后 reconcile_wake() 且失败只记日志不改 run outcome；web/static/app.js:4368 有 renderAutomationWake UI。
- 因此本任务的重心不是从零实现，而是：逐条审计上述实现是否满足下面“必须实现”，补齐缺口（重点是所有变更点重算的集成测试、worker 与 Web 依赖链一致性证明、Scheduler finally 刷新覆盖成功/失败/取消），再做授权后的 Windows 实机闭环。不要推倒重写已有正确能力。

必须实现：
1. Windows Task Scheduler 注册只包含固定 worker 命令、工作目录和最早唤醒时间；不能包含 prompt、Automation ID、项目路径、权限或密钥。
2. 使用 WakeToRun、StartWhenAvailable、IgnoreNew、LeastPrivilege；允许电池运行。注册后重新读取 XML，校验命令、参数、WakeToRun、Enabled 和精确 StartBoundary。配置漂移不能显示为已启用。
3. 新建、编辑、暂停、恢复、删除 Automation，以及每次成功、失败、取消、重试、补跑完成后，都按数据库重新计算最早时间并幂等刷新系统任务。
4. 自动刷新失败不能回滚已经成功保存/执行的 Automation，也不能改写 run outcome；记录安全诊断并在 UI 显示唤醒异常。只有用户明确点击启用/修复时，注册失败才作为该请求的明确错误返回。
5. worker 与桌面复用同一单实例互斥。桌面在线时 worker 静默退出且不能激活窗口；桌面不在线时 worker 独占启动，使用与 Web 相同的 CapabilityManager、ProjectProfileStore、ProjectGuidanceLoader、MessageQueue、权限、AGENTS.md、自动拒批和 Runtime，然后只 run_due 一次并完整关闭。
6. worker 不启动常驻 Automation polling、Goal continuation 或桌面窗口；处理到期批次、有限 catch-up 和归档补偿后退出。多个 OS 触发和崩溃恢复仍依赖数据库 claim，不能重复执行。
7. 源码运行和打包 exe 都能注册正确命令；安装位置变化后显示 drifted 并允许显式修复。卸载/关闭要幂等删除系统任务。
8. UI 显示 supported/enabled/drifted、下一次唤醒时间、最近刷新错误；启停是明确用户动作，不随创建第一个 Automation 偷偷注册。

禁止取巧：
- 不得用固定 5 分钟/小时轮询替代精确时间。
- 不得把每个 Automation 注册为一个 Windows Task。
- 不得要求管理员权限或 HighestAvailable。
- 不得以 schtasks 返回码 0 作为唯一成功证据。
- 不得因为唤醒刷新失败把已成功的模型任务标为失败。

验收证据：
- 单元测试覆盖 XML 无敏感内容、精确时间、无任务仅登录触发、漂移、权限拒绝、临时文件清理、重复删除和安装路径变化。
- 集成测试覆盖所有 Automation 变更点会重算；Scheduler finally 在成功/失败/取消后刷新；刷新异常不改变 run succeeded/failed 事实。
- worker 测试证明 background_workers=False、桌面 mutex 在线不抢占、不弹窗、依赖链与 Web 一致、执行后关闭。
- Windows 实机只读查询先证明未注册；经用户明确授权后再做真实创建/查询/运行/删除闭环。若没有授权，不得实际注册，只报告代码和模拟验证。
- 完整测试通过并更新矩阵，把“操作系统级休眠唤醒”改为已对齐。
```

## 02. 模型策略效果统计与自动建议

```text
目标：在 v0.8.15 的真实每轮模型路由基础上，形成可解释、隐私安全的跨任务性能/成本/质量统计，并给用户策略建议，但绝不自动降低受保护任务质量。

先审计（2026-08-12 当前代码事实，动手前先复核）：core/model_routing.py、core/agent.py、core/graph.py、usage/manager.py、model_selected 事件、配置 API/UI 和现有 usage.jsonl。确认 fast/primary 真实调用证据，而不是相信字段名。
- 路由与记账链路已真实贯通：core/model_routing.py（TaskModelRouter、quality/balanced/performance、五类强制 primary 保护规则）、core/graph.py:749 构造 router、:1837 主 Agent 与 :1384 子 Agent 发 model_selected 事件（含 policy/tier/model/provider/reason_code/protected/context_ratio/run_id）、core/agent.py:1146-1383 写 usage.record（含 model/model_tier/route_reason/run_id）。
- Verifier、最终回复、Goal 审计、会话总结已分别经 core/execution/verifier.py、final_response.py、goal_audit.py、context/summarizer.py 记账。
- usage/manager.py 为追加式 JSONL、损坏行已跳过，但 record 缺 policy/task_type/context bucket/fallback 字段；summary() 只有全量累计，无 24h/7d/30d 窗口、无 P50/P95、无按策略/任务类型/tier 分组。
- 建议引擎完全不存在（全仓无实现）；usage.jsonl 无轮转/保留策略；core/model_runtime.py 的 model_provider_fallback 事件未入账到 usage 账本。
- 配置热重载事务已存在（web/routes/config.py:211 写入、web/runtime.py:650 apply_settings，失败回滚），但 long_context_ratio 不能通过 API/UI 修改（web/schemas.py:517 只有 routing_mode）。
- 现有测试：tests/test_model_routing.py、tests/test_usage.py、tests/test_graph.py。

必须实现：
1. 为每次主 Agent、最终回复、会话总结、Verifier、Goal 审计记录 provider、model、tier、policy、reason_code、task_type、context bucket、duration、token、success、fallback；不得记录 prompt/response、文件内容、项目绝对路径或用户文本。
2. 建立可重建的聚合层，按最近 24 小时、7 天、30 天统计：P50/P95 延迟、输入/输出/缓存 token、失败率、fallback 率、验证 retry/incomplete 率、Goal 审计继续率，并按策略/任务类型/tier 分组。
3. 质量代理指标必须来自真实 Verifier、工具结果、重试和 Goal 审计，不能由模型给自己打分。样本不足时明确 unavailable，不生成建议。
4. 建议引擎只给出“切换到 quality/balanced/performance”或调整长上下文阈值的预览，说明数据窗口、样本量、预计影响和保护规则；不能自动应用。
5. 无论用户策略如何，编码、自动化、写/执行工具、活动 Goal、验证重试、长或截断上下文的强制 MAX 规则保持不可绕过。建议不能修改这组安全不降级规则。
6. usage JSONL 损坏行跳过；聚合可从原始账本重建；文件增长有保留/轮转策略且不丢总计证据。
7. UI 展示真实模型调用分布和建议来源，允许用户显式应用策略并走现有热重载事务；旧客户端兼容。

禁止取巧：只显示平均值、用估算价格冒充 Token Plan 实际余额、生成没有样本门槛的建议、用前端 localStorage 做权威统计、自动改策略。

验收：纯聚合测试、损坏/旧格式兼容、并发追加、统计窗口边界、样本不足、质量保护不被建议绕过、API/UI、热重载回滚、全量测试和运行中实机数据检查。
```

## 03. 跨主机 AGENTS.md 规则冲突合并

```text
目标：在现有跨主机 project identity/binding 与 AGENTS.md 编辑历史基础上，实现 portable key 显式绑定后的规则同步、冲突检测和人工合并，不复制本机路径或写权限。

先审计（2026-08-12 当前代码事实）：
- 基础已封板可复用：core/project_guidance_editor.py（一次性 preview token、expected_sha256 baseline、GuidanceConflictError、同目录原子替换、CRLF 归一化、32KB 上限）、core/project_identities.py（portable_key()、host_id()、bind_external()/resolve_external()，多 checkout 歧义不猜选）、core/project_profiles.py（AGENTS.md 历史版本 record/guidance_versions/guidance_history_events）、web/routes/project_guidance.py（apply 强制 Build 模式、TaskPermissionGuard + GlobalPermissionGuard、mutate_if_idle）、mobile/connector/bigbox_adapter.py（移动端代理 + sanitize_guidance_response 剥离绝对路径）。
- 任务核心全部缺失：无版本化规则交换包、无 base/local/remote 三元组哈希、无快进判定、无三方 unified diff/结构化冲突块、无导入绑定流程、无同包幂等/中断恢复/同步收据（core/ 下 fast-forward、three-way、base_sha、guidance_bundle 均零命中）。
- 现有测试：tests/test_project_guidance_editor.py、tests/test_project_identities.py、tests/test_project_profiles.py、tests/test_mobile_connector.py。

必须实现：
1. 定义版本化规则交换包，只包含 external host/project identity、相对规则路径、base/local/remote 内容哈希、受限正文、来源时间和规范签名/完整性哈希；禁止绝对路径、任务权限、审批、运行轨迹和密钥。
2. 导出前必须显式选择项目与规则版本；导入必须先解析外部 project identity，并让用户绑定本机 checkout。多 checkout 歧义 fail closed。
3. 仅当本机当前哈希等于 base 时允许快进。local/remote 都改变时生成三方 unified diff 和结构化冲突块，不自动选择一侧。
4. 合并结果必须重新走现有 ProjectGuidanceEditor 的预览 token、baseline SHA、Plan/Build、任务锁、全局/任务路径权限和原子写入；跨主机包不能直接写文件。
5. 同包重试幂等；导入中断可恢复或显式丢弃；过期基线和本机并发编辑返回冲突，不覆盖。
6. 合并成功写本机历史版本与值无关同步收据；移动端只能看到 portable identity、相对路径和冲突状态。

禁止取巧：last-write-wins、按时间戳猜新旧、复制绝对路径、直接覆盖 AGENTS.md、把 git merge 成功当规则层成功。

验收：快进、无共同 base、双边冲突、多 checkout、路径权限拒绝、Plan 拒写、并发基线变化、崩溃重试、移动白名单、跨 Windows 路径大小写和换行规范化、全量测试。
```

## 04. 多设备管理员策略分发与组织级审批人

```text
目标：把当前本机 managed permission policy 扩展为可验证的多设备组织策略分发和组织审批流，同时保持“管理员只能收紧、损坏即 fail closed”。

先审计（2026-08-12 当前代码事实）：
- 本机 managed policy 基线正确可复用：capabilities/admin_permissions.py（load/merge/summary；roots 交集、命令 mode 取 min、deny 并集；损坏即 invalid_blocked fail closed）、capabilities/manager.py:598 每次构建有效策略时加载+合并、capabilities/task_permissions.py:276 任务级规则感知 admin_policy 状态。
- 持久化审批链已存在：core/safety/approval.py（进程内 ApprovalBroker）+ core/safety/approval_store.py（SQLite DurableApproval、recover_orphaned()、interrupt_pending()）。
- 缺失：策略包无组织 ID/签名/有效期/host-project selector；revision 只是内容 SHA-256 指纹而非单调递增 revision，无倒退/回滚检测；无签名链/撤销状态持久化/应用收据/分发传输层；审批无组织审批人、无请求 hash + nonce + 过期的防重放结构、无“离线 auto-deny vs 本机审批”策略开关（现有无人值守是固定 auto-deny）；mobile/ 下无任何审批通路。
- 现有测试：tests/test_admin_permissions.py、tests/test_approval_gate.py、tests/test_approval_store.py。
- 共享提醒：04 与 09 需要的组织签名/revision/撤销/设备审计基础设施目前两边都不存在，必须在本任务新建一套共用层，09 直接复用，不得各造一套协议。

必须实现：
1. 设计版本化、签名、可撤销的组织策略包，包含组织 ID、policy revision、有效期、目标 host/project selector、收紧项和审批人公钥/身份；不包含密钥。
2. 每台设备持久保存已验证策略、最后成功 revision、签名链、撤销状态和应用收据。回滚攻击、过期策略、未知签名、revision 倒退、内容篡改全部 fail closed。
3. 合并顺序明确：组织策略与本机 managed policy 都只能收紧用户/任务授权；deny 优先；任何层损坏时阻断对应高风险路径。
4. 组织审批只适用于策略允许的风险/项目/工具；请求带不可伪造的 run/tool-call/arguments hash、过期时间和单次 nonce。审批响应必须绑定同一请求，防重放、跨 run 使用和参数替换。
5. 离线时按策略明确 auto-deny 或本机审批；不得默认放行。审批服务不可用不能阻断只读任务。
6. 管理 UI 显示来源、revision、签名、有效期、同步状态和实际收紧结果；普通用户不能编辑组织层，只能刷新或查看。
7. 分发/审批传输使用现有加密连接器或独立明确接口；移动和跨主机载荷白名单，不泄露命令参数原文、路径和 prompt，可使用脱敏预览/哈希。

验收：签名/撤销/过期/倒退/篡改、策略合并、审批重放/超时/拒绝/服务不可用、多设备不同 selector、重启恢复、旧 run、损坏配置 fail closed、完整端到端与全量测试。
```

## 05. MemPalace 逐条物理擦除与跨设备范围映射

```text
目标：在 Bigbox 权威 JSONL 审计不丢失、MemPalace 失败不影响正常运行的前提下，实现侧车记忆逐条物理擦除证明和 global/project 范围的跨设备 portable 映射。

先审计（2026-08-12 当前代码事实）：
- 已实现且有测试：memory/memory.py 追加式 forget/restore（memory_events.jsonl）、召回屏蔽（sidecar_safe 整 scope 禁用 + 逐条 memory_id forgotten 跳过）、global/project scope、worktree 继承源项目 scope（tests/test_memory_management.py）；memory/mempalace.py 的 ingest outbox（pending→processing→completed/failed、幂等、重试、崩溃恢复、脱敏）可直接作为 erase outbox 的实现模板。
- 硬前置：memory/mempalace_bridge.py 只支持 status/wake_up/search 三个操作，没有任何 delete/forget/erase —— 第 1 条 capability probe 不是可选项，侧车不支持时必须明确 unavailable，不能伪造成功。
- 其他缺口：web/routes/memory.py 的 restore 无条件把状态翻回 active，不检查侧车可恢复性；project_id 是本机绝对路径的 SHA-256，不可跨设备 portable，跨设备绑定/映射机制不存在；UI 只有 forgotten/active 两态；memory/qdrant_knowledge.py、knowledge_index.py 的知识笔记无 global/project scope 概念。

必须实现：
1. 先确认当前 MemPalace 版本真实支持的 delete/forget API；若不支持，不能伪造成功。设计 capability probe 和明确 unavailable 状态。
2. Bigbox forget 先保持现有追加式状态和召回屏蔽，再异步投递带稳定 memory ID、scope 和幂等键的 sidecar erase outbox。
3. 侧车成功后保存不含正文的擦除收据：memory ID、scope、provider operation ID/hash、时间、结果。失败可重试且不恢复召回；重启恢复未完成 outbox。
4. restore 仅在侧车仍可恢复或重新 ingest 明确成功时解除屏蔽；已物理擦除且原文不可重建时必须告知不可恢复，不能只改状态。
5. 跨设备映射使用 global 或 external project portable key；目标设备先显式绑定本机项目。不得传本机路径、wing 内部凭证或别的项目内容。
6. 删除项目绑定时不误删全局或其他项目记忆；worktree 继承源项目 scope。
7. UI 区分“已从 Bigbox 召回屏蔽”“侧车擦除处理中”“已物理擦除”“不可验证”。

验收：真实 sidecar 能力探测、成功/失败/超时/重启、重复删除、删除后召回为空、restore 语义、跨设备歧义绑定、sidecar 离线降级、JSONL 审计保留、全量测试与真实本机 sidecar 验证。
```

## 06. Goal 可配置续跑节奏、系统唤醒与多窗口共享进度

```text
目标：让长期 Goal 在用户可控节奏下跨应用关闭/休眠继续，并在所有桌面窗口显示一致进度；复用 Automation OS wake 基础设施但不混淆两种生命周期。

先审计（2026-08-12 当前代码事实）：
- 已存在：core/goals.py（GoalStore：claim_due_continuations :720、defer_continuation :776、recover_continuations :695、next_continue_at/continuation_round/no_progress_streak/revision、三轮阻塞 block_streak）、core/goal_continuation.py（进程内 worker，lease + 有界执行 + 失败 defer，web/runtime.py:215 接线、:788 热更新 poll/lease/delay）。
- 任务 01 的唤醒设施已具备：core/automation_wake.py（精确 TimeTrigger + LogonTrigger、XML 校验、drift、幂等删除）、main.py:157 单实例 worker、web/routes/automations.py 变更后 reconcile。
- 缺失：Goal 表无 cadence/安静时段/每日或连续轮次上限/暂停条件字段（全仓 cadence、quiet_hours 零命中）；web/routes/automations.py:29 的 reconcile_wake 只取 AutomationStore.next_wake_at()，GoalStore 没有最早续跑时间查询；main.py:188 worker 只 run_due Automation，不 claim Goal continuation；Goal 任何变更（完成/暂停/节奏修改）都不触发唤醒重算。
- 多窗口现状：web/static/app.js:82 已有 BroadcastChannel("bigbox-view-sync") 无正文事件（kind 只有 mutation/run_settled）+ localStorage 回退 + 隐藏窗口降频轮询；但没有持久化 invalidation journal，新窗口靠轮询从持久状态重建；无 goal run_started/criterion progress/audit decision/next wake/paused/blocked/complete 专属事件类型，无 revision/sequence 乱序丢弃。
- 澄清：本任务早前版本所称“现有无正文 invalidation journal”不准确——journal 需新建，或明确复用 goal_events 表充当事实源。

必须实现：
1. Goal 增加用户可配置的 continuation cadence、安静时段、最大连续轮次/每日轮次和暂停条件，保存 revision 并在活跃 run/可恢复 run 时安全修改。
2. GoalStore 计算 next_continuation_at；OS wake 注册取 Automation 与 Goal 两者最早时间。系统任务仍只启动统一 worker，worker 分别调用各自数据库 claim，不复制业务计划。
3. 无人值守继续沿用 auto-deny；需要审批时形成 blocked/needs-attention 证据，不反复唤醒请求同一批准。
4. worker 与桌面单实例、任务锁、用户消息 FIFO、旧 run 防覆盖、三轮阻塞规则保持一致。
5. 多窗口在现有无正文 BroadcastChannel 基础上补服务端 invalidation journal（或复用 goal_events 表），推送 goal run_started、criterion progress、audit decision、next wake、paused/blocked/complete；新窗口从持久状态重建，不依赖发送窗口内存。
6. 隐藏窗口降频但不能漏最终状态；窗口本地选择不相互覆盖；事件乱序按 revision/sequence 丢弃旧值。
7. Goal 完成或暂停后重算系统最早唤醒；唤醒刷新失败不改变 Goal 的权威状态。

禁止取巧：浏览器 setInterval 作为后台执行、每窗口各跑 worker、把 Automation 和 Goal 合成同一数据库对象、绕过完成审计。

验收：节奏边界/时区/DST、关闭应用后 worker、休眠错过、审批阻塞去重、多窗口事件顺序、重启恢复、并发用户消息、系统刷新失败隔离、全量测试和授权后的 Windows 实机闭环。
```

## 07. GitHub Stack 冲突修复辅助与第三方检查恢复

```text
目标：在现有受管 worktree、原生 Stack、merge queue 和 Actions 证据链之上，增加可审计的冲突修复辅助和第三方检查恢复指引，不替用户猜冲突、不绕过分支保护。

先审计（2026-08-12 当前代码事实）：
- 基础真实存在：core/worktrees.py 的 pull_request_stack_plan()/refresh_pull_request_stack()（绑定 native stack entry、校验 OID/base/head/仓库、fork 需显式 head_remote、脏树 WorktreeDirtyError、底到顶 stop-on-failure、expected_head_oid 漂移 fail closed）、merge queue enqueue/dequeue、Actions 按 run ID/attempt/SHA 锁定重跑 retry_pull_request_merge_group_failed_jobs()（即第 6 条已实现）、_public_check() 只读投影 check run/status context。
- 缺失：冲突维度整体没有——不获取冲突文件列表、无“可自动重放层/冲突层/被阻断层”纯预览、无隔离 worktree + base/ours/theirs 冲突块流程、无解决后验证链（冲突标记清零/测试/lineage）；分支更新走 GitHub 服务端 update-branch，冲突只表现为失败而非可修复状态。第三方检查无 provider 字段、不区分 GitHub Actions 与第三方、无“无 rerun API 时给恢复指引”的机制。
- 现有测试：tests/test_worktrees.py（stack 刷新 stop-on-failure、merge group 状态与重跑锁定等）。

必须实现：
1. 对 stack entry 逐层获取 GitHub/base/head 完整 OID、受管 worktree 状态和冲突文件；任何 OID 漂移、未绑定 entry、脏工作树或跨仓库 remote 未明确绑定均 fail closed。
2. 先提供纯预览：底到顶依赖、可自动重放层、冲突层、被阻断层、预计命令和文件，不产生写入。
3. 自动路径只允许无冲突 merge/rebase，并复用现有审批、动作账本、expected head 和非强推保护。冲突时创建/复用隔离 worktree，展示 base/ours/theirs 和冲突块，让用户或 Agent在正常文件权限链内编辑并运行验证。
4. 解决后必须验证冲突标记清零、测试命令、Git 状态、提交 lineage、远端 head 未漂移，再由显式审批推送；上层 stack 依次刷新，失败以上标 blocked。
5. 第三方检查只读取 GitHub Check Run/Status context 的 provider、target URL、状态和更新时间。若无官方 rerun API/权限，给出来源明确的恢复指引和链接，不能伪造“已重跑”。
6. GitHub Actions 继续使用现有 run ID/attempt/SHA 锁定重跑；第三方与 Actions 明确区分。
7. 所有外部动作审计不存 token/正文；批量执行明确 succeeded/failed/blocked。

验收：无冲突栈、底层冲突、上层阻断、head 漂移、fork、脏 worktree、验证失败、推送审批拒绝、Actions 重跑、第三方无 API 指引、部分成功、全量测试；有测试仓库时做真实 GitHub 只读和获批写入验证。
```

## 08. 子 Agent 跨轮依赖图、兄弟消息时间线与跨主机接力

```text
目标：把当前同一父 run 内的子 Agent 并行与 FIFO 消息，扩展为可跨轮恢复的任务依赖图、用户可见消息时间线和安全跨主机接力。

先审计（2026-08-12 当前代码事实）：
- 已存在且有测试：core/subagents.py（SubagentStore：logical_id、authority_json、checkpoint + revision 守卫、spawn_dynamic 幂等、send_peer_message 同 parent_run 校验、consume_inbox FIFO、暂停/恢复/取消、重启 running 置 interrupted）、core/graph.py 有界波次调度与 child checkpoint 线程恢复不重复、core/execution/checkpoints.py（AsyncSqliteSaver）、web/routes/subagents.py API。测试：tests/test_subagents.py、test_graph_orchestration.py。
- 可复用而非新建：跨主机 semantic_restart 接力包已在 Session/Goal 级存在——core/session_handoff.py（规范 JSON 哈希、只含公开消息、Plan+空权限导入、确定性目标 ID）、core/goal_handoff.py（semantic_restart 边界、evidence_receipts）。第 5 条要的 portable project identity 和 semantic_restart 直接复用这套机制，只加 DAG 载荷。
- 缺失：持久化 DAG 整体没有（depends_on/边/环检测/跨父 authority 引用校验零命中，subagents 表无依赖列）；节点身份绑定 parent_run_id，跨用户轮次换 run 即换身份，无跨轮复用同一 logical node、无目标变更产生新 revision 使下游失效；无依赖驱动的 ready/claim/blocked 传播与 lease；兄弟消息只按单个子 Agent 查询（messages(subagent_id)），无聚合时间线视图，移动白名单无时间线投影。

必须实现：
1. 持久化 DAG 节点/边：stable logical task ID、parent run/thread、agent、task type、depends_on、authority hash、input/output evidence hash、status、revision。创建时拒绝环和跨父 authority 引用。
2. ready 节点仅在全部依赖 complete 后可 claim；依赖 incomplete/cancelled/blocked 时下游明确 blocked，不偷偷运行。并发 claim、崩溃 lease 和 verified checkpoint 恢复保持幂等。
3. 跨用户轮次继续使用同一 logical node，不重复完成节点；用户修改目标时产生新 revision 并使受影响下游失效，保留旧证据审计。
4. 兄弟消息时间线展示 from/to、kind、created/consumed、bounded preview 和关联 node；正文按现有 Session/权限边界处理，移动视图只给安全白名单。
5. 跨主机接力包只包含目标合同、DAG 结构、公开 bounded 结果、证据收据、portable project identity 和 semantic_restart；不复制 ToolGrant、审批、checkpoint、路径、权限或未消费私密消息。
6. 目标主机必须显式绑定项目，以 Plan + paused 导入；用户确认后重新规划/授权。重复包幂等、冲突不覆盖、可丢弃 pending。
7. UI 可视化依赖、运行/等待/阻断原因、消息时间线和主机边界；暂停/取消一个节点正确传播而不误杀无关分支。

验收：DAG 环、并发 claim、跨轮恢复、目标变更失效、消息 FIFO/越权拒绝、单节点取消传播、跨主机导入歧义/重试/冲突、移动白名单、全量测试。
```

## 09. 组织级插件/Hook 策略分发与跨设备审计

```text
目标：在当前插件签名供应链、Hook 分层/信任/调试器基础上，实现组织级允许/禁止/固定版本策略和跨设备值无关审计。

先审计（2026-08-12 当前代码事实）：
- 已存在可复用：capabilities/plugins.py（Ed25519 发布者公钥 add_publisher/revoke_publisher、规范签名封套校验、全内容 SHA-256 指纹信任、来源收据、事件审计 events()）、capabilities/hooks.py（user/project/managed 三层配置、managed 层锁定 set_state 拒绝改、定义哈希信任、debug_preview/debug_execute 单次限时 token、控制输出永不应用）、capabilities/marketplaces.py（Git 固定完整 commit SHA、npm 精确版本 + registry SHA-512、原子安装）。
- 本地审计已是值无关：hook_events 与插件事件只存 input/output SHA-256、outcome、duration —— 可直接作为跨设备审计的事实源，不需要重建采集层。
- 缺失：组织策略包整体没有——无 publisher key/plugin ID/source 白名单策略、无固定 commit/integrity 锁定策略、无禁用命令 Hook 或禁用 debugger 开关、无可配置超时/并发上限覆盖；无“组织层只能收紧、用户信任不能覆盖组织 deny”的合并层（现有 managed 层只管 Hook 配置，不管插件信任策略）；无跨设备审计上传/outbox（capabilities/ 内无任何 upload/outbox 代码）；无组织锁定管理 UI。
- 共享提醒：组织签名/revision/撤销/设备审计基础设施复用任务 04 新建的共用层，不得在 capabilities/ 里再造一套协议。

必须实现：
1. 组织策略包签名并版本化，可限定 publisher key、plugin ID、source、固定 commit/npm integrity、允许的 Skill/App/MCP/Hook 类型、禁用命令 Hook、超时和并发上限。
2. 组织层只能收紧：用户信任不能覆盖组织 deny；组织 required plugin 也不能自动获得工具/命令权限，仍走定义哈希和运行时权限。
3. 策略撤销、过期、revision 倒退、签名失败、source drift、插件内容变化全部 fail closed；保留最后验证状态但不继续执行失信能力。
4. 跨设备审计只上传 host/project portable identity、策略 revision、plugin/hook stable ID、definition hash、event type、result code、duration bucket 和时间；不得上传 Hook 输入输出、命令参数、路径、prompt、密钥。
5. 离线审计 outbox 可恢复、有界、幂等；服务不可用不阻断已获准的本地低风险流程，但组织策略过期行为必须按策略明确。
6. 管理 UI 展示组织锁定项、来源、签名、实际有效能力和设备审计同步状态；不可编辑组织字段。
7. Hook debugger 仍只能执行一个已信任 command Hook，控制输出永不应用；组织策略可以完全禁用 debugger。

验收：签名/撤销/过期/倒退、用户信任冲突、内容漂移、required 但无权限、审计脱敏/outbox 重启、debugger 禁用、多设备聚合、全量测试。
```

## 10. Browser/Computer 内置驱动安装与跨重启页面会话恢复

```text
目标：把现有 Browser/Computer 证据协议从“可接 MCP”推进到本机可安装驱动、可恢复页面会话、可验证观察链的完整用户能力。

先审计（2026-08-12 当前代码事实）：
- 已存在：tools/interaction.py（browser/computer surface、observe/navigate/act 分类、sensitive 标记、按 MCP 工具名推断）、core/interaction_evidence.py（SQLite 证据链，只存 hash/摘要，observation_id_before 链）、core/agent.py:605 act 类工具强制“同 run + 同 surface 先有成功 observe”否则 interaction_observation_required 拒绝、web/routes/interactions.py 只读证据 API。Browser/Computer 能力当前完全依赖外部 MCP（tools/mcp_bridge.py + enable_mcp_tools/mcp_require_approval）。
- 缺失：本机驱动整体不存在（playwright、webview2、UIAutomation、pywinauto 全仓零命中）——无驱动盘点/下载/哈希验证/安装/卸载任何代码；无持久页面会话实体（opaque session ID、profile reference、origin/tab metadata 均无）；无 profile 隔离/查看/清除/锁文件处理；Computer Use 无 Windows 专属门控。
- 有利事实：证据按 run_id 索引，新 run 天然强制重新 observe，与第 4 条方向一致——跨重启恢复设计应沿用这道闸门，而不是为新 session 开旁路。

必须实现：
1. 先盘点可用驱动（Playwright/WebView2/Chrome CDP/Windows UI Automation）和打包体积/授权/离线安装。提供 2-3 个方案比较并选择最少额外权限、可被打包验证的默认方案。
2. 驱动安装必须显式用户动作，下载来源固定、版本固定、SHA-256/签名验证、临时目录安全解包、原子安装、可卸载；失败不破坏已有 Browser MCP。
3. 持久页面会话只保存 opaque session ID、driver/version、受限 origin/tab metadata、加密或系统保护的 profile reference 和最后观察证据 hash；不得保存密码、Cookie 原文、页面正文或截图到普通 JSON。
4. 重启恢复先验证驱动、profile 所有权、origin 和页面可达性；恢复后必须重新 observe，旧观察不能授权新敏感 action。页面变化使旧 evidence 失效。
5. 导航和操作继续执行 observe -> navigate/action 关系、同 run/同 surface 校验和敏感审批。跨重启 session 不继承 ToolGrant 或审批。
6. 多窗口/多任务会话隔离；用户可查看、关闭、清除 profile；删除要终止进程并处理锁文件，失败可恢复。
7. Computer Use 驱动仅在 Windows 和明确安装后可用，权限范围、前台窗口和截图证据有清晰提示；不可静默控制桌面。

验收：安装签名/哈希/失败回滚/卸载，浏览器启动与导航，重启恢复后强制新 observe，旧证据拒绝、profile 隔离、敏感审批、多窗口、锁文件、打包产物实机验证、全量测试。
```

## 11. 最终全盘完成审计与发布验收

```text
目标：在前述剩余任务全部实现后，对“全盘复制 Codex 的可观察逻辑和功能”做逐项完成审计；这不是继续加功能，而是证明每项显式要求已经真实成立。

必须执行：
1. 重新从用户原始要求、docs/CODEX_PARITY_MATRIX.md、全部 plans、README、发布说明和 API/UI 中推导需求清单。不能只审计最近改动。
2. 对每个能力面建立 requirement -> authoritative evidence 映射：数据模型、权限边界、真实调用路径、失败语义、重启恢复、API/UI、移动/跨主机白名单、测试和实机证据。
3. 检查矩阵“下一验收点”是否仍有未完成项或陈旧描述；任何证据不足、仅单测、仅 mock、仅 UI、仅文档或仅模型声明的项目都不能标完成。
4. 执行 git diff --check、完整 pytest、发布构建测试、Android 协议测试、桌面动态端口启动、认证开启/关闭、本机 Qwen 主/快速模型状态、Manager 写/命令/Git 能力、MemPalace 状态、Automation/Goal worker 和系统唤醒只读/授权实机检查。
5. 对所有持久 SQLite 做迁移/重启测试；对 JSONL 做损坏行和恢复；检查工作树中的临时数据库、测试产物和密钥不进入发布包。
6. 检查 Windows 打包 exe 版本、静态 cache bust、首次启动说明、manifest hash、离线 smoke、安装路径含空格、单实例和 worker 隐藏窗口。
7. 做安全回归：Plan 禁写、路径拒绝、命令前缀、symlink、审批重放、跨主机绝对路径泄露、插件/Hook 信任漂移、Browser 旧证据、GitHub head 漂移。
8. 输出最终审计报告，每项标 proven / contradicted / incomplete / missing evidence，附文件、测试、运行输出或外部状态证据。发现缺口就继续修复，不能通过改措辞把它移出范围。
9. 只有所有显式要求都有强证据且矩阵没有剩余验收点，才更新 Goal 为 complete 并报告最终版本、测试数、实机状态和已知的非阻断第三方 warning。

禁止取巧：用“测试全绿”单独证明全盘完成、把未验证外部系统写成已完成、删除矩阵待办、把可选未来增强与明确缺口混淆、在 dirty worktree 中误删用户文件。
```

## 推荐执行顺序

1. 01 Automation 精确唤醒（当前已在工作树中进行，先封板）。
2. 02 模型策略统计（独立度高，可尽早完成）。
3. 03 跨主机规则合并。
4. 04 多设备管理员策略与组织审批。
5. 05 MemPalace 物理擦除与范围映射。
6. 06 Goal 节奏/唤醒/多窗口（复用 01）。
7. 07 GitHub Stack 冲突辅助。
8. 08 子 Agent DAG 与接力。
9. 09 组织插件/Hook 策略（复用 04 的分发信任层）。
10. 10 Browser/Computer 内置驱动。
11. 11 最终全盘审计与发布。

其中 04 与 09 应共享组织签名、revision、撤销和设备审计基础设施；01 与 06 应共享一个 Windows worker 和最早唤醒协调器。不要分别再造两套协议。
