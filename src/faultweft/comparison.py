"""Compare replayable tool behavior in two validated traces."""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import StrEnum
import json
from typing import Any, Literal

from faultweft.models import AgentEvent, EventKind, Trace
from faultweft.serialization import (
    SCHEMA_VERSION,
    TraceFormatError,
    _trace_to_dict_unredacted,
    trace_from_dict,
)


class ReplayComparisonError(ValueError):
    """Raised when comparison inputs are not valid FaultWeft traces."""


class ComparisonStatus(StrEnum):
    """Overall comparison result."""

    UNCHANGED = "unchanged"
    CHANGED = "changed"
    INCOMPLETE = "incomplete"


class DifferenceKind(StrEnum):
    """Safe labels for behavior changes; values and payload paths are omitted."""

    TOOL_CALL_ADDED = "tool_call_added"
    TOOL_CALL_REMOVED = "tool_call_removed"
    TOOL_CALL_ORDER_CHANGED = "tool_call_order_changed"
    TOOL_NAME_CHANGED = "tool_name_changed"
    TOOL_ARGUMENTS_CHANGED = "tool_arguments_changed"
    TOOL_CALL_STATUS_CHANGED = "tool_call_status_changed"
    TOOL_RESULT_STATUS_CHANGED = "tool_result_status_changed"
    TOOL_RESULT_CHANGED = "tool_result_changed"
    RUN_STATUS_CHANGED = "run_status_changed"
    RUN_OUTPUT_CHANGED = "run_output_changed"


@dataclass(frozen=True, slots=True)
class ReplayDifference:
    """One behavior difference, identified only by category and safe step indexes."""

    category: DifferenceKind
    baseline_step_index: int | None
    candidate_step_index: int | None


@dataclass(frozen=True, slots=True)
class ComparisonIssue:
    """A trace condition that prevents a complete comparison."""

    side: Literal["baseline", "candidate"]
    code: str
    step_index: int | None = None


