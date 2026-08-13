# PR head 更新、队列优先级与批量 Review 编排设计

日期：2026-08-12

## 目标

在现有受管 worktree、fork 双 remote 绑定和 merge queue 生命周期上补齐三项交付能力：

1. 用 GitHub 官方 `updatePullRequestBranch` 更新 PR head，支持 merge/rebase，并锁定执行前
   完整 head OID。
2. 入队时显式选择普通顺序或 `jump` 到队首，并以真实 `mergeQueueEntry.jump` 作为后置条件。
3. 对一组明确选择的受管 PR 批量读取状态、请求评审人和管理标签/里程碑；每项独立重读、
   校验、审计和返回结果，不声称 GitHub 外部写入具有跨 PR 事务性。

## 方案选择

- 直接包装 `gh pr update-branch`：命令简单，但不直接暴露 GraphQL mutation 回执，难以把 PR
  Node ID、expected head 和返回 head 绑定成一条可验证链路。
- 持久化批量交付作业：适合无人值守重试和大型发布，但会引入新的作业状态机、取消和恢复
  语义，超出当前能力面的必要范围。
- 官方 GraphQL 单项 mutation + 有界批量 facade：单项操作保持严格安全契约，批量层只负责
  编排并明确逐项成功/失败。采用此方案。

## head 更新契约

- 服务端按受管分支找到 PR，取得 PR number/Node ID 后在 mutation 前按 number 重读。
- base/head repository 必须继续匹配本机 Git remote；fork 未绑定或错绑 fail closed。
- 请求必须携带完整 `expected_head_oid`，并与重读结果相同。
- PR 已进入 merge queue 时拒绝更新，要求先显式出队，避免 GitHub 隐式改变队列生命周期。
- 调用 `updatePullRequestBranch(input:{pullRequestId,expectedHeadOid,updateMethod})`，只允许
  `MERGE` 或 `REBASE`。
- mutation 返回 PR number/head，随后再次按 number 完整读取；PR 身份不变且新 head 与
  mutation 回执一致才成功。新旧 head 相同返回未改变，不伪报更新。
- 本机 worktree 不自动 reset/rebase；若远端 PR head 已变化，回执显式标记本机 head 是否落后。

## 队列优先级契约

- `priority=normal` 对应 `jump:false`，`priority=front` 对应 `jump:true`。
- front 是高影响外部动作，仍复用 always-approval 的入队工具，并在 UI 单独确认。
- 队列查询公开 `jump`；mutation 后要求真实条目的 `jump` 与请求相符。
- 已在队列中的 PR 不通过自动出队/重入改优先级；用户必须显式出队后重新入队。

## 批量编排契约

- 每批 1-20 个唯一 worktree；每项显式携带 base remote、可选 head remote 和 reviewed head。
- 批量读取逐项返回 `succeeded/failed`，一个 PR 的认证或网络失败不吞掉其他结果。
- 批量协作写入复用单 PR `update_pull_request_collaboration`，因此每项仍会重读 PR、校验
  fork/head、执行独立 GitHub 请求并写值无关审计。
- 响应公开成功数、失败数和逐项错误，不提供 rollback 假象；重试时用户可只提交失败项。
- Plan 模式只允许批量读取；批量写入是独立 external 工具并强制审批。

## 验收

- 单测覆盖 head 漂移、fork 错绑、队列中拒绝、merge/rebase mutation、回执不一致和本机
  head 落后标记。
- 队列测试覆盖 normal/front、真实 jump 后置条件不一致和禁止隐式重新排序。
- 批量测试覆盖去重/上限、混合成功失败、逐项 SHA 约束、审计和 Plan/Build 工具边界。
- API schema 强制完整 SHA 与 `confirmed:true`；前端显示 head 更新方式、队列优先级和批量结果。
- 定向测试、全量测试、静态检查及真实浏览器渲染全部通过。
