# Bigbox 配置说明

- 状态：当前已实现
- 最后核验：2026-07-26
- 事实来源：`config/settings.py`、`.env.example`

配置由环境变量和仓库根目录 `.env` 加载，环境变量名不区分大小写。真实密钥不得写入
知识库、日志或提交到 Git。

## 模型

- `LLM_PROVIDER`：`auto`、`qwen`、`openai`、`local`；默认 `auto`。
- `QWEN_*`：Qwen Token Plan 的端点、模型、推理力度和温度。
- `OPENAI_*`：OpenAI Key、模型和温度。
- `auto` 优先使用可用的 Qwen，其次 OpenAI，最后回退本地模式。

## Context Engine

- `CONTEXT_MAX_CHARACTERS`：默认 24000。
- `CONTEXT_RECENT_MESSAGES`：默认 12。
- `CONTEXT_LONG_TERM_LIMIT`：MemPalace 历史召回默认 5。
- `CONTEXT_KNOWLEDGE_LIMIT`：精选知识命中默认 3。

## 记忆

- `BIGBOX_MEMORY_DIR`：默认 `memory/data`。
- `MEMORY_BACKEND`：`auto`、`local` 或 `mempalace`。
- `MEMPALACE_WING`：默认 `bigbox-personal`。
- `MEMPALACE_PYTHON`、`MEMPALACE_COMMAND`：隔离侧车位置。
- `MEMPALACE_BACKGROUND_INGEST`：默认启用后台 Outbox 消费。
- `MEMPALACE_TIMEOUT_SECONDS`：单次侧车命令超时。
- `MEMPALACE_SHUTDOWN_TIMEOUT_SECONDS`：退出时等待后台任务的上限。

## 工作区与工具

- `AGENT_WORKSPACE`：默认 `.`；发布目录启动时会向上识别源码根。
- `ENABLE_COMMAND_TOOLS`：受控项目命令。
- `ENABLE_CODEX_TOOL`、`ENABLE_FACTORY_TOOL`、`ENABLE_KIMI_TOOL`、
  `ENABLE_CURSOR_CLOUD_TOOL`：对应委托工具开关。
- 工具开关不等于工具一定可用；还要满足本机 CLI 或 API 凭证条件。

## 外部扩展

- `DATABASE_URL`、`QDRANT_URL`：为后续适配保留，当前核心流程不依赖。
- `N8N_WEBHOOK_URL`：只有需要调用既有 n8n 工作流时才配置。
- `WEB_HOST` 默认 `127.0.0.1`。未配置认证、HTTPS 和限流时不要监听公网地址。
