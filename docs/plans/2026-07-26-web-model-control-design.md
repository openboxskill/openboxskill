# Web 模型控制设计

控制台增加右侧模型控制舱，支持 provider、模型 ID、推理力度、温度和可选新 Key。
配置写入项目 `.env`，读取接口只返回 Key 是否存在。空 Key 不覆盖原值，API 响应和日志
不包含 Key。

保存成功后 `RuntimeContainer` 在锁保护下丢弃旧 LangGraph；下一次状态或对话请求惰性
创建新运行时。Qwen3.8 温度最低 0.6，provider 与 reasoning effort 使用白名单校验。
