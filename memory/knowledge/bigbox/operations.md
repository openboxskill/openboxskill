# Bigbox 操作手册

- 状态：当前已实现
- 最后核验：2026-07-26
- 事实来源：`README.md`、`main.py`、`web/app.py`、测试套件

## 启动

- Windows 日常使用：双击仓库根目录的 `启动 Bigbox.bat`。
- 桌面模式：`python main.py --desktop`。
- Web 模式：`python main.py --web`，默认访问 `http://127.0.0.1:8000`。
- 单次验证：`python main.py --once "测试问题"`。

## 健康检查

访问 `/api/status`，重点检查：

- 当前模型 Provider 和模型；
- `workspace` 是否为预期源码根目录；
- `memory_details.backend`、状态和 Outbox 数量；
- 当前 Agent 与工具能力。

## 验证

代码变更后至少执行：

```powershell
python -m pytest -q
python -m compileall -q core agents config context memory tools web
```

涉及格式或静态检查时再执行 `python -m ruff check .`。

## 记忆故障定位

1. 先确认本地 `memory/data/conversations.jsonl` 是否继续追加。
2. 检查 `/api/status` 的 `memory_details`。
3. 检查 `memory/mempalace_outbox/` 是否持续积压。
4. 确认 `.mempalace-venv` 或显式 `MEMPALACE_PYTHON`、`MEMPALACE_COMMAND` 可用。
5. 侧车失败时不得删除本地记录，也不得阻塞正常回复。

## 知识库维护

- 新知识写入合适的分类目录，同时更新相邻 `INDEX.md`。
- 重要陈述标注状态、事实来源和最后核验日期。
- 代码、配置或 ADR 改变后同步更新对应文档。
- 不把整个聊天记录直接复制为知识；先提炼结论、依据、适用范围和过期条件。
- 检索异常时先检查目标是否为 `.md`、是否位于 `memory/knowledge/`，再用相关关键词
  验证递归检索结果。

## 发布版工作区

默认 `AGENT_WORKSPACE=.` 时，Bigbox 会从发布目录向上寻找源码根。若 `/api/status`
仍显示发布子目录，应显式配置绝对路径并重新启动应用，使新环境生效。
