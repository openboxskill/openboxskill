# Bigbox 全盘对齐 Codex：最终完成审计报告

审计时间：2026-08-13
工作区：`C:\Users\Administrator\Documents\Bigbox-AI-Agent`
全量测试基线：`python -m pytest -q` → 1082 passed, 2 warnings（第三方 websockets/uvicorn 弃用，非阻断）；11 项修复后回归 1084 passed；本轮增强项（01 实机闭环、04/07/08）落地后的最终回归见文末结论。

## 审计方法

按任务 11 要求重新从矩阵、计划文档、API/UI 推导需求清单，四路独立只读核验（安全回归、持久化与发布卫生、发布与实机链路、01–10 新能力证据复核），逐项建立 requirement → authoritative evidence 映射。判定口径：proven / contradicted / incomplete / missing evidence。发现的 contradicted 与 missing 项已在本轮修复并复测（见“审计发现与处置”）。

## 能力面逐项判定

### 01 操作系统级 Automation 精确唤醒 — proven（实机闭环已过）
- XML 无敏感内容、WakeToRun/LeastPrivilege/IgnoreNew、漂移检测、reconcile 失败隔离、worker 互斥/单次运行：`tests/test_automation_wake.py`（10 项）、`tests/test_web.py::test_automation_changes_reconcile_os_wake_with_earliest_time`、`test_automation_wake_refresh_failure_still_saves_automation`、`tests/test_automations.py::test_scheduler_wake_refresh_failure_does_not_change_successful_run`、`tests/test_main.py` worker 互斥两例。
- 实机闭环（2026-08-13）：`not_registered` → 注册 → 读回 XML 校验 → 手动触发（调度器成功启动 worker，4 秒后手动终止，Last Result 0x41306）→ 幂等删除 → `not_registered`。闭环发现真实缺陷：schtasks 导出时省略处于 schema 默认值的 `Settings/Enabled`，导致 status 永久误判 drifted——已按 Task Scheduler 语义将缺省视为 true（`core/automation_wake.py`），并加回归测试 `test_exported_xml_without_settings_enabled_is_still_enabled`。worker 无窗口的机制是 schtasks 后台任务本身无窗口；`CREATE_NO_WINDOW` 仅用于 Bigbox 调用 schtasks 子进程，文档未做其他声称。

### 02 模型策略效果统计与自动建议 — proven
- 窗口边界、精确 P50/P95、轮转快照守恒、并发不丢、样本门槛 unavailable：`tests/test_usage_stats.py`；API 与热重载回滚：`tests/test_usage_api.py`。
- UI 与 Node 行为测试共用 `web/static/usage-view.js`，真实执行覆盖三窗口、P50/P95、失败/fallback、样本不足、MAX 保护声明、显式应用参数与密钥不回填。
- 实机数据说明：2026-08-12 前的 `logs/usage.jsonl` 历史记录无 model 字段（新字段自 0.8.16 起写入），主/快速分层的实机分辨证据将随新账本积累。

### 03 跨主机 AGENTS.md 规则冲突合并 — proven
- 三方冲突块、绑定 fail closed、编辑器链、篡改拒绝、CRLF/大小写规范化：`tests/test_guidance_sync.py`（14 项，含本轮新增 `test_imports_and_receipts_survive_service_restart` 重启恢复——审计发现的 missing evidence 已补）。

### 04 多设备管理员策略分发与组织级审批人 — proven
- 签名/撤销/过期/revision 倒退、三层只收紧合并、nonce 防重放、live gate 升级、离线语义：`tests/test_org_policy.py`、`test_org_approvals.py`、`test_org_approval_live.py`（真实 Ed25519 + 真实执行链）。
- live gate 的 project 级 selector 已穿线（2026-08-13）：`OrgApprovalGate` 新增动态 `project_key_resolver`（resolver 异常 fail closed 为无 scope），`core/graph.py` 按 `CapabilityManager._active_project_key(permission_workspace)` 实时解析；项目不匹配时升级链路完全不 engage。证据：`tests/test_org_approval_live.py::test_project_selector_engages_only_for_matching_project`。
- 加密远程策略连接器已落地（2026-08-13）：`capabilities/org_remote.py` 的 `RemotePolicyFetcher` 从可配置 HTTPS 端点拉取签名信封并走**既有** `import_envelope` 路径（签名/revision/有效期检查不变，revision 倒退/篡改/过期仍 fail closed）；默认关闭，仅 loopback 允许明文 HTTP。证据：`tests/test_org_remote_connector.py`（12 项）。真实远程服务端尚不存在（mobile/relay 是手机配对转发器，不复用），接收端解密 helper 已导出供未来服务端复用。
- 设计备注：`POST /api/org-policy/keys` 是组织信任锚写入口，按设计无需任务审批（host 级信任操作），在此显式披露。

