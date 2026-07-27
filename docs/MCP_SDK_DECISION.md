# MCP Python SDK 主版本决策

日期：2026-07-27

## 决策

Bigbox 当前正式集成使用：

```toml
mcp>=1.28,<2
```

不使用无上限的 `mcp>=1.2`，也不在当前版本采用 MCP Python SDK v2。

## 依据

实施当天核对的官方状态：

- PyPI 最新生产稳定版是 1.28.1；
- 2.0.0rc1 已发布，但官方明确标注为 release candidate，不建议用于生产；
- 官方计划在 2026-07-28 发布稳定 v2；
- v1 是当前唯一稳定、推荐生产的分支，并继续接收关键修复和安全更新。

当前路线只需要可靠的 tool discovery 与调用，不需要为了提前一天追随主版本重写 client
生命周期。等 v2 稳定并完成迁移 spike 后，再单独评估升级，不能让 `<2` 被依赖解析器
静默突破。

## v1.28.1 stdio spike

真实子进程测试 `tests/test_mcp_sdk_spike.py` 覆盖：

1. 用明确的 Python executable 启动 stdio server，不经过 shell；
2. `ClientSession.initialize()` 成功；
3. `list_tools()` 发现 `echo` 与 `add`；
4. `call_tool()` 分别返回字符串和整数结果；
5. 退出 client/session/transport async context；
6. 读取子进程 PID，确认 Windows 进程已被回收。

测试 server 只写 PID 文件，不向 stdout 打印非协议内容，避免污染 JSON-RPC stdio。

## 后续约束

正式 `MCPBridge` 必须继续使用 v1.28 的：

- `StdioServerParameters`；
- `stdio_client`；
- `ClientSession`；
- `initialize`、`list_tools`、`call_tool`；
- async context 关闭顺序。

若切换到 v2，必须先更新此决策、改依赖为 `mcp>=2,<3`，并重做 stdio、HTTP、超时、
shutdown 和 Windows 子进程回收测试。

## 正式 bridge 落地

`tools/mcp_bridge.py` 已按此 v1 契约实现：

- 每个 server 由长期 owner task 持有 transport context，进入和退出发生在同一 task；
- 一个 bridge 只持有一个后台 asyncio loop，调用复用既有 session；
- server 连接失败相互隔离，调用异常采用有上限的指数退避重连；
- reset/shutdown 发停止信号，由 owner task 关闭 session、transport 与 stdio process；
- 所有工具默认 `approval="always"`，MCP annotation 不改变本地风险；
- stdio executable 明确解析且不经过 shell，环境只合并 SDK 基础白名单与显式配置；
- tool 名采用 `mcp__<server_slug>__<tool_slug>`，冲突使用稳定 hash；
- 支持明确的 JSON Schema primitive/array 子集，其他 schema 退回 `payload` object；
- `isError` 转为结构化失败，LangChain tool 边界抛出失败而不伪装成功；
- 非 loopback HTTP/SSE server 在能力中心标为外部数据连接。

Windows 实测证明不能从另一个 asyncio task 直接退出 AnyIO stdio context；因此 owner
task 是生命周期正确性要求，不是实现偏好。测试覆盖真实 PID 回收和 RuntimeContainer
reset。

官方参考：

- [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
- [mcp 1.28.1 on PyPI](https://pypi.org/project/mcp/1.28.1/)
- [v1 client documentation](https://py.sdk.modelcontextprotocol.io/client/)
