# 模式：多源聚合 + 评分 + 去重

- 状态：当前已实现
- 最后核验：2026-07-26
- 事实来源：`config/sources.json`、`scripts/fetch.mjs`、`lib/rss.mjs`、`lib/store.mjs`、`lib/topics.mjs`

## 适用场景

需要从多个异构信息源（RSS/Atom）聚合内容，去重后按重要性排序，供下游消费。

## 核心机制

### 源配置

每个源在 `sources.json` 中声明：id、名称、URL、语言、地区、权重（1-10）、
分类（official/research/media）、是否启用 AI 关键词过滤（`ai_filter`）。

### 采集与过滤

- 每源最多取 `FETCH_LIMIT`（默认 30）条。
- 标记 `ai_filter: true` 的源（如 36氪、IT之家），用 18 个 AI 关键词做标题+摘要匹配，
  不命中则丢弃。非 AI 专属源不经过滤。

### 评分

`scoreItem()` 三层叠加：
1. 源权重（base score）
2. 关键词命中数（config.keywords，每命中 +1）
3. 时效加分：<6h +3，<24h +2，<72h +1

### 去重

URL → SHA-256 → 取前 16 hex 为 item ID。upsert 语义：已存在则更新元数据，
保留已有的 `title_zh`、`summary_zh`、`digested` 标记。

### 选题聚类

`clusterItems()` 用词袋 Jaccard 相似度（阈值 0.45）把同一事件的多源报道合并。
簇内按 score 降序，第一条为代表，其余挂 `related`。

### 分类

7 个预定义类别（模型发布、融资商业、政策监管、应用产品、论文研究、芯片算力、行业动态），
按关键词命中数取最高。

## 可复用要点

- 源配置与代码分离，新增源只改 JSON。
- `ai_filter` 机制让综合源也能接入，不需要找 AI 专属 feed。
- 原子写入（tmp + rename）防止采集崩溃导致 feed.json 损坏。
- 聚类不依赖外部 NLP 库，对中英文混合标题用 `\w` + CJK 范围分词。

## 已知局限

- 词袋聚类对短标题误合并率较高（如两条不相关的 "OpenAI" 新闻）。
- 无增量采集优化，每次全量拉取所有源。
- feed.json 无上限，长期运行需手动归档。
