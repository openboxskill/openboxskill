# 子 Agent 权限落实与运行控制设计

## 问题

现有并行子任务会持久化父任务权限快照，但调用子 Agent 时只传入共享审批 Broker，未传入
父任务的 Plan/Build、任务级权限规则及 worktree 根目录映射。数据库记录与实际执行边界不一致。
子 Agent 的消息接口也只有只读审计，用户不能在运行中补充指令、暂停或取消单个子任务。

## 边界

- 子 Agent 永远只能继承父任务的权限快照，不能自行扩大 roots、命令、工具或审批模式。
- 父任务取消仍取消全部子任务；单个子任务取消只终止该子任务，父任务继续收敛其他结果并
  明确标记整体 incomplete。
- 暂停只在模型/工具调用之间的安全边界生效。请求发出但尚未到达边界时显示
  `pause_requested`，不能声称已经冻结外部调用。
- 运行中消息在子 Agent 下一安全边界消费。每条消息记录 `consumed_at`；未消费消息不能伪装
  成已交付。
- 进程重启不能恢复调用栈。遗留 `running`、`pause_requested`、`paused` 或 `cancelling`
  一律成为 `interrupted`，绝不伪造继续运行。

## 运行控制

`SubagentControlRegistry` 只保存当前进程中的 asyncio task、loop 和暂停 gate；不保存权限值。
`SubagentStore` 保存权威控制状态和消息消费状态。API 先原子写 durable intent，再向当前
registry 发信号；即使进程在两步之间崩溃，重启也会把非终态子任务标成 interrupted。

单子任务取消先写 `cancelling`，再取消对应 asyncio task。并行节点只在 durable 状态确实为
`cancelling` 时吞掉该 task 的 CancelledError，并落为 `cancelled`；否则按父任务取消继续向上
传播。这样不会把应用关闭或父任务停止误判为用户取消某一个孩子。

暂停先写 `pause_requested`。子任务完成一次模型/工具调用后确认暂停并写 `paused`，等待 gate；
resume 写回 `running` 并打开 gate。cancel 可覆盖 pause_requested/paused。终态操作幂等返回，
非法反向转换返回冲突。

## 消息与收敛

用户或父任务只能向 pending/running/pause_requested/paused 子任务追加 instruction。子 Agent
每轮前后拉取尚未消费的 instruction，将它们和上一轮有界结果加入下一轮 directive，并原子
标记 consumed。每轮写一条不含无界正文的 progress 消息供父任务/UI 查询。到达验证通过时，
只有确认不存在未消费指令才可 finish，避免“刚发消息但孩子同时完成”的竞态。

## 验收

- 并行子 Agent 的真实 `arun` 参数包含父 Plan/Build、任务规则和 worktree alias。
- 单孩子取消不取消兄弟；父结果为 incomplete，并保留 cancelled 证据。
- pause_requested 在安全边界变 paused，resume 后继续；cancel 可终止 paused 子任务。
- 运行中 instruction 被消费并影响下一轮；终态消息被拒绝，竞态消息不会丢。
- 重启后的所有非终态控制状态均变 interrupted。
- API、SSE/UI、权限回归和全量测试通过。
