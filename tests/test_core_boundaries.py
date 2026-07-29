from core.action_ledger import ActionLedger as LegacyActionLedger
from core.approval import ApprovalBroker as LegacyApprovalBroker
from core.execution.action_ledger import ActionLedger
from core.execution.checkpoints import CheckpointRuntime
from core.observability import RunContext, RunEventEmitter
from core.routing import AgentRouter, FollowUpPolicy
from core.safety import ApprovalBroker, TrustLevel


def test_canonical_core_boundaries_export_runtime_contracts():
    assert ActionLedger is LegacyActionLedger
    assert ApprovalBroker is LegacyApprovalBroker
    assert CheckpointRuntime.__module__ == "core.execution.checkpoints"
    assert RunContext.__module__ == "core.observability.runtime"
    assert RunEventEmitter.__module__ == "core.observability.runtime"
    assert AgentRouter.__module__ == "core.routing.policy"
    assert FollowUpPolicy.__module__ == "core.routing.policy"
    assert TrustLevel.__module__ == "core.safety.trust"
