# Automation 与任务会话串行化设计

## 问题

计划任务虽然复用 AgentGraph 和 auto-deny 审批，但没有取得同任务 MessageQueue 所有权，也未
注册 RunRegistry。它可与人工聊天或 Goal 自动轮次并发写同一个 Session；应用关闭和 run cancel
也不能统一定位该运行。普通失败重试还会把“任务当前繁忙”错误计入失败次数。

## 方案

Automation claim 后，执行器先用 `begin_run_if_idle(thread_id)` 原子取得任务所有权。繁忙时抛出
专用 `AutomationThreadBusy`，Scheduler 调用 `defer_run`：当前 run 记为 deferred，稳定
execution_id 保留，retry_count 不增加，next_run_at 移到短暂延迟之后。它不是失败，也不发送失败
通知。

取得所有权后，Automation 使用 execution_id 注册 RunRegistry，绑定 cancellation event 和当前
asyncio task，取得 execution lease，再调用普通图。项目上下文、项目默认/用户覆盖的 Plan-Build、
任务权限 revision、checkpoint 和 auto-deny Broker 都保持原路径。结束时先移除 live run、释放
runtime lease，再通过容器的共享 drain 执行运行期间排入的用户消息。

自动生成的输入消息继续写入权威 Session，但带 automation_id，并在 UI 显示为 AUTOMATION，
不能伪装成用户本人发言，也不能成为自动任务标题来源。

## 验收

- 同任务人工聊天、Goal 和 Automation 任意两者都不能并发。
- 繁忙只产生 deferred run，不消耗 retry，不发送失败通知；空闲后复用 execution_id 执行。
- 运行期间排入的用户消息在 Automation 结束后按 FIFO 执行且不丢失。
- Automation 可通过统一 RunRegistry 取消，关闭时由应用生命周期回收。
- Session/UI 清楚标识自动输入；API、重启和全量回归通过。
