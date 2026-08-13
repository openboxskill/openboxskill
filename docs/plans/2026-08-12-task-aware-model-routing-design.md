# 任务感知模型路由设计

## 目标

在不降低自主执行与验收质量的前提下，减少简单任务的响应延迟和 Token 成本。模型选择必须改变真实调用实例，并留下不含提示词的运行证据。

## 策略

- `quality`：所有任务使用主模型。
- `balanced`：仅短对话和无需工具的创作使用快速模型。
- `performance`：除安全保护场景外优先快速模型。

以下场景无论策略如何都锁定主模型：活动 Goal、验证重试、第二轮及以后执行、上下文达到预算 65% 或已截断、编码/自动化、Build 模式工具执行。

## 调用一致性

主 Agent 和最终回复消费同一次 `ModelSelection`。会话总结固定使用快速模型；受保护任务的复杂 Verifier 和 Goal 完成审计使用主模型。Provider 故障仍进入原有熔断和跨 Provider fallback 链。

## 证据

每次选择包含 policy、tier、model、provider、reason_code、protected 和 context_ratio，并进入 `model_selected` 运行事件、最终结果元数据和用量 JSONL。配置中心支持热重载，旧客户端不提交策略字段时保持当前配置。
