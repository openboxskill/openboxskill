# Runtime Generation 与事务化配置实施计划

> **For Codex:** REQUIRED SUB-SKILL: Use executing-plans to implement this plan task-by-task.

**Goal:** 为 Bigbox 增加不会中断活动任务的 Runtime generation，并让模型与集成配置具备候选验证、原子持久化和失败回滚能力。

**Architecture:** 保持单活 AgentGraph。`RuntimeContainer` 使用异步切换锁和 lease
计数保护运行期，在空闲窗口内构建、启动并发布候选 generation。配置路由通过同目录
临时 `.env` 文件一次提交所有变化，成功后才更新共享 `Settings` 对象。

**Tech Stack:** Python 3.11+、FastAPI、Pydantic Settings、python-dotenv、pytest、
pytest-asyncio

---

### Task 1: 固化 Runtime generation 行为

**Files:**
- Modify: `web/runtime.py`
- Test: `tests/test_runtime_generation.py`

1. 添加失败测试，覆盖成功切换、相同配置跳过、活动 lease 拒绝切换、启动失败回滚。
2. 为 `RuntimeContainer` 增加 generation、phase、切换锁和 lease API。
3. 实现候选 Runtime 的 build/start/commit/publish 顺序及旧配置恢复。
4. 运行 `python -m pytest -q tests/test_runtime_generation.py`。

### Task 2: 增加 deferred rebuild 与 run 绑定

**Files:**
- Modify: `web/runtime.py`
- Modify: `web/routes/chat.py`
- Test: `tests/test_runtime_generation.py`
- Test: `tests/test_web.py`

1. 添加 reset 在活动 lease 期间延迟、释放后重建的失败测试。
2. 扩展 `RunRegistry.LiveRun`，保存 Runtime 和 generation。
3. 让普通 Chat 与 AG-UI 执行持有 lease。
4. 让停止、审批和状态操作优先访问 run 绑定的 Runtime。
5. 运行相关 Runtime 与 AG-UI 测试。

### Task 3: 实现 `.env` 原子事务

**Files:**
- Create: `web/configuration.py`
- Test: `tests/test_configuration_transaction.py`

1. 添加多键只提交一次、未提交清理、提交失败不损坏原文件的测试。
2. 实现 `EnvFileTransaction`：复制原文件、在临时文件应用键值、`os.replace`
   原子提交。
3. 实现 Settings 深拷贝比较和原对象字段更新辅助函数。
4. 运行 `python -m pytest -q tests/test_configuration_transaction.py`。

### Task 4: 接入模型与集成配置 API

**Files:**
- Modify: `web/routes/config.py`
- Modify: `web/schemas.py`
- Modify: `web/templates/settings.html`
- Test: `tests/test_web.py`

1. 添加成功、no-op、busy、候选失败和 `.env` 不变的 API 测试。
2. 路由改为构造候选 Settings，不再提前修改共享 Settings。
3. 调用 Runtime 事务并映射 409/503 安全错误。
4. 响应与设置页显示 generation、applied/skipped/deferred 状态。
5. 运行配置 API 测试。

### Task 5: 接入其他 rebuild 调用并验证

**Files:**
- Modify: `web/routes/assets.py`
- Modify: `web/app.py`
- Modify: `README.md`
- Modify: `.env.example`

1. 为能力变更和 Green Bottle 过期重建提供明确 reason，并兼容 deferred 状态。
2. 在状态 API 暴露无敏感信息的 Runtime diagnostics。
3. 文档说明保存语义、活动任务期间行为和失败回滚。
4. 运行聚焦回归：
   `python -m pytest -q tests/test_capabilities.py tests/test_mcp_bridge.py tests/test_execution_contract.py tests/test_web_tool_security.py tests/test_attachments.py tests/test_workspace_resolution.py`
5. 运行全量 `python -m pytest -q`。
6. 运行项目现有 Ruff 命令与 `python -m compileall -q .`。

## 工作区说明

当前工作树包含用户已有且与 Runtime/config 相关的未提交修改。本计划在现有工作树中
增量实施并保留这些修改；未经用户明确要求，不创建提交、不暂存文件，也不切换分支。
