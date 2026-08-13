from core.autonomy import build_execution_plan, verify_execution


def test_coding_change_plan_requires_tools_and_retries():
    plan = build_execution_plan("修复代码并运行测试", "coding")

    assert plan["requires_tools"] is True
    assert plan["max_iterations"] == 3
    assert "运行验证并修正失败" in plan["steps"]
    assert "run_project_command" in plan["evidence_tools"]


def test_persistent_behavior_change_requires_write_evidence():
    plan = build_execution_plan(
        "按照这篇文章调整一下我们的对话的AI味，还有各种输出文字都要注意",
        "coding",
    )

    assert plan["requires_tools"] is True
    assert "write_workspace_file" in plan["evidence_tools"]
    decision = verify_execution(
        plan,
        {
            "mode": "qwen",
            "tool_trace": [{"name": "read_workspace_file", "success": True}],
        },
        1,
    )
    assert decision["status"] == "retry"


def test_conversation_plan_does_not_force_tools():
    plan = build_execution_plan("我刚刚到家", "conversation")

    assert plan["requires_tools"] is False
    assert plan["max_iterations"] == 3


def test_read_only_coding_plan_exposes_only_read_evidence():
    plan = build_execution_plan(
        "读取 config/settings.py 后解释配置优先级，不要改代码",
        "coding",
    )

    assert plan["requires_tools"] is True
    assert plan["evidence_tools"] == [
        "read_workspace_file",
        "list_workspace_files",
        "read_web_page",
        "read_tool_output",
    ]


def test_design_only_n8n_plan_does_not_call_external_service():
    plan = build_execution_plan(
        "用 n8n 设计一个每天汇总新闻的自动化工作流",
        "automation",
    )

    assert plan["requires_tools"] is False
    assert plan["evidence_tools"] == []


def test_verifier_retries_when_action_has_no_tool_evidence():
    decision = verify_execution(
        {"requires_tools": True, "max_iterations": 3},
        {"mode": "qwen", "tool_trace": []},
        1,
    )

    assert decision["retry"] is True
    assert "没有工具证据" in decision["reason"]


def test_verifier_retries_failed_tool_then_stops_at_limit():
    plan = {"requires_tools": True, "max_iterations": 2}
    result = {
        "mode": "qwen",
        "tool_trace": [{"name": "run_project_command", "success": False}],
    }

    assert verify_execution(plan, result, 1)["status"] == "retry"
    assert verify_execution(plan, result, 2)["status"] == "incomplete"


def test_verifier_accepts_successful_tool_evidence():
    decision = verify_execution(
        {"requires_tools": True, "max_iterations": 3},
        {
            "mode": "qwen",
            "tool_trace": [{"name": "write_workspace_file", "success": True}],
        },
        1,
    )

    assert decision["status"] == "complete"
    assert decision["retry"] is False


def test_codex_request_requires_codex_evidence_not_just_file_listing():
    plan = build_execution_plan("调用 Codex 删除没用的文件", "coding")
    decision = verify_execution(
        plan,
        {
            "mode": "qwen",
            "tool_trace": [{"name": "list_workspace_files", "success": True}],
        },
        1,
    )

    assert plan["evidence_tools"] == ["delegate_to_codex"]
    assert decision["status"] == "retry"
    assert "只有检查或准备动作" in decision["reason"]


def test_verifier_continues_when_answer_only_announces_validation():
    plan = {"requires_tools": False, "max_iterations": 3}
    result = {
        "mode": "qwen",
        "tool_trace": [{"name": "delegate_to_codex", "success": True}],
        "result": "Codex 落地了，我验收一下实际改动，不能只听它说。",
    }

    decision = verify_execution(plan, result, 1)

    assert decision["status"] == "retry"
    assert decision["retry"] is True
    assert "不要结束本轮" in decision["reason"]


def test_verifier_marks_repeated_next_step_promise_incomplete_at_limit():
    decision = verify_execution(
        {"requires_tools": False, "max_iterations": 2},
        {
            "mode": "qwen",
            "tool_trace": [],
            "result": "接下来我会运行测试。",
        },
        2,
    )

    assert decision["status"] == "incomplete"
    assert decision["retry"] is False


def test_verifier_continues_for_short_progress_only_action():
    decision = verify_execution(
        {"requires_tools": False, "max_iterations": 3},
        {
            "mode": "qwen",
            "tool_trace": [
                {"name": "read_workspace_file", "success": True}
            ],
            "result": "再读几个关键的 lib 文件和剩余脚本。",
        },
        1,
    )

    assert decision["status"] == "retry"
    assert decision["retry"] is True
