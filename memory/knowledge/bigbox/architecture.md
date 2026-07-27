# Bigbox 当前架构

- 状态：当前已实现
- 最后核验：2026-07-26
- 事实来源：`main.py`、`core/graph.py`、`context/engine.py`、`memory/memory.py`、
  `memory/mempalace.py`、`web/app.py`

## 定位

Bigbox 是面向单个个人用户的本地 AI Agent 系统。当前优先保证单机、可审计、可降级，
不为尚不存在的多用户和多主机并发提前引入复杂基础设施。

## 主运行链路

请求依次经过 Manager、Router、Planner、专业 Agent、Verifier 和 Finalize。Router
把任务分为 conversation、research、coding、writing、analysis 或 automation，并选择
Manager、Knowledge、Work 或 Creative Agent。LangGraph 负责编排和状态传递。

## Context Engine

每次专业 Agent 调用前，Context Engine 在字符预算内按顺序组装：

1. 当前任务状态；
2. MemPalace 的核心身份与经历；
3. 当前 thread 的近期消息；
4. 用户画像；
5. MemPalace 历史语义召回；
6. `memory/knowledge/` 精选知识命中；
7. 近期工具结果。

会话状态保存在 `memory/data/sessions/`。AG-UI thread ID 是会话标识。默认字符预算
为 24,000，低优先级层在超出预算时被截断。

## 记忆与知识分层

- `memory/data/conversations.jsonl`：权威、可审计的原始对话记录。
- `memory/mempalace_inbox/` 与 `memory/mempalace_outbox/`：供侧车异步索引的持久队列。
- MemPalace wing `bigbox-personal`：历史对话的语义召回和核心记忆。
- `memory/knowledge/`：人工确认、可维护、可引用的项目与领域知识。

MemPalace 失败时，正常任务和本地 JSONL 记录仍必须继续。历史对话不是权威知识，不能
仅因语义命中就覆盖当前代码、配置或已接受决策。

## 接口与客户端

- CLI：交互或单次执行。
- Desktop：本地桌面窗口，生命周期内管理 Web 服务。
- Web Console：FastAPI 接口和 AG-UI SSE 事件流。
- 移动端：通过现有配对与远程接口接入。

## 当前边界

- 本地 JSON/JSONL 适合当前单用户进程，不承诺多主机写入一致性。
- PostgreSQL 和 Qdrant 保留扩展配置，但不是当前必需运行依赖。
- n8n 仅在配置 Webhook 后作为外部自动化工具使用，不参与核心记忆闭环。
