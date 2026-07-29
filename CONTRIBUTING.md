# Contributing to Bigbox AI Agent

感谢你愿意改进 Bigbox AI Agent。请优先提交范围小、证据明确、可验证的改动。

## 本地开发

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
python -m pytest -q
python -m ruff check .
```

不要在 Issue、测试夹具、日志或提交中包含真实 API Key、会话内容、MemPalace 数据、
Webhook、服务器凭据或本机绝对路径。

## 提交 Pull Request

1. 从 `main` 创建功能分支。
2. 为行为变化添加或更新测试。
3. 运行 Ruff、全量 pytest 和相关专项测试。
4. 在 PR 中说明问题、实现边界、验证命令和结果。
5. 避免无关重构；兼容性破坏必须明确记录。

提交贡献即表示你同意按本仓库的 MIT License 发布该贡献，并遵守
[Code of Conduct](CODE_OF_CONDUCT.md)。
