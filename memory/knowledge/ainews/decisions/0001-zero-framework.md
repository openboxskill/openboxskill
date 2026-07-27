# 决策：零框架 + 纯正则 RSS 解析

- 状态：Accepted
- 日期：2026-07-26
- 事实来源：`package.json`（仅 dotenv + undici）、`lib/rss.mjs`、`topics-server.mjs`

## 决定

不引入 Express/Koa/Fastify 等 Web 框架，不引入 xml2js/rss-parser 等解析库。
选题服务用原生 `http.createServer`，RSS 解析用正则匹配 `<item>` / `<entry>` 块。

## 原因

- 项目是单人运维的批处理工具，不是面向公众的 Web 服务，不需要中间件生态。
- RSS 源格式虽不统一，但实际只遇到 RSS 2.0 和 Atom 两种，正则足够覆盖。
- 依赖越少，`npm install` 越快，升级维护成本越低。
- undici 仅用于 ProxyAgent（海外源需代理），不用于常规请求（用全局 fetch）。

## 代价与约束

- 正则解析无法处理 CDATA 嵌套、转义异常等边缘情况；遇到新格式需手动适配。
- 选题服务无路由框架，API 路径靠 if/else 分发，超过 15 个端点后可读性下降。
- 如果未来需要 WebSocket、SSE 或认证，需重新评估是否引入框架。
