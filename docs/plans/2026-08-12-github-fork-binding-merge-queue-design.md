# GitHub fork remote 绑定与 merge queue 设计

日期：2026-08-12

## 目标

把跨仓库 PR 从“可读、写入 fail closed”升级为可验证的安全写入，并支持真正要求
merge queue 的目标分支。继续复用已登录的 GitHub CLI，不存储 Token，不提供 admin、
force 或队列绕过能力。

## fork 身份契约

- `remote` 始终表示 PR base repository 对应的本机 Git remote。
- `head_remote` 表示 PR head repository 对应的另一个明确 Git remote；跨仓库写入必填。
- 服务端从两个 remote 的实际 GitHub URL 推导仓库身份，不接受客户端直接声明 owner/repo。
- PR 首次读取仍按受管分支解析；一旦取得 PR number，执行前必须按 number 重读。
- 每次写入同时校验 PR number、受管分支、head repository、base repository 和完整 head OID。
- 同仓库 PR 由 base remote 隐式完成 head 绑定；错误或非 GitHub head remote 一律拒绝。
- 动作日志可记录 remote 名、仓库身份和 SHA，但不记录 PR 正文、协作者、标签或里程碑值。

## merge queue 契约

- 入队前读取 `repos/{repo}/rules/branches/{base}` 的聚合规则，并要求存在活动
  `merge_queue` 规则；接口不可读、返回损坏或规则不存在均 fail closed。
- 入队允许检查尚未完成，由 GitHub merge queue 等待必要检查；草稿、请求修改、
  review required、head 漂移和未绑定 fork 仍拒绝。
- 调用 GitHub GraphQL `enqueuePullRequest`，传 PR Node ID 与 `expectedHeadOid`；不使用
  `gh pr merge`、auto merge、普通合并策略或 admin 绕过。队列的合并策略由仓库规则决定。
- 入队后按 PR number 重读并查询 `mergeQueueEntry`；仅 `autoMergeRequest` 不算成功。
- 出队调用官方 `dequeuePullRequest`，执行前再次校验 PR/head/fork 绑定和当前队列条目，
  执行后要求 `mergeQueueEntry` 消失；head 不一致时禁止 mutation。
- 入队、出队是两个独立 external 工具，分别需要明确意图与审批；Plan 模式均不可用。

## 验收

- fork 的读取、未绑定拒绝、错误 remote 拒绝、正确双 remote 写入和 head 漂移都有测试。
- queue 规则缺失/损坏、评审阻断、真实入队、真实出队、head 竞态和 mutation 后置
  状态不成立都有测试。
- 队列 mutation 锁定 PR Node ID/完整 head，不经过普通合并、admin 或 force；所有拒绝均
  留下值无关失败审计。
- API 强制完整 SHA 与 `confirmed: true`；Plan 模式保持只读。
- 前端显示 base/head remote、绑定和真实队列状态；fork 未绑定时禁用写入，入队/出队均
  二次确认。
- 定向、浏览器和完整回归通过。
