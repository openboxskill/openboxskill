# Qwen3.8 主 Agent 设计

Qwen Token Plan 通过 OpenAI 兼容协议接入 LangChain `ChatOpenAI`。默认
`LLM_PROVIDER=auto` 优先选择 Qwen，其次 OpenAI，最后本地模式。Token Plan 使用独立
Base URL，不能与按量付费 DashScope 地址混用。

`qwen3.8-max-preview` 作为主要推理模型，Manager 在 Router 前真实调用模型分析需求，
专业 Agent 随后复用同一 provider 完成执行。模型始终开启思考，推理力度由
`QWEN_REASONING_EFFORT` 控制。所有密钥只从 `.env` 或进程环境读取，模板和源码不保存
真实值。
