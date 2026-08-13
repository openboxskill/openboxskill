"""Goal completion claims must be grounded in verifier-approved evidence."""

from __future__ import annotations

import asyncio

from core.execution.goal_audit import GoalAuditClaim, GoalCompletionAuditor


class _StructuredModel:
    def __init__(self, claim):
        self.claim = claim

    def with_structured_output(self, _schema, **_kwargs):
        return self

    async def ainvoke(self, _messages):
        return {"parsed": self.claim, "raw": None, "parsing_error": None}


def _auditor(claim=None):
    return GoalCompletionAuditor(
        None if claim is None else _StructuredModel(claim),
        usage=None,
        usage_provider="local",
        timeout_seconds=1,
    )


def _assess(auditor):
    return asyncio.run(
        auditor.assess(
            {
                "objective": "完成发布",
                "success_criteria": ["测试通过", "生成交付物"],
                "constraints": [],
            },
            {"status": "success", "evidence": [{"kind": "test", "passed": True}]},
            {"status": "complete", "reason": "verified"},
            [],
        )
    )


def test_goal_auditor_accepts_only_complete_criterion_evidence_map():
    valid = _assess(
        _auditor(
            GoalAuditClaim(
                decision="complete",
                reason="all criteria verified",
                criteria=[
                    {"criterion_index": 0, "evidence_indices": [0]},
                    {"criterion_index": 1, "evidence_indices": [0]},
                ],
            )
        )
    )
    missing = _assess(
        _auditor(
            GoalAuditClaim(
                decision="complete",
                reason="claimed without all criteria",
                criteria=[{"criterion_index": 0, "evidence_indices": [0]}],
            )
        )
    )
    forged = _assess(
        _auditor(
            GoalAuditClaim(
                decision="complete",
                reason="forged index",
                criteria=[
                    {"criterion_index": 0, "evidence_indices": [99]},
                    {"criterion_index": 1, "evidence_indices": [0]},
                ],
            )
        )
    )

    assert valid["decision"] == "complete"
    assert missing["decision"] == "continue"
    assert forged["decision"] == "continue"


def test_goal_auditor_downgrades_unsupported_block_and_local_completion():
    unsupported_block = _assess(
        _auditor(
            GoalAuditClaim(
                decision="blocked",
                reason="would rather stop",
                needs_user_or_external_state=False,
            )
        )
    )
    local = _assess(_auditor())

    assert unsupported_block["decision"] == "continue"
    assert local["decision"] == "continue"
    assert local["source"] == "deterministic_fallback"


def test_goal_auditor_requires_complete_verifier_even_with_evidence():
    decision = GoalCompletionAuditor._validate_claim(
        GoalAuditClaim(
            decision="complete",
            reason="not verified",
            criteria=[
                {"criterion_index": 0, "evidence_indices": [0]},
                {"criterion_index": 1, "evidence_indices": [0]},
            ],
        ),
        criteria_count=2,
        evidence_count=1,
        verification={"status": "incomplete"},
    )
    assert decision == "continue"
