# 模式：AI 摘要 / 翻译 / 深度文章管线

- 状态：当前已实现
- 最后核验：2026-07-26
- 事实来源：`lib/deepseek.mjs`、`scripts/digest.mjs`、`scripts/digest-selected.mjs`、`lib/image.mjs`

## 适用场景

用 LLM 把批量英文资讯转化为中文公众号内容，包括逐条摘要、主编点评、深度分析文章。

## 管线阶段

### 1. 批量翻译（采集时）

- 新入库的英文条目，15 条一批发给 DeepSeek。
- 输入：JSON 数组 `[{id, title, summary}]`
- 输出：JSON 数组 `[{id, title_zh, summary_zh}]`
- temperature 0.1，追求确定性。
- 失败时 warn 并跳过该批，不阻塞采集。
- 翻译后直接覆盖 title/summary 字段，lang 改为 zh。

### 2. 摘要生成（digest）

- 取最近 N 小时、未 digested 的 top N 条。
- 单次调用，把所有条目拼成一个 prompt。
- system prompt 定义角色（十年科技编辑，虎嗅/36氪风格）。
- 输出严格 JSON：`{intro, items: [{title_zh, summary_zh, url, source_name}]}`
- temperature 0.7，允许风格变化。
- 明确禁用清单：12 个 AI 味短语 + 排比结构。

### 3. 深度文章（deep article）

- 从选中素材中提炼单一叙事角度，不逐条汇总。
- 输出 JSON：`{title, lead, sections: [{heading, body}], coda}`
- 1500-2500 字，maxTokens 6000。
- temperature 0.72。

### 4. 封面图生成（可选）

- DeepSeek 根据标题+摘要生成 60-90 词英文 image prompt。
- 通义万象 wan2.6-t2i 生成图片，16:9 横版 1696×960。
- 下载到 `output/images/`。

## Prompt 工程要点

- 禁用清单比正面要求更有效：明确列出"随着……的发展"等 12 个禁用表达。
- 角色锚定具体媒体（虎嗅、36氪）比"专业编辑"更稳定。
- 要求"严格 JSON，不加代码块"，但代码侧仍用 `raw.match(/\{[\s\S]*\}/)` 兜底。
- 批量翻译用 id 字段对齐输入输出，防止条目错位。

## 错误处理

- API 超时 120s（AbortController）。
- JSON 解析失败抛异常，上层 catch 后 exit(1)。
- 批量翻译单批失败不中断，warn 后继续下一批。
