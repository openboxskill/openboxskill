# Bigbox 知识库索引

这里存放经过整理、可以直接作为 Agent 依据的项目知识。原始对话不会因为被 MemPalace
索引就自动成为知识；只有经过确认、去重和维护的内容才进入本目录。

| 分类 | 内容 | 入口 |
|---|---|---|
| 架构 | 运行链路、上下文、存储和边界 | [bigbox/architecture.md](bigbox/architecture.md) |
| Agent | Agent 职责、路由和工具权限 | [bigbox/agents.md](bigbox/agents.md) |
| 配置 | 环境变量、默认值和安全要求 | [bigbox/configuration.md](bigbox/configuration.md) |
| 决策 | 已接受的关键架构决定 | [bigbox/decisions/INDEX.md](bigbox/decisions/INDEX.md) |
| 运维 | 启动、验证、故障定位和恢复 | [bigbox/operations.md](bigbox/operations.md) |
| 金融 | 金融研究与工程规则 | [finance/index.md](finance/index.md) |
| AInews 架构 | 采集管线数据流、模块职责、外部依赖 | [ainews/architecture.md](ainews/architecture.md) |
| AInews 决策 | 零框架 + 纯正则 RSS 解析 | [ainews/decisions/0001-zero-framework.md](ainews/decisions/0001-zero-framework.md) |
| AInews 模式 | 多源聚合 + 评分 + 去重 | [ainews/patterns/multi-source-aggregation.md](ainews/patterns/multi-source-aggregation.md) |
| AInews 模式 | AI 摘要/翻译/深度文章管线 | [ainews/patterns/ai-content-pipeline.md](ainews/patterns/ai-content-pipeline.md) |
| AInews 运维 | 日常操作、微信发布、定时任务、故障排查 | [ainews/operations.md](ainews/operations.md) |

## 收录标准

- 必须有明确来源，优先来自当前代码、配置、测试和已接受 ADR。
- 区分"当前已实现""计划中"和"历史背景"，不得把设计草案写成现状。
- 不保存 API Key、Token、密码、Cookie 或个人敏感信息。
- 每篇文档应有维护范围、事实依据和最后核验日期。
- 变更代码或配置后，应同步更新对应知识文档和索引。

## 检索策略

Context Engine 并行使用两类来源：

1. `memory/knowledge/`：递归关键词检索，返回带路径、标题、分数和来源的精选知识。
2. MemPalace：对历史对话做语义召回，作为可能相关的经历和上下文。

两类结果在提示词中保持独立。精选知识优先用于回答项目事实；历史对话只能作为线索，
需要与当前代码或知识文档互相验证。
