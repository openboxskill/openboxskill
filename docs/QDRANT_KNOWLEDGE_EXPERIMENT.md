# Qdrant Curated Knowledge 实验记录

日期：2026-07-27  
环境：Windows、Python 3.13.5、qdrant-client 1.18.0

## 结论

`knowledge_vector_enabled` 保持默认 `false`，Qdrant + FastEmbed 保留在
`knowledge-vector` 可选 extra 中，不进入默认依赖或当前 PyInstaller 发布物。

原因不是 Qdrant 后端不可用，而是完整语义栈与发布成本尚未通过准入：

- 独立 `KnowledgeIndex` 的 local Qdrant 建库、upsert、query、delete 已真实跑通；
- 默认环境未安装 embedding 依赖时会明确报告 unavailable，并回退 Markdown 词法检索；
- 完整 wheel 集合较重，且 embedding 模型还会产生首次下载与冷启动成本；
- 当前 `Bigbox-AI-Agent.spec` 明确排除 NumPy，不能产出功能完整的 FastEmbed 发布物；
- local mode 对同一数据库目录使用进程锁，不支持多个客户端实例并发打开。

## 准入规则

`evals/knowledge_cases.json` 固定 20 条查询：

- 10 条字面命中；
- 10 条同义改写；
- 比较 lexical 与 hybrid recall@5；
- hybrid 同义 recall@5 必须严格提高；
- hybrid 字面 recall@5 相对 lexical 最多下降 0.05。

只有全部满足才输出 `admitted=true`。后端未启用或不可用时，即使词法结果正常，
最终状态仍为 `unavailable`，不会把关闭的功能误报为通过。

默认环境实测基线：

| 指标 | lexical | hybrid |
|---|---:|---:|
| 字面 recall@5 | 1.00 | 1.00 |
| 同义 recall@5 | 0.00 | 0.00 |

这里的 hybrid 与 lexical 相同，是因为默认开关关闭且 FastEmbed 未安装；这正是预期的
优雅降级，不构成语义准入证据。

## Windows 实测

### 下载与安装体积

命令：

```powershell
python -m pip download --only-binary=:all: "qdrant-client[fastembed]>=1.18,<2.0"
```

结果：

| 项目 | 实测 |
|---|---:|
| 完整 wheel 数 | 41 |
| 完整 wheel 总大小 | 56.05 MiB |
| 完整 extra 隔离安装树 | 195.02 MiB |
| 仅 qdrant-client 依赖隔离安装树 | 105.17 MiB |
| qdrant-client wheel | 0.38 MiB |
| ONNX Runtime wheel | 13.12 MiB |
| NumPy wheel | 11.85 MiB |
| Pillow wheel | 6.90 MiB |
| PyWin32 wheel | 6.59 MiB |
| gRPC wheel | 4.92 MiB |

完整 `knowledge-vector` extra 从上述 wheel 离线安装到空隔离目录后为 195.02 MiB；
只安装 qdrant-client 及其解析依赖也达到 105.17 MiB。作为后端操作的最小探针，
仅放入 qdrant-client、portalocker 与 gRPC 三项为 17.27 MiB，但这不是可交付运行时。
这些数字都不含 embedding 模型。FastEmbed 官方模型清单将
`BAAI/bge-small-zh-v1.5` 标为约 0.090 GB，因此不能用 0.38 MiB 的客户端 wheel
代表最终部署成本。

### 启动与锁

使用临时 local Qdrant 数据库和 3 维假 embedding 实测：

| 行为 | 结果 |
|---|---:|
| 首次客户端启动 | 33.62 ms |
| 同目录第二客户端 | 16.90 ms 内失败 |
| 第一客户端关闭后重开 | 5.94 ms |

第二客户端错误明确说明该 storage folder 已由另一 Qdrant client 访问；需要并发访问时
应改用 Qdrant server。Bigbox 单进程可以持有一个 local client，但测试、桌面重启和
未来多进程 worker 必须保证 close 后再重开。

### 真实后端操作

在不安装 FastEmbed 的隔离 qdrant-client 1.18.0 运行时中，使用确定性假 embedding
验证了：

1. 创建 `bigbox_curated_knowledge_v1`；
2. 写入带 path、title、chunk、order、content_hash 的 point；
3. `query_points` 返回预期 Markdown 相对路径；
4. 按 doc id 删除后查询为空；
5. client 正常关闭并释放 local DB 锁。

## PyInstaller 决策

当前 spec 的 `excludes` 包含 `numpy`，而 qdrant-client 1.18 和 FastEmbed 路径依赖
NumPy。此时构建一个“包含向量功能”的产物会得到不可运行的假结果，因此不记录误导性
的体积增量，也不把可选依赖移入主 dependencies。

后续若要重新申请默认启用，必须先：

1. 为 NumPy、ONNX Runtime、FastEmbed 和模型资产制定明确的打包或首启下载策略；
2. 对完整发布物分别构建 baseline 与 feature-on 版本；
3. 记录压缩前后体积增量、首次模型下载时间和首次 embedding 时间；
4. 在真实 embedding 环境跑完 20 条评测并满足准入门槛；
5. 验证桌面 reset/shutdown 总能释放 local DB 锁。

## 复现入口

```powershell
python -m pytest -q tests/test_qdrant_knowledge.py tests/test_knowledge_eval.py
python -m evals.knowledge_runner --output evals/reports/knowledge.json
```

官方参考：

- [Qdrant Client](https://github.com/qdrant/qdrant-client)
- [Qdrant local mode](https://qdrant.tech/documentation/quickstart/)
- [FastEmbed supported models](https://qdrant.github.io/fastembed/examples/Supported_Models/)
