from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from faultweft import (
    AgentEvent,
    ComparisonStatus,
    DifferenceKind,
    EventKind,
    Trace,
    compare_traces,
    trace_to_json,
)
from faultweft.cli import _bounded_comparison, main


_TIME = datetime(2026, 12, 15, tzinfo=timezone.utc)


def make_trace(
    calls: tuple[tuple[str, dict[str, object], dict[str, object], str | None], ...],
    *,
    prefix: str = "base",
    finish: bool = True,
    agent_message: str | None = None,
    run_status: str | None = None,
    run_payload: dict[str, object] | None = None,
    metadata: dict[str, object] | None = None,
) -> Trace:
    events: list[AgentEvent] = []
    for index, (name, arguments, result_payload, result_status) in enumerate(calls):
        call_step = index * 2
        correlation_id = f"{prefix}-correlation-{index}"
        events.append(
            AgentEvent(
                run_id=f"{prefix}-run",
                step_index=call_step,
                kind=EventKind.TOOL_CALL,
                timestamp=_TIME + timedelta(seconds=index),
                payload={"name": name, "arguments": arguments},
                event_id=f"{prefix}-call-{index}",
                correlation_id=correlation_id,
                status="requested",
            )
        )
        events.append(
            AgentEvent(
                run_id=f"{prefix}-run",
                step_index=call_step + 1,
                kind=EventKind.TOOL_RESULT,
                timestamp=_TIME + timedelta(seconds=index, milliseconds=250),
                payload=result_payload,
                event_id=f"{prefix}-result-{index}",
                correlation_id=correlation_id,
                status=result_status,
                duration_ms=250,
            )
        )
    if agent_message is not None:
        events.append(
            AgentEvent(
                run_id=f"{prefix}-run",
                step_index=len(calls) * 2,
                kind=EventKind.AGENT_MESSAGE,
                timestamp=_TIME + timedelta(minutes=1),
                payload={"text": agent_message},
                event_id=f"{prefix}-message",
            )
        )
    if finish:
        events.append(
            AgentEvent(
                run_id=f"{prefix}-run",
                step_index=len(calls) * 2 + (1 if agent_message is not None else 0),
                kind=EventKind.RUN_FINISHED,
                timestamp=_TIME + timedelta(minutes=1),
                payload=run_payload or {},
                event_id=f"{prefix}-finished",
                status=run_status,
            )
        )
    return Trace(
        run_id=f"{prefix}-run",
        trace_id=f"{prefix}-trace",
        events=tuple(events),
        created_at=_TIME + timedelta(days=1),
        metadata=metadata or {},
    )


def call(
    name: str = "search",
    arguments: dict[str, object] | None = None,
    result: dict[str, object] | None = None,
    status: str | None = "ok",
) -> tuple[str, dict[str, object], dict[str, object], str | None]:
    return (
        name,
        {} if arguments is None else arguments,
        {"items": [1]} if result is None else result,
        status,
    )


