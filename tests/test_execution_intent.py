from core.execution_intent import analyze_execution_intent


def test_persistent_behavior_change_is_one_shared_operational_intent():
    signals = analyze_execution_intent(
        "按照这篇文章调整一下我们的对话的AI味，还有各种输出文字都要注意"
    )

    assert signals.write is True
    assert signals.operational_route is True
    assert signals.requires_action is True
    assert signals.matched_write_marker == "调整"
    assert signals.matched_target == "我们的对话"


def test_explicit_read_only_request_never_becomes_operational_write():
    signals = analyze_execution_intent("只读 soul.md，分析应该怎么修改，不要修改文件")

    assert signals.read_only is True
    assert signals.write is False
    assert signals.operational_route is False


def test_permission_diagnostic_routes_to_work_without_granting_write():
    signals = analyze_execution_intent("你是主agent，你都没有写权限？")

    assert signals.capability_diagnostic is True
    assert signals.operational_route is True
    assert signals.write is False
    assert signals.requires_action is False


def test_service_integration_is_a_write_action_with_an_operational_target():
    signals = analyze_execution_intent("接入 MCP 服务")

    assert signals.write is True
    assert signals.operational_route is True
    assert signals.matched_target == "服务"


def test_plain_change_word_with_ui_target_is_an_operational_write():
    signals = analyze_execution_intent("把挡住会话列表的浮动弹层改成内联展开")

    assert signals.read_only is False
    assert signals.write is True
    assert signals.operational_route is True
    assert signals.matched_write_marker == "改"
    assert signals.matched_target == "弹层"


def test_plain_change_word_still_respects_explicit_read_only_negation():
    signals = analyze_execution_intent("只分析这个界面怎么改，不要改文件")

    assert signals.read_only is True
    assert signals.write is False
    assert signals.operational_route is False
