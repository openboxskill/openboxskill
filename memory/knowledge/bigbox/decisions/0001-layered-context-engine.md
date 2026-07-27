# 决策：使用分层 Context Engine

- 状态：Accepted
- 日期：2026-07-26
- 原始 ADR：`docs/adr/0001-context-engine.md`

## 决定

在进程内使用 Context Engine 统一选择和预算任务状态、近期消息、用户画像、长期记忆、
精选知识和工具结果。LangGraph 保持编排职责，MemPalace 保持长期语义记忆职责。

## 原因

浏览器状态无法保证重启恢复；发送全部历史会导致成本和延迟无界增长；当前个人部署
无需立即引入 PostgreSQL 和 Qdrant。

## 后果

会话可以恢复，上下文大小可观测且有界；字符预算只是 Token 的近似，多主机并发仍不在
当前保证范围内。
