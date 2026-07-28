# Runtime Generation 与事务化配置设计

**日期：** 2026-07-28
**状态：** 已确认，进入实现

## 目标

配置保存必须具备事务语义：新配置只有在候选 Runtime
成功构建并启动后才成为当前配置；失败时继续使用旧配置和可工作的旧 Runtime。
正在执行的任务不能因为配置保存或能力变更被中途关闭。

## 方案选择

采用“单活 Runtime + generation + 空闲时原子切换”：

- 每个成功启用的 Runtime 都有单调递增的 generation。
- Chat 和 AG-UI 执行通过 lease 绑定到取得时的 Runtime。
- 用户主动保存模型或集成配置时，如果仍有 lease，返回 `409 RuntimeBusy`，
  不修改内存配置和 `.env`。
- 权限、Skill、MCP 等已先持久化的内部重建请求，如果仍有 lease，则标记为
  deferred；最后一个 lease 释放后完成重建。
- 空闲切换顺序为：排空派生后台任务、关闭旧 Runtime、构建并启动候选 Runtime、
  原子替换 `.env`、更新内存配置、发布新 generation。
- 候选构建、启动或持久化失败时，关闭候选 Runtime，并从旧配置重新构建旧
  generation 的可工作 Runtime。

不采用同时运行两个完整 Runtime。当前 AgentGraph 拥有 MemPalace Outbox
worker、checkpoint、ActionLedger 和 MCP bridge 等生命周期资源；并行运行会产生
重复消费、共享数据库竞争和重复连接风险。长期如需无等待热切换，应先把这些资源
抽成进程级共享服务。

## 组件

`RuntimeContainer` 负责 generation、切换锁、lease 计数、deferred rebuild
和回滚。它公开只读诊断状态，但不暴露密钥或完整配置。

`EnvFileTransaction` 在 `.env` 同目录创建临时副本并应用所有键值，最后使用
原子替换一次提交。未提交或异常时删除临时文件。

配置路由先基于当前 `Settings` 深拷贝生成候选配置，完成全部校验后调用
`RuntimeContainer.apply_settings()`。只有容器确认候选 Runtime 健康后才提交
环境文件并把候选字段复制回原有 `Settings` 对象，以保持现有依赖注入闭包有效。

`RunRegistry` 保存每个流式 run 对应的 Runtime 和 generation。停止、审批和状态
查询优先访问该 run 绑定的 Runtime，避免 generation 切换后误操作新 Runtime。

## 状态与错误

诊断状态包含：

- `generation`
- `phase`: `ready`、`switching`、`deferred` 或 `error`
- `active_leases`
- `pending_rebuild`
- 最近一次切换的结果、原因和 generation

错误分类：

- `RuntimeBusyError`: 有活动任务，用户配置未保存，HTTP 409。
- `RuntimeApplyError`: 候选 Runtime 或持久化失败，HTTP 503；响应只包含安全错误
  类型和通用信息，不包含密钥。
- 回滚本身失败时进入 `error`，保留诊断信息并阻止把失败候选发布为当前 Runtime。

## 验证

单元测试覆盖：

1. 成功切换 generation。
2. 相同配置跳过重建。
3. 活动 lease 阻止配置保存且不关闭旧 Runtime。
4. 候选启动失败后恢复旧配置 Runtime。
5. 内部 reset 在活动任务期间 deferred，并在最后一个 lease 释放后重建。
6. `.env` 多键原子提交和异常清理。
7. RunRegistry 将审批、停止和状态路由到 run 绑定的 Runtime。

随后执行配置路由、Chat/AG-UI、能力管理和现有安全回归测试，再运行全量 pytest、
Ruff 与 compileall。
