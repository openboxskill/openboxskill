# AInews 操作手册

- 状态：当前已实现
- 最后核验：2026-07-26
- 事实来源：`README.md`、`package.json`、`scripts/scheduler.mjs`、`scripts/install-scheduler.ps1`

## 环境要求

- Node.js >= 18（使用全局 fetch、AbortSignal.timeout）
- `.env` 文件配置 `DEEPSEEK_API_KEY`（必需）
- 海外源需配置 `HTTPS_PROXY`
- 微信发布需配置 `WECHAT_APP_ID` + `WECHAT_APP_SECRET`（可选）

## 日常操作

```bash
npm run pipeline          # 一键：采集 → 摘要 → 公众号 HTML
npm run pipeline:dry      # 仅预览采集结果，不写库不调 API

npm run fetch             # 单独采集
npm run digest            # 单独生成摘要（需先 fetch）
npm run wechat:draft      # 单独生成 HTML + 上传草稿箱（需先 digest）

npm run topics            # 启动选题面板 http://localhost:3456
npm run topics:scan       # 重新扫描选题
npm run digest:selected   # 用已选选题生成摘要
```

## 微信发布

```bash
npm run wechat:test       # 验证微信 API 连接（AppID/Secret）
npm run wechat:draft      # 生成 HTML + 上传/更新草稿箱
npm run wechat:submit     # 生成 + 上传 + 自动提交群发
```

CLI 参数（`wechat-draft.mjs`）：
- `--submit`：上传草稿后自动提交群发
- `--force-new`：强制新建草稿（忽略已有 media_id）
- `--cover=路径`：指定封面图（默认用 AI 生成或纯色占位）
- `--test`：仅验证连接，不生成内容

状态持久化：
- `data/wechat-drafts.json`：按日期记录 media_id，支持 upsert
- `data/wechat-image-cache.json`：正文图片 CDN 缓存，避免重复上传

## 定时任务

### Windows 任务计划（推荐）

```powershell
npm run scheduler:install
# 创建 "AInews-Fetch-2h" 计划任务，每 2 小时执行 scheduler.mjs --once
```

### 前台守护

```bash
npm run scheduler         # 前台运行，Ctrl+C 停止
```

日志：`data/scheduler.log`

## 输出文件

| 路径 | 说明 |
|------|------|
| `data/feed.json` | 全量资讯库（去重后） |
| `data/topics-scan.json` | 最近一次选题扫描结果 |
| `data/topics-state.json` | 选题状态（selected/rejected/published） |
| `data/wechat-drafts.json` | 微信草稿 media_id 记录 |
| `data/wechat-image-cache.json` | 正文图片 CDN 缓存 |
| `output/digest-YYYY-MM-DD.json` | 自动摘要 |
| `output/digest-selected-YYYY-MM-DD.json` | 手选选题摘要 |
| `output/wechat-YYYY-MM-DD.html` | 公众号日报 HTML |
| `output/deep-YYYY-MM-DD.html` | 深度分析文章 HTML |
| `output/images/` | AI 生成封面图 |

## 故障排查

1. **采集 0 条**：检查 `HTTPS_PROXY` 是否生效；`curl -x $HTTPS_PROXY <rss_url>` 验证。
2. **DeepSeek 报错**：确认 `.env` 中 `DEEPSEEK_API_KEY` 无多余空格；检查余额。
3. **feed.json 损坏**：正常不会发生（原子写入）；若发生，删除后重新 fetch。
4. **选题面板打不开**：确认 3456 端口未被占用；`TOPICS_PORT` 环境变量可改端口。
5. **微信上传失败**：需已认证服务号/订阅号 + 开通草稿箱权限；检查 AppID/Secret。
6. **图片生成失败**：需 `DASHSCOPE_API_KEY`；通义万象 API 有免费额度限制。
7. **正文图片被吞**：已自动上传到微信 CDN；若仍显示异常，检查 `data/wechat-image-cache.json` 是否过期。

## 添加新源

编辑 `config/sources.json`，在 `sources` 数组追加：

```json
{
  "id": "unique-id",
  "name": "显示名称",
  "url": "https://example.com/feed.xml",
  "lang": "en",
  "region": "us",
  "weight": 7,
  "category": "media",
  "ai_filter": true
}
```

`ai_filter: true` 表示该源为综合源，需 AI 关键词过滤。
`weight` 1-10，official 源建议 9-10，media 6-8，research 5-8。