class CompareTracesTests(unittest.TestCase):
    def test_ignores_run_ids_timestamps_durations_metadata_and_correlation_ids(self) -> None:
        baseline = make_trace((call(),), prefix="baseline", metadata={"note": "old"})
        candidate = make_trace((call(),), prefix="candidate", metadata={"note": "new"})

        comparison = compare_traces(baseline, candidate)

        self.assertEqual(comparison.status, ComparisonStatus.UNCHANGED)
        self.assertEqual(comparison.differences, ())
        self.assertEqual(comparison.issues, ())

    def test_reports_call_name_arguments_result_and_status_changes_without_values(self) -> None:
        baseline = make_trace(
            (call("search", {"secret_key": "old-secret"}, {"token": "old-token"}),),
            prefix="private-baseline",
        )
        candidate = make_trace(
            (call("lookup", {"secret_key": "new-secret"}, {"token": "new-token"}, "failed"),),
            prefix="private-candidate",
        )

        comparison = compare_traces(baseline, candidate)
        serialized = json.dumps(comparison.to_dict())
        categories = {difference.category for difference in comparison.differences}

        self.assertEqual(comparison.status, ComparisonStatus.CHANGED)
        self.assertIn(DifferenceKind.TOOL_NAME_CHANGED, categories)
        self.assertIn(DifferenceKind.TOOL_ARGUMENTS_CHANGED, categories)
        self.assertIn(DifferenceKind.TOOL_RESULT_STATUS_CHANGED, categories)
        self.assertIn(DifferenceKind.TOOL_RESULT_CHANGED, categories)
        for private_text in (
            "old-secret",
            "new-secret",
            "old-token",
            "new-token",
            "secret_key",
            "private-baseline",
            "private-candidate",
        ):
            self.assertNotIn(private_text, serialized)

    def test_boolean_and_integer_arguments_are_different(self) -> None:
        baseline = make_trace((call(arguments={"value": True}),))
        candidate = make_trace((call(arguments={"value": 1}),), prefix="candidate")

        comparison = compare_traces(baseline, candidate)

        self.assertIn(
            DifferenceKind.TOOL_ARGUMENTS_CHANGED,
            {difference.category for difference in comparison.differences},
        )

    def test_reports_added_removed_and_reordered_calls(self) -> None:
        first = call("first")
        second = call("second")
        baseline = make_trace((first, second))
        reordered = make_trace((second, first), prefix="reordered")
        added = make_trace((first, call("extra"), second), prefix="added")
        removed = make_trace((first,), prefix="removed")

        reorder_result = compare_traces(baseline, reordered)
        added_result = compare_traces(baseline, added)
        removed_result = compare_traces(baseline, removed)

        self.assertIn(
            DifferenceKind.TOOL_CALL_ORDER_CHANGED,
            {difference.category for difference in reorder_result.differences},
        )
        self.assertIn(
            DifferenceKind.TOOL_CALL_ADDED,
            {difference.category for difference in added_result.differences},
        )
        self.assertIn(
            DifferenceKind.TOOL_CALL_REMOVED,
            {difference.category for difference in removed_result.differences},
        )

    def test_partial_trace_is_incomplete_even_when_known_behavior_matches(self) -> None:
        baseline = make_trace((call(),), finish=False)
        candidate = make_trace((call(),), prefix="candidate", finish=False)

        comparison = compare_traces(baseline, candidate)

        self.assertEqual(comparison.status, ComparisonStatus.INCOMPLETE)
        self.assertFalse(comparison.differences)
        self.assertEqual({issue.code for issue in comparison.issues}, {"missing_run_finished"})

    def test_missing_correlation_and_orphan_result_are_incomplete(self) -> None:
        call_without_correlation = AgentEvent(
            run_id="broken",
            step_index=0,
            kind=EventKind.TOOL_CALL,
            timestamp=_TIME,
            payload={"name": "search", "arguments": {}},
            event_id="broken-call",
        )
        orphan_result = AgentEvent(
            run_id="broken",
            step_index=1,
            kind=EventKind.TOOL_RESULT,
            timestamp=_TIME + timedelta(seconds=1),
            payload={"items": []},
            event_id="broken-result",
        )
        broken = Trace(
            run_id="broken",
            events=(call_without_correlation, orphan_result),
        )
        complete = make_trace((), prefix="complete")

        comparison = compare_traces(broken, complete)

        self.assertEqual(comparison.status, ComparisonStatus.INCOMPLETE)
        self.assertIn(
            "tool_call_missing_correlation_id",
            {issue.code for issue in comparison.issues},
        )
        self.assertIn(
            "tool_result_missing_correlation_id",
            {issue.code for issue in comparison.issues},
        )

    def test_comparison_does_not_mutate_source_traces(self) -> None:
        baseline = make_trace((call(arguments={"query": "baseline"}),))
        candidate = make_trace((call(arguments={"query": "candidate"}),), prefix="candidate")
        before = (
            baseline.events[0].payload["arguments"]["query"],
            candidate.events[0].payload["arguments"]["query"],
        )

        compare_traces(baseline, candidate)

        self.assertEqual(
            (
                baseline.events[0].payload["arguments"]["query"],
                candidate.events[0].payload["arguments"]["query"],
            ),
            before,
        )

    def test_ambiguous_or_missing_result_makes_comparison_incomplete(self) -> None:
        base = make_trace((call(),), finish=False)
        call_event = base.events[0]
        call_event_duplicate_result = AgentEvent(
            run_id=base.run_id,
            step_index=2,
            kind=EventKind.TOOL_RESULT,
            timestamp=_TIME + timedelta(seconds=2),
            payload={"items": [2]},
            event_id="extra-result",
            correlation_id=call_event.correlation_id,
        )
        ambiguous = Trace(
            run_id=base.run_id,
            trace_id=base.trace_id,
            events=(*base.events, call_event_duplicate_result),
        )
        missing = make_trace((), prefix="missing")
        no_result = Trace(
            run_id="no-result",
            events=(
                AgentEvent(
                    run_id="no-result",
                    step_index=0,
                    kind=EventKind.TOOL_CALL,
                    timestamp=_TIME,
                    payload={"name": "search", "arguments": {}},
                    event_id="orphan-call",
                    correlation_id="orphan-call-correlation",
                ),
            ),
        )

        ambiguous_result = compare_traces(ambiguous, missing)
        missing_result = compare_traces(no_result, missing)

        self.assertEqual(ambiguous_result.status, ComparisonStatus.INCOMPLETE)
        self.assertIn("ambiguous_tool_result", {issue.code for issue in ambiguous_result.issues})
        self.assertEqual(missing_result.status, ComparisonStatus.INCOMPLETE)
        self.assertIn("tool_call_missing_result", {issue.code for issue in missing_result.issues})

    def test_ignores_agent_messages_but_compares_run_completion(self) -> None:
        baseline_message = make_trace(
            (call(),),
            agent_message="first wording",
            run_status="success",
            run_payload={"answer": "same"},
        )
        candidate_message = make_trace(
            (call(),),
            prefix="message-candidate",
            agent_message="different wording",
            run_status="success",
            run_payload={"answer": "same"},
        )
        message_comparison = compare_traces(baseline_message, candidate_message)
        self.assertEqual(message_comparison.status, ComparisonStatus.UNCHANGED)

        baseline = make_trace((call(),), run_status="success", run_payload={"answer": "one"})
        candidate = make_trace(
            (call(),),
            prefix="candidate",
            run_status="failed",
            run_payload={"answer": "two"},
        )

        comparison = compare_traces(baseline, candidate)

        categories = {difference.category for difference in comparison.differences}
        self.assertIn(DifferenceKind.RUN_STATUS_CHANGED, categories)
        self.assertIn(DifferenceKind.RUN_OUTPUT_CHANGED, categories)


