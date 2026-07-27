# MemPalace 个人记忆侧车设计

Bigbox 保留线程状态与本地 JSONL 审计记录，MemPalace 作为独立环境运行的长期记忆侧车。
两者不是双主数据库：Bigbox 负责可靠记录和降级，MemPalace 负责原文 drawers、空间组织、
语义索引与分层召回。

## 写入

每轮完成后先保存本地审计，再原子写入 transcript 和 Outbox 事件。后台线程调用隔离环境
中的 MemPalace CLI 执行 `mine --mode convos`。事件具有稳定 ID、状态、尝试次数和错误
信息；进程崩溃后可继续处理，已完成事件不会重复执行。embedding 不进入回答的请求路径。

## 读取

独立 Python bridge 调用官方 `MemoryStack`：

- L0/L1 `wake_up` 提供有界的身份和核心经历，并在进程内缓存；
- 普通任务在单一 `bigbox-personal` wing 内做 L3 语义搜索；room 由 MemPalace 挖掘时按
  主题生成，Agent 名只作为调用来源，避免错误 room 过滤导致零召回；
- 返回内容保留来源文件、wing、room、相似度和记忆层级；
- 侧车超时、未安装或损坏时返回空记忆，Agent 继续使用本地上下文。

## 当前边界

这一阶段仅服务单个本机用户，不实现团队身份、远程认证或跨设备同步。MemPalace 包不进入
Bigbox 打包环境；通过 `MEMPALACE_PYTHON` 和 `MEMPALACE_COMMAND` 指向隔离虚拟环境。
`/api/status` 公开健康状态、Outbox 数量及最近同步时间，但不公开记忆正文。