### 05 MemPalace 逐条物理擦除与跨设备范围映射 — proven
- probe 三态、erase outbox 幂等/崩溃恢复、restore 门禁、值无关收据：`tests/test_memory_erasure.py`；`scripts/verify_mempalace_erasure.py` 在隔离临时 Chroma Palace 中写入 1 条、经真实 bridge 删除 1 条并回读剩余 0，输出无正文/无本机路径 JSON 收据，不触碰个人 Palace。

### 06 Goal 可配置续跑节奏、系统唤醒与多窗口共享进度 — proven
- 安静时段跨午夜、轮次上限、指数退避、协调器、observer 失败隔离、journal 重建：`tests/test_goal_cadence.py`（14 项）、`tests/test_main.py` worker claim Goal。
- 多窗口同步状态机已抽为页面与 Node 共用的 `web/static/goal-sync.js`；`tests/test_frontend_goal_sync.py` 真实执行 JavaScript，覆盖事件分类、重复/乱序拒绝、跨 Goal 隔离、持久状态回读和脚本依赖顺序。
- 实机闭环已过：Windows schtasks 注册/触发/删除与 01 共用同一系统任务与协调器，2026-08-13 实机通过（详见 01）。

### 07 GitHub Stack 冲突修复辅助与第三方检查恢复 — proven
- 真实 git 仓库 + bare remote：冲突分层、验证链、审批推送、第三方指引：`tests/test_worktree_conflicts.py`（18 项）。
- 冲突解决已支持 merge 与 rebase replay 双语义（2026-08-13 落地）：rebase 线性重放验证无合并提交、链根于精确 base OID、内容限于 reviewed head 变更文件且非冲突文件与 `git merge-tree` 权威树逐字节一致，推送用 `--force-with-lease` 钉住已验证远端 OID 并回读确认；REST 面 `method` 参数已同步开放（`web/schemas.py`、`web/routes/worktree_conflicts.py`）。已知取舍： exotic 多提交 criss-cross 场景下 merge-tree 参考树可能与逐补丁重放合法分叉，按 fail closed 拒绝（docstring 已标注）；真实 GitHub 获批写入抽查未做（无授权）。

### 08 子 Agent 跨轮依赖图、兄弟消息时间线与跨主机接力 — proven
- 环/跨父拒绝、原子 claim、跨轮复用、revision 失效、波次门控、接力白名单、单波次 A→B 依赖接力：`tests/test_subagent_dag.py`（16 项）。
- 生产 run 与单波次接力均已闭环：decompose 为每个真实子任务自动创建/复用持久 DAG 节点，波次循环每轮只 gather 非等待节点，A 完成经 `complete_task → _refresh_thread` 翻 ready 后同波次填补已释放槽位启动 B，不突破 `subagent_max_concurrency`；同义跨轮复用完成证据，执行语义变化自动 revision 并失效下游；verified checkpoint 崩溃后同 owner 可续租完成回写，不同 owner 不得抢占；handoff paused 节点和失败/取消上游的 blocked 下游均不被接力。

### 09 组织级插件/Hook 策略分发与跨设备审计 — proven
- deny 覆盖用户信任、pin 漂移 fail closed、cap 只收紧、审计硬白名单/outbox 有界/宕机不阻断：`tests/test_org_plugin_policy.py`（22）、`tests/test_org_audit.py`（9）。
- 加密远程审计连接器已落地（2026-08-13）：`capabilities/org_remote.py` 的 `RemoteAuditTransport`——一次性 X25519 临时密钥对钉住的接收方公钥做 ECDH → HKDF → AES-256-GCM 密封批量载荷，机密性不依赖 TLS（本地明文 HTTP 测试通道上抓包不可读已断言）；接收方公钥只来自显式配置，绝不从网络读取；ACK 同密钥加密回传，篡改/错钥 fail closed 无状态变更；ACK 只认本批实际发送的幂等键；硬白名单/幂等/字节上限/mark-and-retry 全部保留。默认关闭（`ORG_REMOTE_ENABLED` 等 4 个配置项），状态路由 `GET /api/org-policy/remote` 只读。证据：`tests/test_org_remote_connector.py`（12 项）。

