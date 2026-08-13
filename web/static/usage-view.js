(function exposeUsageView(root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.BigboxUsageView = api;
})(typeof globalThis === "undefined" ? this : globalThis, function buildUsageView() {
  const WINDOW_LABELS = Object.freeze({
    "24h": "最近 24 小时",
    "7d": "最近 7 天",
    "30d": "最近 30 天",
  });

  function groupText(groups) {
    const entries = Object.entries(groups || {});
    if (!entries.length) return "—";
    return entries.map(([name, item]) => `${name} ${item.calls || 0}`).join(" · ");
  }

  function windowCards(stats) {
    return Object.entries(stats?.windows || {}).map(([name, value]) => {
      const total = value.total || {};
      return {
        name,
        label: WINDOW_LABELS[name] || name,
        summary: `${value.model_calls || 0} 次模型调用 · 失败 ${Math.round((total.failure_rate || 0) * 100)}% · fallback ${Math.round((total.fallback_rate || 0) * 100)}%`,
        latency: `P50 ${total.duration_p50_ms || 0}ms · P95 ${total.duration_p95_ms || 0}ms · ${(total.input_tokens || 0) + (total.output_tokens || 0)} tokens`,
        tiers: `层级：${groupText(value.by_tier)}`,
        policies: `策略：${groupText(value.by_policy)}`,
      };
    });
  }

  function basisText(suggestion) {
    return Object.entries(suggestion?.basis || {})
      .map(([key, value]) => `${key}=${typeof value === "number" && value < 1 ? `${Math.round(value * 100)}%` : value}`)
      .join(" · ");
  }

  function suggestionView(payload) {
    if (payload?.status !== "ok") {
      return {
        available: false,
        message: `策略建议不可用：${payload?.reason || "样本不足"}`,
        cards: [],
      };
    }
    return {
      available: true,
      message: "",
      cards: (payload.suggestions || []).map((suggestion) => ({
        raw: suggestion,
        title: suggestion.kind === "routing_mode"
          ? `策略 ${suggestion.current} → ${suggestion.proposed}`
          : `长上下文阈值 ${suggestion.current} → ${suggestion.proposed}`,
        sample: `${WINDOW_LABELS[suggestion.window] || suggestion.window} · 样本 ${suggestion.sample_size} 次`,
        impact: suggestion.estimated_impact || "",
        basis: basisText(suggestion),
        protection: suggestion.protection || "",
      })),
    };
  }

  function applyBody(config, suggestion) {
    const body = {
      provider: config.provider,
      model: config.model,
      decision_model: config.decision_model,
      routing_mode: config.routing_mode || "balanced",
      long_context_ratio: config.routing_long_context_ratio ?? 0.65,
      api_key: null,
      reasoning_effort: config.reasoning_effort,
      temperature: config.temperature,
    };
    if (suggestion.kind === "routing_mode") body.routing_mode = suggestion.proposed;
    if (suggestion.kind === "long_context_ratio") {
      body.long_context_ratio = suggestion.proposed;
    }
    return body;
  }

  return {WINDOW_LABELS, applyBody, basisText, groupText, suggestionView, windowCards};
});
