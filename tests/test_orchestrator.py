"""Test conservative decomposition and bounded, honest synthesis."""

from core.orchestrator import (
    MAX_SUBTASK_RESULT_CHARACTERS,
    bounded_subtask_result,
    decompose_independent_subtasks,
    synthesize_subtask_results,
)


def test_cross_domain_deliverables_are_stable_sequential_subtasks():
    first = decompose_independent_subtasks("写一篇产品文章，同时分析 Python 代码风险")
    second = decompose_independent_subtasks("写一篇产品文章，同时分析 Python 代码风险")

    assert len(first) == 2
    assert first == second
    assert [item["task_type"] for item in first] == ["writing", "coding"]
    assert all(item["status"] == "pending" for item in first)


def test_dependent_fix_and_test_chain_stays_single_task():
    assert decompose_independent_subtasks("修复代码并且运行测试") == []
    assert decompose_independent_subtasks("修复代码；然后运行测试") == []


def test_explicit_list_of_deliverables_is_split():
    subtasks = decompose_independent_subtasks(
        "1. 写一份产品文案\n2. 调研向量数据库\n3. 分析项目风险"
    )

    assert len(subtasks) == 3
    assert len({item["id"] for item in subtasks}) == 3


def test_checkpoint_result_is_bounded():
    result = bounded_subtask_result(
        {
            "status": "success",
            "result": "x" * 10_000,
            "tool_trace": [{"name": "read", "success": True, "summary": "y" * 2_000}] * 30,
        }
    )

    assert len(result["result"]) == MAX_SUBTASK_RESULT_CHARACTERS
    assert len(result["tool_evidence"]) == 20
    assert len(result["tool_evidence"][0]["summary"]) == 500


def test_synthesis_discloses_incomplete_subtask():
    subtasks = decompose_independent_subtasks("写产品文章，同时分析 Python 风险")
    subtasks[0]["status"] = "complete"
    subtasks[0]["verification"] = {"status": "complete"}
    subtasks[0]["result"] = {"result": "文章完成", "tool_evidence": []}
    subtasks[1]["status"] = "incomplete"
    subtasks[1]["verification"] = {"status": "incomplete"}
    subtasks[1]["result"] = {"result": "分析未完成", "tool_evidence": []}

    result = synthesize_subtask_results(subtasks)

    assert result["status"] == "incomplete"
    assert "[incomplete]" in result["result"]
    assert len(result["evidence"]) == 2