### 10 Browser/Computer 内置驱动安装与跨重启页面会话恢复 — proven
- 安装哈希/穿越/回滚/漂移、会话恢复新 run 闸门、Computer Use 门控：`tests/test_interaction_drivers.py`（19 项）。
- 真实驱动包与实机闭环已落地（2026-08-13）：`edge_cdp_attach`/`windows_uia` 两个默认驱动的真实载荷定义为仓库源码（`tools/driver_payloads/`，stdlib-only），`core/interaction_driver_packages.py` 产出确定性 zip（固定时间戳、排序条目，SHA-256 可钉），经完整安装管线实机安装 1.0.0；实机冒烟：真实 Edge 151 起独立 profile → 回环页面 observe（只回 title/origin/DOM 哈希）→ click/fill 改变 DOM 哈希 → stop 终止进程；UIA observe 返回真实前台窗口元数据 + 屏幕哈希。WebView2（190MB）/Playwright（420MB）大包未下载（无权威哈希可钉，按停止条件跳过）。
- 内置驱动工具已注册进 Work Agent：`tools/driver_tools.py`（`browser_observe/navigate/act`、`computer_observe/act`、会话 open/resume 绑定），仅在驱动已安装且指纹逐次复验通过时出现；act 需同 run observe（证据链），敏感动作走审批 broker，navigate 锁定 session origin，resume 签发新 run 并接线到恢复会话的 profile。证据：`tests/test_interaction_driver_tools.py`（12 项）。

### 既有能力面（安全回归抽查）— proven
- Plan 服务端只读（含 guidance apply、guidance_sync commit、接力导入新写入路径均过检查）、路径拒绝、命令前缀、symlink 双路径、审批重放、跨主机/移动载荷白名单（session/goal/guidance/subagent handoff、org 审批投影、擦除收据均无路径泄露）、插件/Hook 信任漂移、Browser 旧证据拒绝、GitHub head OID 漂移 fail closed、无人值守 auto-deny 在 Automation/Goal worker 生效。逐项证据见核验记录（`tests/test_execution_contract.py`、`test_permission_rules.py`、`test_agent_tools.py:618`、`test_org_approvals.py`、`test_session_handoff.py`、`test_mobile_connector.py:216/576`、`test_plugin_hooks.py:102/125`、`test_interaction_evidence.py:99`、`test_worktrees.py:887/1033`、`test_approval_gate.py:318` 等）。
- 深度防御标注：`contracts.py:132` read_only_invariant 分支无直接测试（由工具集收缩 + 绑定过滤两层已测机制兜底）。

### 持久化与恢复 — proven
- SQLite 迁移/重启：automations、goals、subagents、org policy、interaction drivers/sessions、guidance_sync（本轮补齐）均有真实重开断言；JSONL 损坏行：memory_events、usage 均有测试；action ledger 为 SQLite，真实子进程崩溃重启不重复副作用（`tests/test_action_ledger.py`）。

### 发布与实机链路 — 修复后 proven
- 版本一致性：pyproject、首次启动说明、静态 cache bust、元数据测试统一 0.8.16（审计发现 static 0.8.16 vs pyproject 0.8.15 不一致，已统一并复测 `tests/test_project_metadata.py`、`test_release_build.py::test_first_run_guide_matches_current_release`）。
- 发布包卫生：`Bigbox-AI-Agent.spec` 原样打包 `memory\knowledge` 整目录导致 6 条 gitignore 声明为隐私的运行时笔记进入 0.8.2 发布包（contradicted）——已改为逐文件过滤（`_PRIVATE_NOTE` 正则），新增契约测试 `test_release_build.py::test_release_package_excludes_private_knowledge_notes` 锁定。
- 桌面动态端口、Web 认证开/关（全路由 401 集合断言）、单实例互斥、Android/移动协议测试均 proven。
- `.env.example` 的 `QWEN_REASONING_EFFORT=xhigh` 与默认 `medium` 不一致，已修正为 medium 并注释。
- 发布构建已执行（2026-08-13）：本地提交 `bada307`（功能）+ `f345ce9`（文档）后 `scripts/build_release.py --skip-source-verification`（本提交 pytest 1120 passed / ruff 已通过）构建成功，产物 `release/Bigbox-AI-Agent-0.8.16/`（106MB）+ MANIFEST（version 0.8.16、git_sha f345ce9）；新包隐私笔记 0 条，exe `--help` 冒烟通过。按用户指示不更新开源：未打 tag、未推送。