@dataclass(frozen=True, slots=True)
class ReplayComparison:
    """Privacy-safe summary of a baseline/candidate replay comparison."""

    status: ComparisonStatus
    differences: tuple[ReplayDifference, ...]
    issues: tuple[ComparisonIssue, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe report without payload values, IDs, or argument paths."""
        return {
            "schema_version": SCHEMA_VERSION,
            "status": self.status.value,
            "difference_count": len(self.differences),
            "differences": [
                {
                    "category": difference.category.value,
                    "baseline_step_index": difference.baseline_step_index,
                    "candidate_step_index": difference.candidate_step_index,
                }
                for difference in self.differences
            ],
            "issue_count": len(self.issues),
            "issues": [
                {
                    "side": issue.side,
                    "code": issue.code,
                    "step_index": issue.step_index,
                }
                for issue in self.issues
            ],
        }


@dataclass(frozen=True, slots=True)
class _Interaction:
    call: AgentEvent
    result: AgentEvent
    name: str
    arguments: dict[str, Any]
    signature: str


def compare_traces(baseline: Trace, candidate: Trace) -> ReplayComparison:
    """Compare tool calls/results and run completion without executing tools.

    Volatile trace/event/correlation IDs, timestamps, durations, source labels,
    metadata, and non-tool agent messages are ignored. Correlation IDs are used
    only to pair calls with results inside each trace. Argument and result values
    are compared in memory but are never copied into the returned report.
    """
    baseline_trace = _validated_trace(baseline)
    candidate_trace = _validated_trace(candidate)

    baseline_interactions, baseline_issues = _interactions(baseline_trace, "baseline")
    candidate_interactions, candidate_issues = _interactions(candidate_trace, "candidate")
    issues = tuple((*baseline_issues, *candidate_issues))

    differences = list(_compare_interactions(baseline_interactions, candidate_interactions))
    differences.extend(_compare_run_completion(baseline_trace, candidate_trace))
    if issues:
        status = ComparisonStatus.INCOMPLETE
    elif differences:
        status = ComparisonStatus.CHANGED
    else:
        status = ComparisonStatus.UNCHANGED
    return ReplayComparison(status, tuple(differences), issues)


def _validated_trace(trace: Trace) -> Trace:
    if not isinstance(trace, Trace):
        raise ReplayComparisonError("comparison inputs must be Trace instances")
    try:
        return trace_from_dict(_trace_to_dict_unredacted(trace))
    except (TraceFormatError, TypeError, ValueError, RecursionError) as exc:
        raise ReplayComparisonError("comparison input is not a valid trace") from exc


def _interactions(
    trace: Trace,
    side: Literal["baseline", "candidate"],
) -> tuple[tuple[_Interaction, ...], tuple[ComparisonIssue, ...]]:
    events = trace.events
    finish_events = [event for event in events if event.kind == EventKind.RUN_FINISHED]
    first_finish_step = finish_events[0].step_index if finish_events else None
    issues: list[ComparisonIssue] = []

    if not finish_events:
        issues.append(ComparisonIssue(side, "missing_run_finished"))
    elif len(finish_events) > 1:
        for event in finish_events[1:]:
            issues.append(ComparisonIssue(side, "duplicate_run_finished", event.step_index))
    if first_finish_step is not None:
        for event in events:
            if event.step_index > first_finish_step:
                issues.append(ComparisonIssue(side, "event_after_run_finished", event.step_index))

    calls = [event for event in events if event.kind == EventKind.TOOL_CALL]
    results = [event for event in events if event.kind == EventKind.TOOL_RESULT]
    calls_by_id: dict[str, list[AgentEvent]] = {}
    results_by_id: dict[str, list[AgentEvent]] = {}
    for event in calls:
        if event.correlation_id is not None:
            calls_by_id.setdefault(event.correlation_id, []).append(event)
    for event in results:
        if event.correlation_id is not None:
            results_by_id.setdefault(event.correlation_id, []).append(event)

    for result in results:
        correlation_id = result.correlation_id
        if correlation_id is None:
            issues.append(
                ComparisonIssue(side, "tool_result_missing_correlation_id", result.step_index)
            )
        elif len(calls_by_id.get(correlation_id, ())) == 0:
            issues.append(ComparisonIssue(side, "tool_result_without_call", result.step_index))

    interactions: list[_Interaction] = []
    for call in calls:
        correlation_id = call.correlation_id
        if correlation_id is None:
            issues.append(
                ComparisonIssue(side, "tool_call_missing_correlation_id", call.step_index)
            )
            continue
        if len(calls_by_id.get(correlation_id, ())) != 1:
            issues.append(ComparisonIssue(side, "ambiguous_tool_call_correlation", call.step_index))
            continue

        name = call.payload.get("name")
        arguments = call.payload.get("arguments", {})
        if not isinstance(name, str) or not name.strip():
            issues.append(ComparisonIssue(side, "invalid_tool_name", call.step_index))
            continue
        if not isinstance(arguments, dict):
            issues.append(ComparisonIssue(side, "invalid_tool_arguments", call.step_index))
            continue

        following_results = [
            result
            for result in results_by_id.get(correlation_id, ())
            if result.step_index > call.step_index
            and (first_finish_step is None or result.step_index < first_finish_step)
        ]
        if not following_results:
            issues.append(ComparisonIssue(side, "tool_call_missing_result", call.step_index))
            continue
        if len(following_results) != 1:
            issues.append(ComparisonIssue(side, "ambiguous_tool_result", call.step_index))
            continue

        result = following_results[0]
        try:
            signature = json.dumps(
                [name, arguments],
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            )
        except (TypeError, ValueError, RecursionError):
            issues.append(ComparisonIssue(side, "invalid_tool_arguments", call.step_index))
            continue
        interactions.append(_Interaction(call, result, name, arguments, signature))

    return tuple(interactions), tuple(issues)


def _compare_interactions(
    baseline: tuple[_Interaction, ...],
    candidate: tuple[_Interaction, ...],
) -> tuple[ReplayDifference, ...]:
    matcher = SequenceMatcher(
        None,
        [interaction.signature for interaction in baseline],
        [interaction.signature for interaction in candidate],
    )
    differences: list[ReplayDifference] = []
    removed: list[_Interaction] = []
    added: list[_Interaction] = []
    for opcode, left_start, left_end, right_start, right_end in matcher.get_opcodes():
        if opcode == "equal":
            pairs = zip(baseline[left_start:left_end], candidate[right_start:right_end])
            for left, right in pairs:
                differences.extend(_compare_pair(left, right))
        elif opcode == "delete":
            removed.extend(baseline[left_start:left_end])
        elif opcode == "insert":
            added.extend(candidate[right_start:right_end])
        else:  # replace
            left_items = baseline[left_start:left_end]
            right_items = candidate[right_start:right_end]
            paired_count = min(len(left_items), len(right_items))
            for index in range(paired_count):
                differences.extend(_compare_pair(left_items[index], right_items[index]))
            removed.extend(left_items[paired_count:])
            added.extend(right_items[paired_count:])

    added_by_signature: dict[str, list[tuple[int, _Interaction]]] = {}
    for index, item in enumerate(added):
        added_by_signature.setdefault(item.signature, []).append((index, item))
    added_positions: dict[str, int] = {}
    moved_removed: set[int] = set()
    moved_added: set[int] = set()
    for removed_index, item in enumerate(removed):
        candidates = added_by_signature.get(item.signature, [])
        candidate_position = added_positions.get(item.signature, 0)
        if candidate_position >= len(candidates):
            continue
        added_index, candidate_item = candidates[candidate_position]
        added_positions[item.signature] = candidate_position + 1
        moved_removed.add(removed_index)
        moved_added.add(added_index)
        differences.append(
            ReplayDifference(
                DifferenceKind.TOOL_CALL_ORDER_CHANGED,
                item.call.step_index,
                candidate_item.call.step_index,
            )
        )

    differences.extend(
        ReplayDifference(DifferenceKind.TOOL_CALL_REMOVED, item.call.step_index, None)
        for index, item in enumerate(removed)
        if index not in moved_removed
    )
    differences.extend(
        ReplayDifference(DifferenceKind.TOOL_CALL_ADDED, None, item.call.step_index)
        for index, item in enumerate(added)
        if index not in moved_added
    )
    return tuple(differences)


def _compare_pair(left: _Interaction, right: _Interaction) -> tuple[ReplayDifference, ...]:
    differences: list[ReplayDifference] = []
    left_step = left.call.step_index
    right_step = right.call.step_index
    if left.name != right.name:
        differences.append(
            ReplayDifference(DifferenceKind.TOOL_NAME_CHANGED, left_step, right_step)
        )
    if not _strict_json_equal(left.arguments, right.arguments):
        differences.append(
            ReplayDifference(DifferenceKind.TOOL_ARGUMENTS_CHANGED, left_step, right_step)
        )
    if left.call.status != right.call.status:
        differences.append(
            ReplayDifference(DifferenceKind.TOOL_CALL_STATUS_CHANGED, left_step, right_step)
        )
    if left.result.status != right.result.status:
        differences.append(
            ReplayDifference(
                DifferenceKind.TOOL_RESULT_STATUS_CHANGED,
                left.result.step_index,
                right.result.step_index,
            )
        )
    if not _strict_json_equal(left.result.payload, right.result.payload):
        differences.append(
            ReplayDifference(
                DifferenceKind.TOOL_RESULT_CHANGED,
                left.result.step_index,
                right.result.step_index,
            )
        )
    return tuple(differences)


def _compare_run_completion(
    baseline: Trace,
    candidate: Trace,
) -> tuple[ReplayDifference, ...]:
    left = next((event for event in baseline.events if event.kind == EventKind.RUN_FINISHED), None)
    right = next(
        (event for event in candidate.events if event.kind == EventKind.RUN_FINISHED),
        None,
    )
    if left is None or right is None:
        return ()

    differences: list[ReplayDifference] = []
    if left.status != right.status:
        differences.append(
            ReplayDifference(
                DifferenceKind.RUN_STATUS_CHANGED,
                left.step_index,
                right.step_index,
            )
        )
    if not _strict_json_equal(left.payload, right.payload):
        differences.append(
            ReplayDifference(
                DifferenceKind.RUN_OUTPUT_CHANGED,
                left.step_index,
                right.step_index,
            )
        )
    return tuple(differences)


def _strict_json_equal(left: Any, right: Any) -> bool:
    """Compare JSON recursively while keeping booleans distinct from numbers."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _strict_json_equal(left[key], right[key]) for key in left
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            _strict_json_equal(left_item, right_item) for left_item, right_item in zip(left, right)
        )
    return bool(left == right)
