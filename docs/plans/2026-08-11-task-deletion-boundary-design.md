# Codex 风格任务永久删除边界

## 问题

Session 删除会写内容为空的 tombstone 并擦除 Goal，但没有检查 recoverable checkpoint、目标任务的
Automation 或受管 worktree，也没有擦除子 Agent 的 request/result/message。已归档且消息队列空闲
不等于整个任务生命周期已空闲。删除后残留调度可持续失败，checkpoint 和子 Agent 数据仍保留任务
正文，违背“永久删除会话可变内容”的界面承诺。

## 规则

- 运行中/排队消息、running/recoverable checkpoint、任何仍绑定该 thread 的 Automation、任何
  未移除的 task worktree 都阻止删除并返回 409。系统不猜测是否应删除独立调度或 Git 工作副本。
- 所有前置条件通过后，删除该 conversation 的 checkpoint/writes/run index；子 Agent 行保留
  生命周期形状，但 request、authority、result、verification 和消息 payload 擦除；Goal 沿用现有
  内容擦除；最后写 Session tombstone。
- 值无关的审批索引、权限命中哈希、交互证据哈希和追加式 JSONL 审计按既有保留策略保留。
- 删除不能由后台运行反向复活：SessionStore 对 tombstone 的 save/merge 继续 fail closed。

## 验收

- recoverable run、关联 Automation、未移除 worktree 均阻止删除。
- 删除后 checkpoints 不可恢复，子 Agent 内容和消息 payload 为空，Goal 内容为空，历史不回流。
- 已移除 worktree 和已显式删除 Automation 不阻止删除。
- API、重启和全量回归通过。
