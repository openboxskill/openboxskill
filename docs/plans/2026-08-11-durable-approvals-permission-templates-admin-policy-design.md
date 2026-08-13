# 持久审批恢复、权限模板与管理员策略设计

## 目标

补齐三项互相依赖的权限生命周期能力：应用中断后能安全发现并恢复待审批任务；用户可以把
常用任务收缩规则保存为模板并应用到另一个空闲任务；部署管理员可以提供一个普通用户接口
无法修改或放宽的最外层策略。Session JSON/JSONL 仍是会话事实源，审批库只记录安全控制面
状态，不保存消息、工具参数或规则原文。

## 方案比较

审批恢复有三种方案。直接持久化“已批准”并在重启后继续执行最方便，但进程、页面和参数
状态已经变化，可能重放危险副作用，不能采用。只展示“审批已丢失”最安全，却没有恢复路径，
不满足任务连续性。采用节点边界重放：持久化值无关的中断审批索引，启动时把遗留运行标记
为 recoverable；用户显式点击恢复后以原 run ID 恢复 LangGraph 节点，模型重新生成工具调用，
系统重新执行完整 ToolGrant、任务、管理员、全局规则和动作账本检查，并生成新的实时审批。
旧审批永远不能在重启后直接批准。

权限模板可直接复制 Session metadata，也可建立独立模板库。前者无法跨任务发现和管理，采用
独立 SQLite 模板库。模板只保存任务级 roots、禁止/只读路径和命令前缀；保存、更新和应用时
都重新走当前全局及管理员授权校验。模板不能保存 Plan/Build、一次性例外、审批结果或工具
参数。应用只允许空闲且无 recoverable run 的任务，并生成新的 revision。

管理员策略采用部署指定的只读 JSON 文件，而不是写入用户 capabilities.json。没有配置路径时
该层为 inactive；配置了路径但文件丢失、格式错误或规则非法时 fail closed。普通权限 API 和
模板 API 都只能看到有效合并结果，不能写管理员文件。

## 持久审批恢复

`ApprovalStore` 使用 `BIGBOX_MEMORY_DIR/approvals.sqlite`，记录 approval ID、run ID、thread ID、
tool-call hash、工具名、风险、审批种类、无值摘要、状态和时间。它不保存 arguments_preview。
Broker 创建请求前写 pending，批准、拒绝、超时、用户取消分别原子更新。正常应用关闭先将
仍 pending 的记录改为 interrupted，再取消运行；异常退出留下的 pending 在下次 Store 初始化时
同样转为 interrupted。

Checkpoint 启动时把有节点快照的遗留 running run 调整为 recoverable，无快照的标为 failed。
`GET /api/approvals` 同时返回实时 pending 和可恢复 interrupted。恢复接口要求审批状态 interrupted、
run 状态 recoverable、任务无活跃运行，并核对 thread/run 归属；随后将旧记录标为 resume_requested，
以原 run ID 启动 AG-UI SSE 恢复。恢复运行重新弹出的审批拥有新 approval ID。恢复失败不会把旧
审批变成 approved，用户可从运行状态和历史看到失败。

## 管理员策略合并

管理员策略字段为 `allowed_roots`、`denied_paths`、`read_only_paths`、`allowed_commands`、
`denied_commands`、`max_command_mode`、`manager_access_allowed` 和可选 `forced_execution_owner`。
合并顺序为管理员最大边界 → 用户全局策略 → 任务策略 → ToolGrant/Plan → 审批。

- roots 取用户 roots 与管理员 allowed_roots 的目录交集；工作区只有在管理员允许时才保留。
- denied/read-only 规则取并集，管理员规则的 scope 标为 admin，不能申请任务例外。
- allowed command 前缀取交集；较长且同时被两边前缀覆盖的前缀保留。
- denied command 取并集，command mode 取更严格等级。
- manager access 只能从 true 收紧为 false；forced owner 生效后用户不能改写。
- 管理员配置损坏时文件、命令、委派、MCP 和 Git 全部封锁，状态页明确显示 fail closed。

运行时工具和模拟器使用同一有效策略。用户权限保存接口验证用户原始输入，但返回管理员合并
后的有效状态及 `admin_policy` 摘要；审计只记录计数和 SHA-256。

## 模板与界面

模板 API 支持列表、创建、更新、删除、应用。名称 1–80 字符且同用户唯一；规则复用现有
normalize 函数和敏感 token 拒绝逻辑。删除模板不影响已应用任务。应用时复制并重新规范化，
不会建立后续联动。

权限页增加管理员策略只读状态、模板保存/应用/删除，以及“中断的审批”卡片。恢复卡明确说明
旧审批不会被继承，恢复后必须重新批准；审批参数只有新实时卡片才显示。管理员策略不提供编辑
控件，只展示是否启用、revision、规则数量和封锁状态。

## 验收

- 正常关闭和模拟崩溃后的 pending 均变成 interrupted，参数预览未写入 SQLite。
- 遗留 running checkpoint 正确分为 recoverable/failed；恢复使用原 run ID 并产生新审批 ID。
- 旧批准、旧参数和旧审批 ID不能直接执行；用户取消、超时和自动任务不可恢复为批准。
- 模板跨任务、重启和分叉可用；应用时受当前管理员/全局边界约束，忙碌任务拒绝修改。
- 管理员 roots、deny、readonly、allowlist、command mode、manager access 与 owner 每项都只能收紧。
- 管理员文件损坏 fail closed，用户 API、模板、任务例外、模拟器和运行时都不能绕过。
- API、UI、真实进程重启、定向测试和全量回归全部通过。
