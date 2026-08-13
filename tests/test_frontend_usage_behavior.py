"""Execute the usage view model that the browser uses."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]
MODULE = ROOT / "web" / "static" / "usage-view.js"


def _node(expression: str):
    script = f"""
const view = require({json.dumps(str(MODULE))});
const result = (() => {{ {expression} }})();
process.stdout.write(JSON.stringify(result));
"""
    result = subprocess.run(
        ["node", "-e", script],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
    )
    return json.loads(result.stdout)


def test_three_usage_windows_render_rates_latency_tokens_and_groups():
    cards = _node(
        """
const one = {
  model_calls: 40,
  total: {failure_rate: .125, fallback_rate: .25, duration_p50_ms: 15,
          duration_p95_ms: 90, input_tokens: 100, output_tokens: 30},
  by_tier: {primary: {calls: 12}, fast: {calls: 28}},
  by_policy: {balanced: {calls: 40}},
};
return view.windowCards({windows: {"24h": one, "7d": one, "30d": one}});
"""
    )
    assert [card["name"] for card in cards] == ["24h", "7d", "30d"]
    assert "失败 13%" in cards[0]["summary"]
    assert "fallback 25%" in cards[0]["summary"]
    assert cards[0]["latency"] == "P50 15ms · P95 90ms · 130 tokens"
    assert "primary 12" in cards[0]["tiers"]
    assert "balanced 40" in cards[0]["policies"]


def test_sample_shortage_is_explicit_and_has_no_apply_cards():
    result = _node(
        'return view.suggestionView({status: "unavailable", reason: "7d 模型调用少于 30"});'
    )
    assert result == {
        "available": False,
        "message": "策略建议不可用：7d 模型调用少于 30",
        "cards": [],
    }


def test_suggestion_keeps_quality_protection_visible():
    result = _node(
        """
return view.suggestionView({status: "ok", suggestions: [{
  kind: "routing_mode", current: "balanced", proposed: "performance",
  window: "7d", sample_size: 80, estimated_impact: "降低延迟",
  basis: {failure_rate: .02}, protection: "强制 MAX 保护规则不受影响",
}]});
"""
    )
    card = result["cards"][0]
    assert card["title"] == "策略 balanced → performance"
    assert card["sample"] == "最近 7 天 · 样本 80 次"
    assert card["basis"] == "failure_rate=2%"
    assert card["protection"] == "强制 MAX 保护规则不受影响"


def test_apply_body_changes_only_the_suggested_setting_and_keeps_secret_empty():
    result = _node(
        """
const config = {provider: "qwen", model: "qwen3.8-max",
 decision_model: "qwen3.6-flash", routing_mode: "balanced",
 routing_long_context_ratio: .65, reasoning_effort: "medium", temperature: .6};
return {
  policy: view.applyBody(config, {kind: "routing_mode", proposed: "quality"}),
  ratio: view.applyBody(config, {kind: "long_context_ratio", proposed: .8}),
};
"""
    )
    assert result["policy"]["routing_mode"] == "quality"
    assert result["policy"]["long_context_ratio"] == 0.65
    assert result["ratio"]["routing_mode"] == "balanced"
    assert result["ratio"]["long_context_ratio"] == 0.8
    assert result["policy"]["api_key"] is None


def test_usage_module_loads_before_the_page_script():
    page = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
    assert page.index("/static/usage-view.js") < page.index("/static/app.js")
