"""Compatibility imports for :mod:`core.routing.orchestrator`."""

from core.routing.orchestrator import (
    MAX_SUBTASK_RESULT_CHARACTERS,
    SubtaskState,
    bounded_subtask_result,
    decompose_independent_subtasks,
    synthesize_subtask_results,
)

__all__ = [
    "MAX_SUBTASK_RESULT_CHARACTERS",
    "SubtaskState",
    "bounded_subtask_result",
    "decompose_independent_subtasks",
    "synthesize_subtask_results",
]
