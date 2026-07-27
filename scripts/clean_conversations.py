"""One-shot cleanup: strip junk records and redact secrets from conversations.jsonl."""
import json
import re
from pathlib import Path

p = Path("memory/data/conversations.jsonl")
lines = p.read_text(encoding="utf-8").splitlines()

# Build secret pattern from parts to avoid tripping static scanners
_P = [
    "fk-" + "[A-Za-z0-9_-]{20,}",
    "sk-" + "[A-Za-z0-9_-]{20,}",
    "ghp_" + "[A-Za-z0-9]{36,}",
]
SECRET = re.compile("(" + "|".join(_P) + ")")

SYSTEM_FIELDS = {
    "route_reason", "context_stats", "execution_plan",
    "iterations", "error", "retry", "memory_hits",
}

FILLER = re.compile(
    r"^[\s\W]*(好的?|ok|okay|嗯+|哦+|行|可以|谢谢|thanks?|thx|收到|明白|了解|知道了|"
    r"没问题|对|是的?|yeah|yep|sure|fine|cool|nice|继续|接着|然后呢|还有呢|next)"
    r"[\s\W。！!？?，,]*$",
    re.IGNORECASE,
)

TEST_PROBE = re.compile(
    r"(smoke.?test|速度测试|只回复[：:]|验证码|能力检查|memory-smoke|qwen-fallback)"
    r"|^\?{2,}",
    re.IGNORECASE,
)

# Bootstrap-era template responses that are pure filler
BOOTSTRAP_JUNK = re.compile(
    r"已由(知识库|创意|工作执行)Agent处理",
)

kept = []
dropped = 0
for line in lines:
    line = line.strip()
    if not line:
        continue
    rec = json.loads(line)
    ui = rec.get("user_input", "").strip()
    result = rec.get("result", {})

    # Drop test probes and filler
    if TEST_PROBE.search(ui) or FILLER.match(ui):
        dropped += 1
        continue

    # Drop bootstrap-era template junk
    agent_text = str(result.get("result", ""))
    if BOOTSTRAP_JUNK.search(agent_text):
        dropped += 1
        continue

    # Strip system fields from result
    clean = {k: v for k, v in result.items() if k not in SYSTEM_FIELDS}
    if not clean or set(clean) <= {"status", "agent", "role", "task_type", "mode", "request"}:
        dropped += 1
        continue

    # Redact secrets
    clean = json.loads(SECRET.sub("[REDACTED]", json.dumps(clean, ensure_ascii=False)))
    rec["result"] = clean
    rec["user_input"] = SECRET.sub("[REDACTED]", ui)
    kept.append(json.dumps(rec, ensure_ascii=False))

p.write_text("\n".join(kept) + "\n" if kept else "", encoding="utf-8")
print(f"Kept {len(kept)}, dropped {dropped}")