class CompareCliTests(unittest.TestCase):
    def test_compare_command_emits_safe_json_and_text(self) -> None:
        baseline = make_trace((call(arguments={"query": "never-show-this"}),))
        candidate = make_trace((call(arguments={"query": "different-secret"}),), prefix="new")
        with tempfile.TemporaryDirectory() as directory:
            baseline_path = Path(directory) / "baseline.json"
            candidate_path = Path(directory) / "candidate.json"
            baseline_path.write_text(trace_to_json(baseline), encoding="utf-8")
            candidate_path.write_text(trace_to_json(candidate), encoding="utf-8")

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = main(
                    ["compare", str(baseline_path), str(candidate_path), "--format", "json"]
                )
            report = json.loads(stdout.getvalue())

            self.assertEqual(code, 0)
            self.assertEqual(report["status"], "changed")
            self.assertEqual(report["differences"][0]["category"], "tool_arguments_changed")
            self.assertNotIn("never-show-this", stdout.getvalue())
            self.assertNotIn("different-secret", stdout.getvalue())

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = main(["compare", str(baseline_path), str(candidate_path)])
            self.assertEqual(code, 0)
            self.assertIn("Replay comparison: changed", stdout.getvalue())
            self.assertNotIn("never-show-this", stdout.getvalue())

    def test_compare_output_respects_the_size_limit(self) -> None:
        baseline = make_trace(())
        candidate = make_trace(tuple(call(f"tool-{index}") for index in range(8)), prefix="many")
        comparison = compare_traces(baseline, candidate)

        with patch("faultweft.cli.MAX_REPORT_BYTES", 500):
            json_output = _bounded_comparison(comparison, "json")
            text_output = _bounded_comparison(comparison, "text")

        self.assertLessEqual(len(json_output.encode("utf-8")), 500)
        self.assertTrue(json.loads(json_output)["truncated"])
        self.assertLessEqual(len(text_output.encode("utf-8")), 500)
        self.assertIn("Output truncated", text_output)

    def test_compare_command_returns_file_error_for_missing_input(self) -> None:
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = main(
                ["compare", "missing-baseline.json", "missing-candidate.json", "--format", "json"]
            )

        self.assertEqual(code, 3)
        self.assertEqual(json.loads(stderr.getvalue())["code"], "FILE.IO")


if __name__ == "__main__":
    unittest.main()
