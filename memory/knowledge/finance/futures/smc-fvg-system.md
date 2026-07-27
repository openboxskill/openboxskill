# SMC/FVG 信号体系

> 来源：OpenBox FVG 项目

## FVG（Fair Value Gap）引擎

核心逻辑在 `fvg_engine.py`：

- **多区检测**：维护 FVG 区域列表，按时间和价格区间组织，不是只找最近一个。
- **位移过滤**：形成 FVG 的那根 K 线本身要有足够的实体和成交量（displacement），过滤震荡中的假缺口。
- **回补跟踪**：FVG 被价格回补后不直接删除，跟踪回补程度（部分/完全），部分回补仍有效。
- **状态机**：形成 → 活跃 → 部分回补 → 完全回补 → 失效。

## SMC（Smart Money Concepts）引擎

`smc_engine.py` 实现：

- **BOS（Break of Structure）**：趋势延续确认。价格突破前一个 swing high/low。
- **CHoCH（Change of Character）**：趋势反转信号。突破方向与当前趋势相反。
- **OB（Order Block）**：机构进场 K 线区域。通常是 BOS/CHoCH 之前的最后一根反向 K 线。
- **流动性池（Liquidity）**：等高点/等低点、趋势线流动性。价格倾向于先扫止损再反转。
- **溢价/折价区（Premium/Discount）**：以一段走势 50% 为界，上方溢价（做空偏好），下方折价（做多偏好）。
- **OTE（Optimal Trade Entry）**：斐波那契 62%-79% 回撤区间，和 OB/FVG 重叠时权重最高。

## 信号引擎

`signal_engine.py` 做分级而非列表：

- **严格候选（Strict）**：所有硬门槛满足。BOS 方向一致 + FVG 在折价区 + OB 重叠 + HTF 方向一致。
- **接近中（Approaching）**：大部分条件满足，差一两个。
- **观察（Watch）**：结构上有意义但不构成交易条件。

**共振评分**：多维度（FVG + OB + 流动性 + OTE + 会话价位）叠加给共振分，分数越高信号越强。

**HTF 门控**：大周期方向必须和小周期信号方向一致，否则降级或屏蔽。

**止盈目标**：信号生成时自动计算，通常基于对面的流动性池或 FVG。