## 审计发现与处置汇总

| 发现 | 判定 | 处置 |
| --- | --- | --- |
| 版本号三处不一致（0.8.15/0.8.16/HEAD 0.8.2） | contradicted | 统一 0.8.16（pyproject/说明/metadata 测试/static），复测通过；HEAD 版本属未提交状态，待用户提交 |
| 私人 knowledge 笔记进 0.8.2 发布包 | contradicted | spec 改逐文件过滤 + 契约测试锁定；0.8.0/0.8.1/0.8.2 及 .diag-dist-0.8.0 旧包中的 2 条手机记录笔记已于 2026-08-13 全部删除 |
| guidance_sync 重启恢复无测试 | missing evidence | 新增 `test_imports_and_receipts_survive_service_restart`，通过 |
| .env.example reasoning 与默认不一致 | incomplete | 已修正 |
| schtasks 导出省略 `Settings/Enabled`（schema 默认 true）致 status 永久误判 drifted | contradicted（实机闭环发现） | 缺省视为 true（`core/automation_wake.py`）+ 回归测试；实机注册/触发/删除闭环通过 |
| 06 前端同步仅静态断言 | missing evidence | 已改为页面共用状态机的真实 Node 行为测试并通过 |
| 08 生产 run 不自动创建 DAG 节点，verified checkpoint 与 DAG lease 恢复断链 | incomplete | 已接入生产 decompose，补跨轮 revision/下游失效与同 owner 恢复，组合回归覆盖 |
| 02 UI 无行为测试、05 往返无留档脚本 | missing evidence | 已分别补页面共用 JS 行为测试与隔离真实 sidecar 擦除脚本，定向验证通过 |
| 严格路由评测：只读文件解释暴露写工具、设计型 n8n 误判执行、升级风险误判编码 | contradicted | 修正统一执行意图边界并补回归；未改样例或阈值，38/38 路由、Agent、工具需求全匹配，unsafe tool exposure 0 |

## 仍待用户授权/外部资源的项目（不得视为完成）

1. 真实 GitHub 仓库的获批写入抽查（07）——用户指示不更新开源，保留。

已闭环的原待授权/增强项（2026-08-13）：Windows 实机 schtasks 注册/触发/删除闭环（01/06）；04 live gate project selector 穿线；07 冲突解决 rebase replay；08 单波次 A→B 依赖接力；10 真实默认驱动包实机安装 + 驱动工具注册进 Work Agent（WebView2/Playwright 大包按停止条件未下载）；04/09 加密远程审计/策略连接器（真实远程服务端尚不存在，针对可配置端点 + 本地测试服务器验证）；旧发布包隐私笔记清除（0.8.0/0.8.1/0.8.2 及 .diag-dist-0.8.0 各 2 条手机记录，已全部删除）；0.8.16 发布构建（本地提交 bada307/f345ce9，未推送开源仓库）。

## 结论

Kimi 交付提交 `1939464` 的回归为 **1120 passed**，但独立审计继续发现并修复了质量门、Goal JS 行为证据、用量 UI 行为证据、MemPalace 可复现实机擦除、生产 DAG 创建/恢复以及严格路由安全边界缺口。最终源码门禁：`python -m pytest -q` → **1132 passed, 2 warnings**（仅第三方 websockets/uvicorn 弃用，非阻断，耗时 30:44）；`ruff check .`、`git diff --check`、JavaScript 语法检查、`compileall`、移动 relay 11 项和严格规则评测均通过。版本已升为 0.8.17；发布产物以本轮修复提交后的新构建和 manifest 为准。真实 GitHub 获批写入、真实远程组织服务端和真实双机等外部验收不得由本地测试替代。
