# 金融知识库总索引

> 来源项目：OpenBox FVG（期货覆盖层）、qiquanzhishi（期权研究）、3L 读市系统
> 最后更新：2026-07-26

## 目录结构

```
finance/
├── futures/
│   ├── china-platform-internals.md    文华/通达信/同花顺的数据格式与接入
│   ├── smc-fvg-system.md              SMC/FVG 信号体系完整规则
│   └── session-liquidity.md           会话流动性与关键价位
├── options/
│   ├── china-options-infra.md         国内期权链、合约、权限、DTE
│   ├── volatility-gate.md             IV/HV 门禁与波动率判断
│   └── research-methodology.md        因子研究路线（来自 qiquanzhishi）
├── market-reading/
│   └── three-l-system.md              3L 量价趋势交易体系（2026 完整版）
├── engineering/
│   ├── readonly-principle.md          只读观察工具的设计哲学
│   ├── data-source-fallback.md        多源 fallback 与数据标注
│   └── signal-grading.md              信号分级与共振评分设计
└── index.md                           本文件
```

## 三个项目的知识定位

| 项目 | 知识类型 | 核心价值 |
|------|----------|----------|
| OpenBox FVG | 实战工程知识 | SMC/FVG 从理论到可运行检测系统；国内平台数据接入；信号分级 |
| qiquanzhishi | 研究方法论 | 期权因子研究；回测防过拟合；数据质量管理 |
| 3L 读市系统 | 交易体系理论 | 量价趋势完整框架；动量/逻辑/量价三层操作闭环 |

三者互补：3L 是"怎么看市场"，FVG 是"怎么把看法变成可执行的检测"，qiquanzhishi 是"怎么验证和迭代"。

## 贯穿所有项目的核心约束

- 永远只读，永远不碰交易（见 engineering/readonly-principle.md）
- 没有可靠数据就不显示（见 options/china-options-infra.md）
- 信号分级而非信号堆砌（见 engineering/signal-grading.md）
