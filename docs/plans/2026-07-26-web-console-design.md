# Bigbox Web Console 设计

采用 FastAPI + 原生 HTML/CSS/JavaScript，复用现有 LangGraph 运行时，不引入第二套前端
构建工具。API 提供脱敏状态、任务执行和本地历史记录；默认只监听 `127.0.0.1`。

视觉方向是工业化个人 AI 作战台：深色网格背景、柠檬黄信号色、窄体显示字体和清晰的
执行轨迹。左侧展示 provider、model、memory 与 Agent 单元，中部是 Manager 对话和
Router 路由结果，右侧滑出本地任务档案。移动端将状态栏折叠成顶部摘要。

后端在应用生命周期中惰性创建一次图运行时。聊天端点使用同步路由，由 FastAPI 在线程
池处理阻塞模型调用；错误只返回异常类型，不泄露 Key、请求头或供应商响应正文。
