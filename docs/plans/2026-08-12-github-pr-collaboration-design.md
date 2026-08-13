# GitHub PR 协作元数据与 fork 边界设计

日期：2026-08-12

## 目标

在现有受管 worktree PR 生命周期上补齐评审请求、标签和里程碑管理。所有写操作继续
经过普通外部动作审批与 worktree 动作账本，不引入 GitHub Token 存储或绕过 `gh` 登录态。

## 契约

- PR 读取增加 `reviewRequests`、`labels`、`milestone`、`headRepository`、
  `isCrossRepository` 和 `maintainerCanModify` 的有界公开投影。
- 协作修改必须携带用户刚查看的完整 head OID；执行前再次读取远端，head 变化即拒绝。
- reviewer、label 采用明确的新增/移除集合；同一值不能同时新增和移除。
- milestone 只能设置一个明确名称或明确清除，不能同时发生。
- reviewer、label、milestone 值不写动作参数或结果日志；日志只保存字段名、数量和布尔形状。
- 跨仓库 PR 可读，但在 head repository 尚未与一个明确的本机 Git remote 绑定前，更新、
  协作修改和合并全部 fail closed。当前阶段不根据相同分支名猜测 fork 身份。
- 不提供 admin、force 或权限提升选项；GitHub CLI 的实际仓库权限仍是最终外部边界。

## 验收

- gh mock 证明参数为分离 argv，没有 shell 拼接，且动作日志不含 reviewer/label/milestone 值。
- head 漂移、关闭 PR、冲突集合、非法名称和跨仓库修改均被拒绝。
- API 强制 `confirmed: true`，执行工具属于 external action 并只在明确协作意图时授权。
- 前端显示当前请求评审人、标签、里程碑和 fork 只读提示，修改前二次确认。
- 定向测试、静态检查和完整回归通过。
