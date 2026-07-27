# Bigbox Agent 职责与边界

- 状态：当前已实现
- 最后核验：2026-07-26
- 事实来源：`agents/`、`core/router.py`、`core/graph.py`、`tools/defaults.py`

## Manager Agent（知知）

负责接收需求、理解目标并建立任务上下文。普通对话可由 Manager 直接处理；专业任务由
Router 分发。Manager 是协调入口，不应伪装成已经执行了专业工具操作。

## Knowledge Agent

负责 research 和 analysis，包括资料检索、事实核验、比较与推理。应区分事实、推断和
未知信息。项目事实优先采用 `memory/knowledge/`、当前代码和工具证据；MemPalace 历史
召回只作为辅助线索。

## Work Agent

负责 coding 和 automation，包括工作区文件、受控命令以及当前实际启用的委托工具。
写入和执行类工具主要提供给 Work Agent。是否具备 Codex、Factory、Kimi、Cursor 或
n8n 能力，以启动时实际注册的工具为准。

## Creative Agent

负责 writing、策划和创意生产。输出应直接可用，并在需要项目事实时使用 Context
Engine 提供的精选知识。

## Router 映射

| 任务类型 | Agent |
|---|---|
| conversation | manager_agent |
| research | knowledge_agent |
| analysis | knowledge_agent |
| coding | work_agent |
| automation | work_agent |
| writing | creative_agent |

## 共同执行规则

- Planner 生成可审计计划并判断是否需要工具证据。
- Verifier 检查工具证据、失败和完成条件，必要时重试一次。
- Finalize 汇总轨迹并持久化结果。
- Agent 名称记录来源，不作为 MemPalace 的房间过滤条件。
