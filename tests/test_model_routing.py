from core.model_routing import TaskModelRouter


def router(mode="balanced"):
    return TaskModelRouter(
        mode=mode,
        provider="qwen",
        primary_model="qwen3.8-max",
        fast_model="qwen3.6-flash",
        long_context_ratio=0.65,
    )


def choose(instance, **values):
    defaults = {
        "task_type": "conversation",
        "collaboration_mode": "build",
        "context_stats": {"used": 100, "budget": 1000, "truncated": False},
        "active_goal": False,
        "iteration": 1,
        "retry": False,
        "plan": {"requires_tools": False},
    }
    return instance.select(**{**defaults, **values})


def test_balanced_routes_short_conversation_to_fast_model():
    selection = choose(router())

    assert selection.tier == "fast"
    assert selection.model == "qwen3.6-flash"
    assert selection.reason_code == "balanced_eligible"


def test_quality_mode_never_downgrades_an_eligible_turn():
    selection = choose(router("quality"))

    assert selection.tier == "primary"
    assert selection.reason_code == "quality_policy"


def test_goal_coding_retry_and_long_context_are_quality_protected():
    scenarios = (
        ({"active_goal": True}, "active_goal_quality_guard"),
        ({"task_type": "coding"}, "write_or_execution_quality_guard"),
        ({"iteration": 2, "retry": True}, "verification_retry_quality_guard"),
        ({"context_stats": {"used": 700, "budget": 1000}}, "long_context_quality_guard"),
    )

    for overrides, reason in scenarios:
        selection = choose(router("performance"), **overrides)
        assert selection.tier == "primary"
        assert selection.protected is True
        assert selection.reason_code == reason


def test_balanced_keeps_research_and_analysis_on_primary():
    for task_type in ("research", "analysis"):
        selection = choose(router(), task_type=task_type)
        assert selection.tier == "primary"
        assert selection.reason_code == "balanced_complex_task"


def test_non_qwen_runtime_does_not_claim_a_fast_path():
    instance = TaskModelRouter(
        mode="performance",
        provider="openai",
        primary_model="gpt-primary",
        fast_model="gpt-primary",
    )

    selection = choose(instance)

    assert selection.tier == "primary"
    assert selection.reason_code == "fast_model_unavailable"
