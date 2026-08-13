# Goal 自动续跑与完成审计设计

## 目标与现状

Bigbox 已能持久化 Goal、暂停、恢复、记录运行和累计三次相同阻塞，但 Goal 运行结束后不会
自动启动下一轮。`GoalStore.complete()` 也没有接入图运行路径，因此“已完成”只能存在于单元
测试，不能成为真实 Agent 结果。目标是让活跃 Goal 在同一任务内持续推进，同时保持会话、
Plan/Build、任务权限、审批、Checkpoint 和用户停止语义不变。

## 方案选择

第一种方案是为每个 Goal 创建隐藏 Automation。复用调度器很快，但 Goal 的暂停、完成、阻塞
和 Automation 的周期、重试、通知会形成两套相互覆盖的状态，不采用。第二种是在前端收到一轮
结束后自动再次发送“继续”。它依赖页面在线，重启和多窗口会重复运行，不采用。第三种是在
GoalStore 中增加持久续跑控制面，由应用生命周期拥有一个轻量 worker，以数据库 claim 和租约
串行唤醒正常图路径。该方案与会话事实源分离、重启可恢复，也能共享现有权限链，采用。

## 持久状态与 claim

Goal 增加 `auto_continue`、`continuation_status`、`next_continue_at`、`lease_until`、
`continuation_run_id`、`continuation_round`、`no_progress_streak` 和 `last_progress_sha256`。
创建目标后给首轮交互留出短暂窗口；正常图运行结束会重新安排下一轮。Worker 只 claim 状态为
active、auto_continue=true、已到期且租约为空或过期的目标，并在一个事务中写 running、run ID
和租约。应用启动把遗留 running 恢复为 queued 并记录事件。

同一任务仍必须通过 MessageQueue 的 idle claim；有聊天、排队消息或恢复运行时只延期，不并发。
续跑使用原任务的项目上下文、协作模式和任务权限，创建新的 run ID，并使用 auto-deny Broker。
因此无人值守轮次不能批准风险操作；需要审批会形成可解释的阻塞，等待用户回到任务处理。

## 完成与无进展审计

每轮结束后，GoalCompletionAuditor 只读取目标、成功标准、Verifier 结果和结构化执行证据。云端
决策模型可返回 complete、continue 或 blocked，以及每条成功标准对应的证据索引。运行时重新
验证：Verifier 必须完成、每条标准必须至少引用一个真实索引、所有索引必须存在，才允许调用
`GoalStore.complete()`。解析失败、本地模式或证据不足统一回退 continue，绝不凭回复措辞完成。

每轮将状态、证据指纹和审计结论写入追加事件。相同进展指纹连续三轮且审计仍要求继续时，转为
blocked，原因固定为“连续三轮没有新的可验证进展”。用户 resume 会开启新的 block epoch、清空
无进展计数并重新排队。明确外部依赖仍复用现有三次相同阻塞规则。

## 生命周期和界面

RuntimeContainer 在图启动后启动 GoalContinuationWorker，关闭时先停止 claim、取消 worker 持有的
运行，再关闭 runtime。运行时热切换不让 worker 持有旧 generation；每一轮都单独取得 execution
lease。暂停、清除或删除任务会取消该 Goal 当前 continuation run，旧完成回调因 run ID/lease
不匹配不能覆盖新状态。

Goal 进度条增加“自动续跑/暂停”“第 N 轮”“等待本轮结束/等待用户处理”状态。事件接口返回
claim、deferred、audit、completed 或 no_progress_blocked 记录；不新增隐藏会话。用户手动发送消息
仍是同一目标的一轮，也会重置或推进续跑状态。

## 验收

- 两个 worker 竞争时同一 Goal 只有一个 claim；同任务聊天繁忙时延期而不并发。
- 正常关闭和崩溃遗留 running 均可恢复；旧 run 回调不能提交新租约。
- 自动轮次继承项目、模式、任务权限并自动拒绝审批，不扩大 ToolGrant。
- 证据不全、索引伪造、Verifier incomplete 和本地 fallback 都不能完成 Goal。
- 所有标准有真实证据时 Goal 自动 complete；相同无进展三轮后 blocked，resume 开新 epoch。
- 暂停/清除取消活跃续跑；UI、API、重启测试及全量回归通过。
