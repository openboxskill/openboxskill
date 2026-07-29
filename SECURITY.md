# Security Policy

## Supported versions

安全修复优先应用到 `main` 和最新的 `0.8.x` 发布版本。更早的实验版本不保证获得补丁。

## Reporting a vulnerability

请不要为未修复漏洞创建公开 Issue。优先使用 GitHub 仓库的 **Security → Report a
vulnerability** 私密报告入口，并提供：

- 受影响版本或 commit；
- 最小复现步骤；
- 实际影响和所需前置条件；
- 建议修复方向（如有）。

报告中不要附带真实用户会话、API Key、数据库、Outbox 或 MemPalace 原始数据。维护者会
先确认收到报告，再协调修复与披露时间。

## Security boundary

Bigbox 是默认面向单用户、本机部署的 Agent 系统。将 Web Console 或 Relay 暴露到公网前，
部署者必须配置独立凭据、TLS、访问控制、速率限制和日志保留策略。示例配置中的占位值不能
用于生产环境。
