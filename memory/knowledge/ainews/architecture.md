# AInews 系统架构

- 状态：当前已实现
- 最后核验：2026-07-26
- 事实来源：`package.json`、`scripts/*.mjs`、`scripts/lib/*.mjs`、`config/sources.json`

## 定位

AInews 是面向单个公众号运营者的 AI 资讯自动采集与内容生成工具。
纯 Node.js ESM，无框架，仅依赖 dotenv 和 undici。

## 数据流

```
RSS 源 (28+)
    │
    ▼
fetch.mjs ──→ 解析 + AI 关键词过滤 + 评分
    │
    ▼
data/feed.json（去重持久化，URL SHA-256 前 16 位为 ID）
    │
    ├──→ topics-scan.mjs ──→ 聚类 + 分类 + 推荐角度
    │         │
    │         ▼
    │    data/topics-scan.json + topics-state.json
    │         │
    │         ▼
    │    topics-server.mjs（Web 选题面板 :3456）
    │
    ├──→ digest.mjs / digest-selected.mjs
    │         │  调用 DeepSeek → 中文摘要 + 主编点评
    │         ▼
    │    output/digest-YYYY-MM-DD.json
    │
    └──→ wechat-draft.mjs
              │  JSON → 微信兼容 inline HTML
              ▼
         output/wechat-YYYY-MM-DD.html
              │  可选：上传微信草稿箱 API
              ▼
         微信公众号
```

## 模块职责

| 模块 | 文件 | 职责 |
|------|------|------|
| 采集 | `fetch.mjs` | 遍历 sources.json，HTTP 拉取 RSS，解析、过滤、评分、批量翻译、upsert 入库 |
| 解析 | `lib/rss.mjs` | 正则解析 RSS 2.0 / Atom，去 HTML，截断，评分 |
| 存储 | `lib/store.mjs` | feed.json 读写，URL 哈希去重，upsert，按时间/分数查询 |
| 安全 IO | `lib/safe.mjs` | 路径常量、原子 JSON 写入（tmp+rename）、手写 .env 加载 |
| AI | `lib/deepseek.mjs` | DeepSeek chat 封装、摘要生成、深度文章、批量翻译（15 条/批） |
| 图片 | `lib/image.mjs` | 通义万象 wan2.6-t2i 文生图，DeepSeek 生成英文 prompt |
| 选题 | `lib/topics.mjs` | AI 相关性判断、分类、标题相似度聚类、综合评分、角度推荐 |
| 选题状态 | `lib/topic-state.mjs` | selected/rejected/published 持久化 |
| 管线 | `pipeline.mjs` | spawnSync 串联 fetch → digest → wechat-draft |
| 调度 | `scheduler.mjs` | 前台守护或 --once 模式，每 2h 采集 + 选题扫描 |
| 选题服务 | `topics-server.mjs` | 原生 http.createServer，REST API + 静态文件 |
| 公众号 | `wechat-draft.mjs` | digest JSON → inline HTML，可选上传草稿箱 |
| 微信 API | `lib/wechat.mjs` | access_token 缓存、素材上传、草稿 upsert、群发提交 |

## 外部依赖

- DeepSeek API：摘要、翻译、深度文章、图片 prompt 生成
- 通义万象 DashScope API：封面图生成（可选）
- 微信公众号 API：草稿箱上传、群发（可选）
- 28 个 RSS 源：海外 15+，中文 8+，含 Google News / Bing News 聚合源

## 当前边界

- 单进程、单用户，无并发写入保护（原子 rename 仅防单进程崩溃）
- RSS 解析为正则实现，不处理嵌套 XML 或非标格式
- 无数据库，feed.json 体积增长后需手动归档
- 选题聚类为词袋相似度，非语义级别
