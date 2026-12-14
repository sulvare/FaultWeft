from datetime import datetime, timezone
import unittest

from faultweft import (
    AgentEvent,
    EventKind,
    KnownToolsInvariant,
    ToolArgumentsInvariant,
    ToolArgumentTypesInvariant,
    ToolArgumentValuesInvariant,
    ToolArgumentRangesInvariant,
    ToolPrecedenceInvariant,
    ToolResultBeforeToolInvariant,
    ToolSequenceInvariant,
    Trace,
    TraceAnalysisError,
    analyze_trace,
)


def make_trace(kinds: tuple[EventKind, ...]) -> Trace:
    events = tuple(
        AgentEvent(
            run_id="analysis-run",
            step_index=index,
            kind=kind,
            timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
            payload={"message": "private error detail"},
            event_id=f"event-{index}",
        )
        for index, kind in enumerate(kinds)
    )
    return Trace(run_id="analysis-run", events=events)


class AnalysisTests(unittest.TestCase):
    def test_lifecycle_findings_report_events_after_run_finished(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "lifecycle-run",
            (
                AgentEvent(
                    "lifecycle-run",
                    0,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="lifecycle-finish",
                ),
                AgentEvent(
                    "lifecycle-run",
                    1,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "search"},
                    event_id="call-after-finish",
                ),
            ),
        )

        findings = analyze_trace(trace)
        lifecycle_findings = [
            finding for finding in findings if finding.rule_id == "event-after-run-finished"
        ]

        self.assertEqual(len(lifecycle_findings), 1)
        self.assertEqual(
            [evidence.event_id for evidence in lifecycle_findings[0].evidence],
            ["[REDACTED]:event:1", "[REDACTED]:event:0"],
        )

    def test_lifecycle_findings_report_duplicate_terminal_events(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "lifecycle-run",
            (
                AgentEvent(
                    "lifecycle-run",
                    0,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="first-finish",
                ),
                AgentEvent(
                    "lifecycle-run",
                    1,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="second-finish",
                ),
            ),
        )

        lifecycle_findings = [
            finding
            for finding in analyze_trace(trace)
            if finding.rule_id == "duplicate-run-finished"
        ]

        self.assertEqual(len(lifecycle_findings), 1)
        self.assertEqual(
            [evidence.event_id for evidence in lifecycle_findings[0].evidence],
            ["[REDACTED]:event:1", "[REDACTED]:event:0"],
        )

    def test_partial_trace_has_no_lifecycle_finding(self) -> None:
        trace = make_trace((EventKind.TOOL_CALL,))

        lifecycle_findings = [
            finding
            for finding in analyze_trace(trace)
            if finding.rule_id in {"event-after-run-finished", "duplicate-run-finished"}
        ]

        self.assertEqual(lifecycle_findings, [])

    def test_unmatched_tool_results_are_reported(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        traces = (
            Trace(
                "result-run",
                (
                    AgentEvent(
                        "result-run",
                        0,
                        EventKind.TOOL_RESULT,
                        timestamp,
                        event_id="result-without-id",
                    ),
                ),
            ),
            Trace(
                "result-run",
                (
                    AgentEvent(
                        "result-run",
                        0,
                        EventKind.TOOL_RESULT,
                        timestamp,
                        event_id="result-unknown-id",
                        correlation_id="unknown-call",
                    ),
                ),
            ),
            Trace(
                "result-run",
                (
                    AgentEvent(
                        "result-run",
                        0,
                        EventKind.TOOL_RESULT,
                        timestamp,
                        event_id="result-before-call",
                        correlation_id="later-call",
                    ),
                    AgentEvent(
                        "result-run",
                        1,
                        EventKind.TOOL_CALL,
                        timestamp,
                        event_id="later-call",
                        correlation_id="later-call",
                    ),
                ),
            ),
            Trace(
                "result-run",
                (
                    AgentEvent(
                        "result-run",
                        0,
                        EventKind.TOOL_CALL,
                        timestamp,
                        event_id="first-call",
                        correlation_id="shared-call-id",
                    ),
                    AgentEvent(
                        "result-run",
                        1,
                        EventKind.TOOL_CALL,
                        timestamp,
                        event_id="second-call",
                        correlation_id="shared-call-id",
                    ),
                    AgentEvent(
                        "result-run",
                        2,
                        EventKind.TOOL_RESULT,
                        timestamp,
                        event_id="ambiguous-result",
                        correlation_id="shared-call-id",
                    ),
                ),
            ),
        )

        expected_result_steps = (0, 0, 0, 2)
        for trace, expected_step in zip(traces, expected_result_steps, strict=True):
            with self.subTest(result=expected_step):
                findings = [
                    finding
                    for finding in analyze_trace(trace)
                    if finding.rule_id == "tool-result-without-call"
                ]
                self.assertEqual(len(findings), 1)
                self.assertEqual(
                    findings[0].evidence[0].event_id,
                    f"[REDACTED]:event:{expected_step}",
                )

    def make_tool_attempt(
        self,
        index: int,
        *,
        arguments: dict[str, object],
        name: str = "search",
        status: str = "failed",
    ) -> tuple[AgentEvent, AgentEvent]:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        correlation_id = f"interaction-{index}"
        call = AgentEvent(
            "analysis-run",
            index * 2,
            EventKind.TOOL_CALL,
            timestamp,
            {"name": name, "arguments": arguments},
            event_id=f"call-{index}",
            correlation_id=correlation_id,
        )
        result = AgentEvent(
            "analysis-run",
            index * 2 + 1,
            EventKind.TOOL_RESULT,
            timestamp,
            {"status": status, "output": "private result output"},
            event_id=f"result-{index}",
            correlation_id=correlation_id,
        )
        return call, result

    def make_result_order_event(
        self,
        step_index: int,
        kind: EventKind,
        *,
        event_id: str,
        name: str | None = None,
        correlation_id: str | None = None,
        payload: dict[str, object] | None = None,
    ) -> AgentEvent:
        event_payload = payload if payload is not None else {}
        if name is not None:
            event_payload = {**event_payload, "name": name}
        return AgentEvent(
            "result-order-run",
            step_index,
            kind,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            event_payload,
            event_id=event_id,
            correlation_id=correlation_id,
        )

    def test_explicit_error_event_creates_evidence_finding(self) -> None:
        findings = analyze_trace(make_trace((EventKind.ERROR,)))

        self.assertEqual(len(findings), 1)
        finding = findings[0]
        self.assertEqual(finding.rule_id, "explicit-error-event")
        self.assertEqual(finding.evidence[0].event_id, "[REDACTED]:event:0")
        self.assertEqual(finding.evidence[0].step_index, 0)
        self.assertTrue(finding.deterministic)
        self.assertEqual(finding.confidence, "high")

    def test_findings_are_stable_for_the_same_trace(self) -> None:
        trace = make_trace((EventKind.ERROR,))

        first = analyze_trace(trace)
        second = analyze_trace(trace)

        self.assertEqual(first, second)
        self.assertEqual(first[0].finding_id, second[0].finding_id)

    def test_one_finding_is_created_for_each_error_event(self) -> None:
        findings = analyze_trace(
            make_trace((EventKind.ERROR, EventKind.AGENT_MESSAGE, EventKind.ERROR))
        )

        self.assertEqual(len(findings), 2)
        self.assertEqual([item.evidence[0].step_index for item in findings], [0, 2])
        self.assertNotEqual(findings[0].finding_id, findings[1].finding_id)

    def test_non_error_events_do_not_create_findings(self) -> None:
        trace = make_trace((EventKind.TOOL_CALL, EventKind.AGENT_MESSAGE))

        self.assertEqual(analyze_trace(trace), ())

    def test_failed_tool_result_creates_a_finding(self) -> None:
        call = AgentEvent(
            run_id="analysis-run",
            step_index=0,
            kind=EventKind.TOOL_CALL,
            timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
            event_id="failed-tool-call",
            correlation_id="failed-tool-interaction",
        )
        event = AgentEvent(
            run_id="analysis-run",
            step_index=1,
            kind=EventKind.TOOL_RESULT,
            timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
            payload={"status": "failed", "output": "private tool output"},
            event_id="failed-tool-event",
            correlation_id="failed-tool-interaction",
        )
        trace = Trace(run_id="analysis-run", events=(call, event))

        findings = analyze_trace(trace)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].rule_id, "failed-tool-result")
        self.assertEqual(findings[0].category, "tool_error")
        self.assertEqual(findings[0].evidence[0].event_id, "[REDACTED]:event:1")
        self.assertNotIn("private tool output", repr(findings))

    def test_failed_status_values_are_case_and_space_insensitive(self) -> None:
        for index, status in enumerate(("error", " FAILURE ", "Failed")):
            with self.subTest(status=status):
                correlation_id = f"failed-status-{index}"
                call = AgentEvent(
                    run_id="analysis-run",
                    step_index=0,
                    kind=EventKind.TOOL_CALL,
                    timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
                    event_id=f"failed-call-{index}",
                    correlation_id=correlation_id,
                )
                event = AgentEvent(
                    run_id="analysis-run",
                    step_index=1,
                    kind=EventKind.TOOL_RESULT,
                    timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
                    payload={"status": status},
                    event_id=f"failed-{index}",
                    correlation_id=correlation_id,
                )
                findings = analyze_trace(Trace("analysis-run", (call, event)))
                self.assertEqual(len(findings), 1)
                self.assertEqual(findings[0].rule_id, "failed-tool-result")

    def test_unrecognized_or_nested_status_is_not_inferred(self) -> None:
        events = (
            AgentEvent(
                "analysis-run",
                0,
                EventKind.TOOL_CALL,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                event_id="warning-call",
                correlation_id="warning-interaction",
            ),
            AgentEvent(
                "analysis-run",
                1,
                EventKind.TOOL_CALL,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                event_id="nested-call",
                correlation_id="nested-interaction",
            ),
            AgentEvent(
                "analysis-run",
                2,
                EventKind.TOOL_RESULT,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                {"status": "warning"},
                event_id="warning-result",
                correlation_id="warning-interaction",
            ),
            AgentEvent(
                "analysis-run",
                3,
                EventKind.TOOL_RESULT,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                {"details": {"status": "failed"}},
                event_id="nested-failure",
                correlation_id="nested-interaction",
            ),
        )

        self.assertEqual(analyze_trace(Trace("analysis-run", events)), ())

    def test_missing_result_is_reported_only_after_run_finished(self) -> None:
        call = AgentEvent(
            "analysis-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search"},
            event_id="call-1",
            correlation_id="interaction-1",
        )
        unfinished = Trace("analysis-run", (call,))
        finished = AgentEvent(
            "analysis-run",
            1,
            EventKind.RUN_FINISHED,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            event_id="finish-1",
        )

        self.assertEqual(analyze_trace(unfinished), ())
        findings = analyze_trace(Trace("analysis-run", (call, finished)))
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].rule_id, "missing-tool-result")
        self.assertEqual(findings[0].severity.value, "warning")
        self.assertEqual(
            [item.event_id for item in findings[0].evidence],
            ["[REDACTED]:event:0", "[REDACTED]:event:1"],
        )

    def test_correlated_result_prevents_missing_result_finding(self) -> None:
        events = (
            AgentEvent(
                "analysis-run",
                0,
                EventKind.TOOL_CALL,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                event_id="call-1",
                correlation_id="interaction-1",
            ),
            AgentEvent(
                "analysis-run",
                1,
                EventKind.TOOL_RESULT,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                {"status": "ok"},
                event_id="result-1",
                correlation_id="interaction-1",
            ),
            AgentEvent(
                "analysis-run",
                2,
                EventKind.RUN_FINISHED,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                event_id="finish-1",
            ),
        )

        self.assertEqual(analyze_trace(Trace("analysis-run", events)), ())

    def test_result_must_follow_call_and_precede_run_finished(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        result_before_call = (
            AgentEvent(
                "analysis-run",
                0,
                EventKind.TOOL_RESULT,
                timestamp,
                {"status": "ok"},
                event_id="early-result",
                correlation_id="interaction-1",
            ),
            AgentEvent(
                "analysis-run",
                1,
                EventKind.TOOL_CALL,
                timestamp,
                event_id="call-1",
                correlation_id="interaction-1",
            ),
            AgentEvent("analysis-run", 2, EventKind.RUN_FINISHED, timestamp, event_id="finish-1"),
        )
        result_after_finish = (
            AgentEvent(
                "analysis-run",
                0,
                EventKind.TOOL_CALL,
                timestamp,
                event_id="call-2",
                correlation_id="interaction-2",
            ),
            AgentEvent("analysis-run", 1, EventKind.RUN_FINISHED, timestamp, event_id="finish-2"),
            AgentEvent(
                "analysis-run",
                2,
                EventKind.TOOL_RESULT,
                timestamp,
                {"status": "ok"},
                event_id="late-result",
                correlation_id="interaction-2",
            ),
        )

        self.assertEqual(
            analyze_trace(Trace("analysis-run", result_before_call))[0].rule_id,
            "missing-tool-result",
        )
        self.assertEqual(
            analyze_trace(Trace("analysis-run", result_after_finish))[0].rule_id,
            "missing-tool-result",
        )

    def test_failed_correlated_result_only_reports_the_failure(self) -> None:
        events = (
            AgentEvent(
                "analysis-run",
                0,
                EventKind.TOOL_CALL,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                event_id="call-1",
                correlation_id="interaction-1",
            ),
            AgentEvent(
                "analysis-run",
                1,
                EventKind.TOOL_RESULT,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                {"status": "failed"},
                event_id="result-1",
                correlation_id="interaction-1",
            ),
            AgentEvent(
                "analysis-run",
                2,
                EventKind.RUN_FINISHED,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                event_id="finish-1",
            ),
        )

        findings = analyze_trace(Trace("analysis-run", events))

        self.assertEqual([item.rule_id for item in findings], ["failed-tool-result"])

    def test_uncorrelated_or_ambiguous_calls_are_not_labeled_missing(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        events = (
            AgentEvent("analysis-run", 0, EventKind.TOOL_CALL, timestamp, event_id="no-corr"),
            AgentEvent(
                "analysis-run",
                1,
                EventKind.TOOL_CALL,
                timestamp,
                event_id="call-a",
                correlation_id="duplicate-corr",
            ),
            AgentEvent(
                "analysis-run",
                2,
                EventKind.TOOL_CALL,
                timestamp,
                event_id="call-b",
                correlation_id="duplicate-corr",
            ),
            AgentEvent("analysis-run", 3, EventKind.RUN_FINISHED, timestamp, event_id="finish"),
        )

        self.assertEqual(analyze_trace(Trace("analysis-run", events)), ())

    def test_identical_correlated_failures_create_retry_signal(self) -> None:
        first = self.make_tool_attempt(0, arguments={"query": "private search term", "page": 1})
        second = self.make_tool_attempt(1, arguments={"page": 1, "query": "private search term"})
        finish = AgentEvent(
            "analysis-run",
            4,
            EventKind.RUN_FINISHED,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            event_id="finish-retry",
        )

        findings = analyze_trace(Trace("analysis-run", (*first, *second, finish)))
        retry_findings = [item for item in findings if item.rule_id == "repeated-failed-tool-call"]

        self.assertEqual(len(retry_findings), 1)
        self.assertEqual(retry_findings[0].severity.value, "warning")
        self.assertEqual(
            [item.event_id for item in retry_findings[0].evidence],
            [
                "[REDACTED]:event:0",
                "[REDACTED]:event:1",
                "[REDACTED]:event:2",
                "[REDACTED]:event:3",
            ],
        )
        self.assertNotIn("private search term", repr(retry_findings))
        self.assertNotIn("private result output", repr(retry_findings))

    def test_different_arguments_or_tool_names_do_not_form_retry_signal(self) -> None:
        first = self.make_tool_attempt(0, arguments={"query": "first"})
        different_arguments = self.make_tool_attempt(1, arguments={"query": "second"})
        different_tool = self.make_tool_attempt(2, arguments={"query": "first"}, name="lookup")
        finish = AgentEvent(
            "analysis-run",
            6,
            EventKind.RUN_FINISHED,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            event_id="finish-retry",
        )

        findings = analyze_trace(
            Trace("analysis-run", (*first, *different_arguments, *different_tool, finish))
        )

        self.assertNotIn("repeated-failed-tool-call", [item.rule_id for item in findings])

    def test_successful_or_uncorrelated_calls_do_not_form_retry_signal(self) -> None:
        failed = self.make_tool_attempt(0, arguments={"query": "same"})
        successful = self.make_tool_attempt(1, arguments={"query": "same"}, status="ok")
        uncorrelated_call = AgentEvent(
            "analysis-run",
            4,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"query": "same"}},
            event_id="uncorrelated-call",
        )
        uncorrelated_result = AgentEvent(
            "analysis-run",
            5,
            EventKind.TOOL_RESULT,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"status": "failed"},
            event_id="uncorrelated-result",
        )
        finish = AgentEvent(
            "analysis-run",
            6,
            EventKind.RUN_FINISHED,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            event_id="finish-retry",
        )

        findings = analyze_trace(
            Trace(
                "analysis-run",
                (*failed, *successful, uncorrelated_call, uncorrelated_result, finish),
            )
        )

        self.assertNotIn("repeated-failed-tool-call", [item.rule_id for item in findings])

    def test_finding_does_not_copy_private_payload(self) -> None:
        findings = analyze_trace(make_trace((EventKind.ERROR,)))

        self.assertNotIn("private error detail", repr(findings))

    def test_non_trace_input_is_rejected(self) -> None:
        with self.assertRaisesRegex(TraceAnalysisError, "Trace instance"):
            analyze_trace(object())  # type: ignore[arg-type]

    def test_declared_tool_sequence_accepts_matching_completed_run(self) -> None:
        events = (
            AgentEvent(
                "workflow-run",
                0,
                EventKind.TOOL_CALL,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                {"name": "search"},
                event_id="search-call",
            ),
            AgentEvent(
                "workflow-run",
                1,
                EventKind.TOOL_CALL,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                {"name": "summarize"},
                event_id="summary-call",
            ),
            AgentEvent(
                "workflow-run",
                2,
                EventKind.RUN_FINISHED,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                event_id="workflow-finish",
            ),
        )

        findings = analyze_trace(
            Trace("workflow-run", events),
            invariants=(ToolSequenceInvariant("report-flow", ("search", "summarize")),),
        )

        self.assertNotIn("declared-tool-sequence", [item.rule_id for item in findings])

    def test_declared_tool_sequence_reports_first_unexpected_call(self) -> None:
        events = (
            AgentEvent(
                "workflow-run",
                0,
                EventKind.TOOL_CALL,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                {"name": "search"},
                event_id="search-call",
            ),
            AgentEvent(
                "workflow-run",
                1,
                EventKind.TOOL_CALL,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                {"name": "delete"},
                event_id="unexpected-call",
            ),
            AgentEvent(
                "workflow-run",
                2,
                EventKind.RUN_FINISHED,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                event_id="workflow-finish",
            ),
        )

        findings = analyze_trace(
            Trace("workflow-run", events),
            invariants=(ToolSequenceInvariant("report-flow", ("search", "summarize")),),
        )
        workflow_findings = [item for item in findings if item.rule_id == "declared-tool-sequence"]

        self.assertEqual(len(workflow_findings), 1)
        self.assertIn("report-flow", workflow_findings[0].summary)
        self.assertEqual(workflow_findings[0].evidence[0].event_id, "[REDACTED]:event:1")
        self.assertEqual(workflow_findings[0].severity.value, "warning")

    def test_empty_declared_tool_sequence_only_accepts_runs_without_tool_calls(self) -> None:
        finished = AgentEvent(
            "workflow-run",
            0,
            EventKind.RUN_FINISHED,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            event_id="workflow-finish",
        )
        no_tools = Trace("workflow-run", (finished,))
        expected_none = ToolSequenceInvariant("no-tools", ())

        self.assertNotIn(
            "declared-tool-sequence",
            [item.rule_id for item in analyze_trace(no_tools, invariants=(expected_none,))],
        )

        unexpected_call = AgentEvent(
            "workflow-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search"},
            event_id="search-call",
        )
        finished_after_call = AgentEvent(
            "workflow-run",
            1,
            EventKind.RUN_FINISHED,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            event_id="workflow-finish-after-call",
        )
        with_tool = Trace("workflow-run", (unexpected_call, finished_after_call))
        findings = analyze_trace(with_tool, invariants=(expected_none,))

        self.assertEqual([item.rule_id for item in findings], ["declared-tool-sequence"])

    def test_unknown_tool_rule_uses_explicit_allowlist_on_partial_traces(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        events = (
            AgentEvent(
                "allowlist-run",
                0,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search"},
                event_id="allowed-call",
            ),
            AgentEvent(
                "allowlist-run",
                1,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "delete", "secret": "payload-secret"},
                event_id="unknown-call-1",
            ),
            AgentEvent(
                "allowlist-run",
                2,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "delete"},
                event_id="unknown-call-2",
            ),
            AgentEvent(
                "allowlist-run",
                3,
                EventKind.TOOL_RESULT,
                timestamp,
                {"name": "delete"},
                event_id="result-with-name-only",
            ),
        )
        trace = Trace("allowlist-run", events)
        invariant = KnownToolsInvariant("approved-tools", frozenset({" search ", "search"}))

        self.assertEqual(invariant.known_tools, frozenset({"search"}))
        self.assertNotIn("unknown-tool", [item.rule_id for item in analyze_trace(trace)])

        findings = [
            item
            for item in analyze_trace(trace, invariants=(invariant,))
            if item.rule_id == "unknown-tool"
        ]

        self.assertEqual(len(findings), 2)
        self.assertEqual([item.evidence[0].step_index for item in findings], [1, 2])
        self.assertEqual(findings[0].category, "tool_policy_violation")
        self.assertEqual(findings[0].severity.value, "warning")
        self.assertEqual(findings[0].evidence[0].event_id, "[REDACTED]:event:1")
        self.assertNotIn("delete", repr(findings))
        self.assertNotIn("payload-secret", repr(findings))
        self.assertEqual(
            findings,
            [
                item
                for item in analyze_trace(trace, invariants=(invariant,))
                if item.rule_id == "unknown-tool"
            ],
        )

    def test_unknown_tool_rule_requires_valid_configuration_and_exact_names(self) -> None:
        with self.assertRaisesRegex(ValueError, "non-empty tool names"):
            KnownToolsInvariant("empty-tools", frozenset())
        with self.assertRaisesRegex(ValueError, "collection of tool names"):
            KnownToolsInvariant("string-tools", "search")  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "non-empty tool names"):
            KnownToolsInvariant("invalid-tools", frozenset({"search", " "}))

        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        trace = Trace(
            "case-sensitive-run",
            (
                AgentEvent(
                    "case-sensitive-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "Search"},
                    event_id="case-mismatch-call",
                ),
                AgentEvent(
                    "case-sensitive-run",
                    1,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": " search "},
                    event_id="whitespace-mismatch-call",
                ),
                AgentEvent(
                    "case-sensitive-run",
                    2,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="case-finish",
                ),
            ),
        )

        findings = analyze_trace(
            trace,
            invariants=(KnownToolsInvariant("known-search", frozenset({"search"})),),
        )

        self.assertEqual([item.rule_id for item in findings], ["unknown-tool", "unknown-tool"])

    def test_unknown_tool_rule_ignores_missing_or_malformed_names(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        payloads = ({}, {"name": None}, {"name": 42}, {"name": " "})
        events = tuple(
            AgentEvent(
                "malformed-tool-run",
                index,
                EventKind.TOOL_CALL,
                timestamp,
                payload,
                event_id=f"malformed-call-{index}",
            )
            for index, payload in enumerate(payloads)
        )

        findings = analyze_trace(
            Trace("malformed-tool-run", events),
            invariants=(KnownToolsInvariant("known-tools", frozenset({"search"})),),
        )

        self.assertNotIn("unknown-tool", [item.rule_id for item in findings])

    def test_missing_expected_call_uses_run_finish_as_evidence(self) -> None:
        events = (
            AgentEvent(
                "workflow-run",
                0,
                EventKind.TOOL_CALL,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                {"name": "search"},
                event_id="search-call",
            ),
            AgentEvent(
                "workflow-run",
                1,
                EventKind.RUN_FINISHED,
                datetime(2026, 12, 13, tzinfo=timezone.utc),
                event_id="workflow-finish",
            ),
        )

        findings = analyze_trace(
            Trace("workflow-run", events),
            invariants=(ToolSequenceInvariant("report-flow", ("search", "summarize")),),
        )
        workflow_finding = next(
            item for item in findings if item.rule_id == "declared-tool-sequence"
        )

        self.assertEqual(workflow_finding.evidence[0].event_id, "[REDACTED]:event:1")

    def test_declared_sequence_waits_for_run_finished(self) -> None:
        trace = Trace(
            "workflow-run",
            (
                AgentEvent(
                    "workflow-run",
                    0,
                    EventKind.TOOL_CALL,
                    datetime(2026, 12, 13, tzinfo=timezone.utc),
                    {"name": "search"},
                    event_id="search-call",
                ),
            ),
        )

        findings = analyze_trace(
            trace,
            invariants=(ToolSequenceInvariant("report-flow", ("search", "summarize")),),
        )

        self.assertNotIn("declared-tool-sequence", [item.rule_id for item in findings])

    def test_tool_precedence_accepts_prior_prerequisite_for_each_dependent(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        events = (
            AgentEvent(
                "precedence-run",
                0,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "approve"},
                event_id="approve-call",
            ),
            AgentEvent(
                "precedence-run",
                1,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "send"},
                event_id="send-call-1",
            ),
            AgentEvent(
                "precedence-run",
                2,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "send"},
                event_id="send-call-2",
            ),
            AgentEvent(
                "precedence-run",
                3,
                EventKind.RUN_FINISHED,
                timestamp,
                event_id="precedence-finish",
            ),
        )

        findings = analyze_trace(
            Trace("precedence-run", events),
            invariants=(ToolPrecedenceInvariant("approval-before-send", "approve", "send"),),
        )

        self.assertNotIn("declared-tool-precedence", [item.rule_id for item in findings])

    def test_tool_precedence_reports_each_dependent_without_prior_prerequisite(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        events = (
            AgentEvent(
                "precedence-run",
                0,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "send", "arguments": {"token": "private-secret"}},
                event_id="send-before-approval",
            ),
            AgentEvent(
                "precedence-run",
                1,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "approve"},
                event_id="approve-call",
            ),
            AgentEvent(
                "precedence-run",
                2,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "send"},
                event_id="send-after-approval",
            ),
            AgentEvent(
                "precedence-run",
                3,
                EventKind.RUN_FINISHED,
                timestamp,
                event_id="precedence-finish",
            ),
        )

        findings = analyze_trace(
            Trace("precedence-run", events),
            invariants=(ToolPrecedenceInvariant("flow-order", "approve", "send"),),
        )
        precedence_findings = [
            item for item in findings if item.rule_id == "declared-tool-precedence"
        ]

        self.assertEqual(len(precedence_findings), 1)
        self.assertEqual(
            precedence_findings[0].evidence[0].event_id,
            "[REDACTED]:event:0",
        )
        self.assertEqual(precedence_findings[0].severity.value, "warning")
        self.assertNotIn("private-secret", repr(precedence_findings))

    def test_tool_precedence_passes_without_dependents_and_skips_unfinished_runs(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        prerequisite_only = Trace(
            "precedence-run",
            (
                AgentEvent(
                    "precedence-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "approve"},
                    event_id="approve-call",
                ),
                AgentEvent(
                    "precedence-run",
                    1,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="precedence-finish",
                ),
            ),
        )
        unfinished = Trace(
            "precedence-run",
            (
                AgentEvent(
                    "precedence-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "send"},
                    event_id="send-call",
                ),
            ),
        )
        invariant = ToolPrecedenceInvariant("approval-before-send", "approve", "send")

        self.assertNotIn(
            "declared-tool-precedence",
            [item.rule_id for item in analyze_trace(prerequisite_only, invariants=(invariant,))],
        )
        self.assertNotIn(
            "declared-tool-precedence",
            [item.rule_id for item in analyze_trace(unfinished, invariants=(invariant,))],
        )

    def test_tool_precedence_checks_calls_recorded_after_run_finished(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        trace = Trace(
            "precedence-run",
            (
                AgentEvent(
                    "precedence-run",
                    0,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="precedence-finish",
                ),
                AgentEvent(
                    "precedence-run",
                    1,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "send"},
                    event_id="send-after-finish",
                ),
            ),
        )

        findings = analyze_trace(
            trace,
            invariants=(ToolPrecedenceInvariant("approval-before-send", "approve", "send"),),
        )
        precedence_findings = [
            item for item in findings if item.rule_id == "declared-tool-precedence"
        ]

        self.assertEqual(len(precedence_findings), 1)
        self.assertEqual(precedence_findings[0].evidence[0].event_id, "[REDACTED]:event:1")

    def test_tool_precedence_rejects_identical_tool_names(self) -> None:
        with self.assertRaisesRegex(ValueError, "must differ"):
            ToolPrecedenceInvariant("invalid-order", " approve ", "approve")

    def test_tool_result_before_tool_accepts_correlated_failed_result(self) -> None:
        events = (
            self.make_result_order_event(
                0,
                EventKind.TOOL_CALL,
                event_id="approve-call",
                name="approve",
                correlation_id="approval-1",
            ),
            self.make_result_order_event(
                1,
                EventKind.TOOL_RESULT,
                event_id="approve-result",
                correlation_id="approval-1",
                payload={"status": "failed"},
            ),
            self.make_result_order_event(
                2,
                EventKind.TOOL_CALL,
                event_id="send-call",
                name="send",
            ),
            self.make_result_order_event(
                3,
                EventKind.RUN_FINISHED,
                event_id="result-order-finish",
            ),
        )

        findings = analyze_trace(
            Trace("result-order-run", events),
            invariants=(ToolResultBeforeToolInvariant("approval-result-first", "approve", "send"),),
        )

        self.assertNotIn("tool-result-before-tool", [item.rule_id for item in findings])

    def test_tool_result_before_tool_accepts_multiple_results_for_unique_prerequisite_call(
        self,
    ) -> None:
        events = (
            self.make_result_order_event(
                0,
                EventKind.TOOL_CALL,
                event_id="approve-call",
                name="approve",
                correlation_id="approval-1",
            ),
            self.make_result_order_event(
                1,
                EventKind.TOOL_RESULT,
                event_id="approve-result-1",
                correlation_id="approval-1",
            ),
            self.make_result_order_event(
                2,
                EventKind.TOOL_RESULT,
                event_id="approve-result-2",
                correlation_id="approval-1",
                payload={"status": "failed"},
            ),
            self.make_result_order_event(
                3,
                EventKind.TOOL_CALL,
                event_id="send-call",
                name="send",
            ),
            self.make_result_order_event(
                4,
                EventKind.RUN_FINISHED,
                event_id="result-order-finish",
            ),
        )

        findings = analyze_trace(
            Trace("result-order-run", events),
            invariants=(ToolResultBeforeToolInvariant("approval-result-first", "approve", "send"),),
        )

        self.assertNotIn("tool-result-before-tool", [item.rule_id for item in findings])

    def test_tool_result_before_tool_reports_missing_result(self) -> None:
        events = (
            self.make_result_order_event(
                0,
                EventKind.TOOL_CALL,
                event_id="approve-call",
                name="approve",
                correlation_id="approval-1",
            ),
            self.make_result_order_event(
                1,
                EventKind.TOOL_CALL,
                event_id="send-call",
                name="send",
            ),
            self.make_result_order_event(
                2,
                EventKind.RUN_FINISHED,
                event_id="result-order-finish",
            ),
        )

        findings = analyze_trace(
            Trace("result-order-run", events),
            invariants=(ToolResultBeforeToolInvariant("approval-result-first", "approve", "send"),),
        )
        result_order_findings = [
            item for item in findings if item.rule_id == "tool-result-before-tool"
        ]

        self.assertEqual(len(result_order_findings), 1)
        self.assertEqual(result_order_findings[0].evidence[0].event_id, "[REDACTED]:event:1")

    def test_tool_result_before_tool_rejects_result_after_dependent(self) -> None:
        events = (
            self.make_result_order_event(
                0,
                EventKind.TOOL_CALL,
                event_id="approve-call",
                name="approve",
                correlation_id="approval-1",
            ),
            self.make_result_order_event(
                1,
                EventKind.TOOL_CALL,
                event_id="send-call",
                name="send",
            ),
            self.make_result_order_event(
                2,
                EventKind.TOOL_RESULT,
                event_id="approve-result",
                correlation_id="approval-1",
            ),
            self.make_result_order_event(
                3,
                EventKind.RUN_FINISHED,
                event_id="result-order-finish",
            ),
        )

        findings = analyze_trace(
            Trace("result-order-run", events),
            invariants=(ToolResultBeforeToolInvariant("approval-result-first", "approve", "send"),),
        )

        self.assertIn("tool-result-before-tool", [item.rule_id for item in findings])

    def test_tool_result_before_tool_requires_unique_correlation_across_all_calls(self) -> None:
        events = (
            self.make_result_order_event(
                0,
                EventKind.TOOL_CALL,
                event_id="approve-call",
                name="approve",
                correlation_id="shared-id",
            ),
            self.make_result_order_event(
                1,
                EventKind.TOOL_RESULT,
                event_id="approve-result",
                correlation_id="shared-id",
            ),
            self.make_result_order_event(
                2,
                EventKind.TOOL_CALL,
                event_id="send-call",
                name="send",
            ),
            self.make_result_order_event(
                3,
                EventKind.TOOL_CALL,
                event_id="other-call",
                name="other",
                correlation_id="shared-id",
            ),
            self.make_result_order_event(
                4,
                EventKind.RUN_FINISHED,
                event_id="result-order-finish",
            ),
        )

        findings = analyze_trace(
            Trace("result-order-run", events),
            invariants=(ToolResultBeforeToolInvariant("approval-result-first", "approve", "send"),),
        )

        self.assertIn("tool-result-before-tool", [item.rule_id for item in findings])

    def test_tool_result_before_tool_checks_each_repeated_dependent_call(self) -> None:
        events = (
            self.make_result_order_event(
                0,
                EventKind.TOOL_CALL,
                event_id="approve-call",
                name="approve",
                correlation_id="approval-1",
            ),
            self.make_result_order_event(
                1,
                EventKind.TOOL_CALL,
                event_id="send-before-result",
                name="send",
            ),
            self.make_result_order_event(
                2,
                EventKind.TOOL_RESULT,
                event_id="approve-result",
                correlation_id="approval-1",
            ),
            self.make_result_order_event(
                3,
                EventKind.TOOL_CALL,
                event_id="send-after-result",
                name="send",
            ),
            self.make_result_order_event(
                4,
                EventKind.RUN_FINISHED,
                event_id="result-order-finish",
            ),
        )

        findings = analyze_trace(
            Trace("result-order-run", events),
            invariants=(ToolResultBeforeToolInvariant("approval-result-first", "approve", "send"),),
        )
        result_order_findings = [
            item for item in findings if item.rule_id == "tool-result-before-tool"
        ]

        self.assertEqual(len(result_order_findings), 1)
        self.assertEqual(result_order_findings[0].evidence[0].event_id, "[REDACTED]:event:1")

    def test_tool_result_before_tool_requires_result_after_prerequisite(self) -> None:
        events = (
            self.make_result_order_event(
                0,
                EventKind.TOOL_RESULT,
                event_id="early-approval-result",
                correlation_id="approval-1",
            ),
            self.make_result_order_event(
                1,
                EventKind.TOOL_CALL,
                event_id="approve-call",
                name="approve",
                correlation_id="approval-1",
            ),
            self.make_result_order_event(
                2,
                EventKind.TOOL_CALL,
                event_id="send-call",
                name="send",
            ),
            self.make_result_order_event(
                3,
                EventKind.RUN_FINISHED,
                event_id="result-order-finish",
            ),
        )

        findings = analyze_trace(
            Trace("result-order-run", events),
            invariants=(ToolResultBeforeToolInvariant("approval-result-first", "approve", "send"),),
        )

        self.assertIn("tool-result-before-tool", [item.rule_id for item in findings])

    def test_tool_result_before_tool_passes_without_dependents_and_skips_unfinished_run(
        self,
    ) -> None:
        completed_without_dependent = Trace(
            "result-order-run",
            (
                self.make_result_order_event(
                    0,
                    EventKind.RUN_FINISHED,
                    event_id="result-order-finish",
                ),
            ),
        )
        unfinished_with_dependent = Trace(
            "result-order-run",
            (
                self.make_result_order_event(
                    0,
                    EventKind.TOOL_CALL,
                    event_id="send-call",
                    name="send",
                ),
            ),
        )
        invariant = ToolResultBeforeToolInvariant("approval-result-first", "approve", "send")

        self.assertNotIn(
            "tool-result-before-tool",
            [
                item.rule_id
                for item in analyze_trace(completed_without_dependent, invariants=(invariant,))
            ],
        )
        self.assertNotIn(
            "tool-result-before-tool",
            [
                item.rule_id
                for item in analyze_trace(unfinished_with_dependent, invariants=(invariant,))
            ],
        )

    def test_tool_result_before_tool_finding_does_not_expose_payload(self) -> None:
        dependent = self.make_result_order_event(
            0,
            EventKind.TOOL_CALL,
            event_id="safe-send-call",
            name="send",
            payload={"arguments": {"private-data": "private-value"}},
        )
        finish = self.make_result_order_event(
            1,
            EventKind.RUN_FINISHED,
            event_id="result-order-finish",
        )

        findings = analyze_trace(
            Trace("result-order-run", (dependent, finish)),
            invariants=(ToolResultBeforeToolInvariant("safe-order", "approve", "send"),),
        )
        result_order_findings = [
            item for item in findings if item.rule_id == "tool-result-before-tool"
        ]
        rendered_findings = repr(result_order_findings)

        self.assertEqual(len(result_order_findings), 1)
        self.assertEqual(len(result_order_findings[0].evidence), 1)
        self.assertEqual(
            result_order_findings[0].summary,
            "Tool result order invariant 'safe-order' was not met at step 0.",
        )
        self.assertNotIn("private-data", rendered_findings)
        self.assertNotIn("private-value", rendered_findings)

    def test_tool_result_before_tool_rejects_invalid_configuration_and_trims_names(self) -> None:
        invariant = ToolResultBeforeToolInvariant("approval-result-first", " approve ", " send ")
        self.assertEqual(invariant.prerequisite_tool, "approve")
        self.assertEqual(invariant.dependent_tool, "send")
        with self.assertRaisesRegex(ValueError, "prerequisite_tool"):
            ToolResultBeforeToolInvariant("invalid", " ", "send")
        with self.assertRaisesRegex(ValueError, "dependent_tool"):
            ToolResultBeforeToolInvariant("invalid", "approve", " ")
        with self.assertRaisesRegex(ValueError, "must differ"):
            ToolResultBeforeToolInvariant("invalid", " approve ", "approve")

    def test_duplicate_invariant_ids_are_rejected(self) -> None:
        trace = make_trace((EventKind.RUN_FINISHED,))
        invariants = (
            ToolSequenceInvariant("same-id", ("search",)),
            ToolSequenceInvariant("same-id", ("fetch",)),
        )

        with self.assertRaisesRegex(TraceAnalysisError, "IDs must be unique"):
            analyze_trace(trace, invariants=invariants)

    def test_required_argument_name_creates_evidence_finding(self) -> None:
        event = AgentEvent(
            "argument-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {
                "name": "search",
                "arguments": {"page": 2, "private": "secret-value-that-must-not-leak"},
            },
            event_id="argument-call",
        )

        findings = analyze_trace(
            Trace("argument-run", (event,)),
            invariants=(
                ToolArgumentsInvariant("search-needs-query", "search", frozenset({"query"})),
            ),
        )
        argument_findings = [item for item in findings if item.rule_id == "required-tool-arguments"]

        self.assertEqual(len(argument_findings), 1)
        self.assertEqual(argument_findings[0].category, "tool_argument_violation")
        self.assertEqual(argument_findings[0].evidence[0].event_id, "[REDACTED]:event:0")
        self.assertNotIn("private", repr(argument_findings))
        self.assertNotIn("secret-value-that-must-not-leak", repr(argument_findings))

    def test_required_argument_presence_does_not_validate_its_value(self) -> None:
        event = AgentEvent(
            "argument-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"query": None}},
            event_id="argument-call",
        )

        findings = analyze_trace(
            Trace("argument-run", (event,)),
            invariants=(
                ToolArgumentsInvariant("search-needs-query", "search", frozenset({"query"})),
            ),
        )

        self.assertNotIn("required-tool-arguments", [item.rule_id for item in findings])

    def test_argument_invariant_requires_at_least_one_name(self) -> None:
        with self.assertRaisesRegex(ValueError, "non-empty names"):
            ToolArgumentsInvariant("search-required", "search", frozenset())

    def test_argument_invariants_do_not_require_an_unseen_tool_to_be_called(self) -> None:
        event = AgentEvent(
            "argument-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "fetch", "arguments": {}},
            event_id="fetch-call",
        )
        trace = Trace("argument-run", (event,))
        invariants = (
            ToolArgumentsInvariant("search-needs-query", "search", frozenset({"query"})),
            ToolArgumentTypesInvariant("search-query-type", "search", {"query": "string"}),
            ToolArgumentValuesInvariant(
                "search-query-value", "search", {"query": frozenset({"safe"})}
            ),
            ToolArgumentRangesInvariant("search-page-range", "search", {"page": (1, 5)}),
        )

        self.assertEqual(analyze_trace(trace, invariants=invariants), ())

    def test_argument_invariants_reject_missing_null_and_non_object_arguments(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        missing = object()
        argument_values = (missing, None, [], "private-argument-text")
        events = tuple(
            AgentEvent(
                "argument-boundary-run",
                index,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search"}
                if arguments is missing
                else {"name": "search", "arguments": arguments},
                event_id=f"invalid-arguments-{index}",
            )
            for index, arguments in enumerate(argument_values)
        )
        invariants = (
            ToolArgumentsInvariant("search-needs-query", "search", frozenset({"query"})),
            ToolArgumentTypesInvariant("search-query-type", "search", {"query": "string"}),
            ToolArgumentValuesInvariant(
                "search-query-value", "search", {"query": frozenset({"safe"})}
            ),
            ToolArgumentRangesInvariant("search-page-range", "search", {"page": (1, 5)}),
        )

        findings = analyze_trace(
            Trace("argument-boundary-run", events),
            invariants=invariants,
        )

        expected_rules = {
            "required-tool-arguments",
            "tool-argument-types",
            "tool-argument-values",
            "tool-argument-ranges",
        }
        self.assertEqual({item.rule_id for item in findings}, expected_rules)
        self.assertEqual(len(findings), len(argument_values) * len(expected_rules))
        self.assertNotIn("private-argument-text", repr(findings))

    def test_argument_type_invariant_checks_json_types_without_exposing_values(self) -> None:
        event = AgentEvent(
            "argument-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {
                "name": "search",
                "arguments": {"query": 42, "private": "secret-value-that-must-not-leak"},
            },
            event_id="typed-argument-call",
        )

        findings = analyze_trace(
            Trace("argument-run", (event,)),
            invariants=(
                ToolArgumentTypesInvariant("search-query-is-text", "search", {"query": "string"}),
            ),
        )
        type_findings = [item for item in findings if item.rule_id == "tool-argument-types"]

        self.assertEqual(len(type_findings), 1)
        self.assertEqual(type_findings[0].evidence[0].event_id, "[REDACTED]:event:0")
        self.assertNotIn("secret-value-that-must-not-leak", repr(type_findings))
        self.assertNotIn("42", type_findings[0].summary)

    def test_argument_type_invariant_supports_json_types_and_distinguishes_boolean(self) -> None:
        values = {
            "array": [],
            "boolean": True,
            "integer": 7,
            "null": None,
            "number": 7.5,
            "object": {},
            "string": "private value",
        }
        for value_type, value in values.items():
            with self.subTest(value_type=value_type):
                event = AgentEvent(
                    "argument-run",
                    0,
                    EventKind.TOOL_CALL,
                    datetime(2026, 12, 13, tzinfo=timezone.utc),
                    {"name": "search", "arguments": {"value": value}},
                    event_id="typed-argument-call",
                )
                findings = analyze_trace(
                    Trace("argument-run", (event,)),
                    invariants=(
                        ToolArgumentTypesInvariant("value-type", "search", {"value": value_type}),
                    ),
                )
                self.assertNotIn("tool-argument-types", [item.rule_id for item in findings])

        boolean_as_integer = AgentEvent(
            "argument-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"value": True}},
            event_id="boolean-is-not-integer",
        )
        findings = analyze_trace(
            Trace("argument-run", (boolean_as_integer,)),
            invariants=(
                ToolArgumentTypesInvariant("value-is-integer", "search", {"value": "integer"}),
            ),
        )
        self.assertIn("tool-argument-types", [item.rule_id for item in findings])

    def test_argument_type_invariant_rejects_unknown_types(self) -> None:
        with self.assertRaisesRegex(ValueError, "JSON types"):
            ToolArgumentTypesInvariant("bad-type", "search", {"query": "text"})

    def test_argument_value_invariant_accepts_allowed_string_and_empty_string(self) -> None:
        event = AgentEvent(
            "argument-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"mode": ""}},
            event_id="allowed-empty-value",
        )

        findings = analyze_trace(
            Trace("argument-run", (event,)),
            invariants=(
                ToolArgumentValuesInvariant(
                    "search-mode", "search", {"mode": frozenset({"", "safe"})}
                ),
            ),
        )

        self.assertNotIn("tool-argument-values", [item.rule_id for item in findings])

    def test_argument_value_invariant_reports_missing_non_string_and_disallowed_values(
        self,
    ) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        events = (
            AgentEvent(
                "argument-run",
                0,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search", "arguments": {}},
                event_id="missing-mode",
            ),
            AgentEvent(
                "argument-run",
                1,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search", "arguments": {"private-key-name": 1}},
                event_id="numeric-mode",
            ),
            AgentEvent(
                "argument-run",
                2,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search", "arguments": {"private-key-name": "forbidden-secret"}},
                event_id="forbidden-mode",
            ),
        )

        findings = analyze_trace(
            Trace("argument-run", events),
            invariants=(
                ToolArgumentValuesInvariant(
                    "safe-rule",
                    "search",
                    {"private-key-name": frozenset({"allowed-secret", ""})},
                ),
            ),
        )
        value_findings = [item for item in findings if item.rule_id == "tool-argument-values"]

        self.assertEqual(len(value_findings), 3)
        self.assertEqual(
            [item.evidence[0].event_id for item in value_findings],
            ["[REDACTED]:event:0", "[REDACTED]:event:1", "[REDACTED]:event:2"],
        )
        for private_text in ("private-key-name", "allowed-secret", "forbidden-secret"):
            self.assertNotIn(private_text, repr(value_findings))
        self.assertTrue(all(item.severity.value == "error" for item in value_findings))

    def test_argument_value_invariant_rejects_invalid_configuration(self) -> None:
        invalid_configs = (
            ({}, "non-empty mapping"),
            ({" ": frozenset({"ok"})}, "non-empty argument names"),
            ({"mode": frozenset()}, "contain strings"),
            ({"mode": frozenset({"ok", 1})}, "contain strings"),
            ({"mode": "ok"}, "collection of strings"),
        )
        for allowed_values, message in invalid_configs:
            with self.subTest(allowed_values=allowed_values):
                with self.assertRaisesRegex(ValueError, message):
                    ToolArgumentValuesInvariant("safe-rule", "search", allowed_values)

    def test_argument_value_invariant_freezes_mapping_and_value_sets(self) -> None:
        allowed_values = {"mode": {"safe"}}
        invariant = ToolArgumentValuesInvariant("safe-rule", "search", allowed_values)
        allowed_values["mode"].add("unsafe")

        self.assertEqual(invariant.allowed_values["mode"], frozenset({"safe"}))
        with self.assertRaises(TypeError):
            invariant.allowed_values["mode"] = frozenset({"changed"})  # type: ignore[index]

    def test_argument_value_invariant_trims_tool_and_argument_names(self) -> None:
        event = AgentEvent(
            "argument-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"mode": "safe"}},
            event_id="trimmed-value-argument",
        )
        invariant = ToolArgumentValuesInvariant(
            "safe-rule", " search ", {" mode ": frozenset({"safe"})}
        )

        findings = analyze_trace(Trace("argument-run", (event,)), invariants=(invariant,))

        self.assertEqual(invariant.tool_name, "search")
        self.assertEqual(set(invariant.allowed_values), {"mode"})
        self.assertNotIn("tool-argument-values", [item.rule_id for item in findings])

    def test_argument_value_invariant_rejects_names_duplicate_after_trimming(self) -> None:
        with self.assertRaisesRegex(ValueError, "unique after trimming"):
            ToolArgumentValuesInvariant(
                "safe-rule",
                "search",
                {"mode": frozenset({"safe"}), " mode ": frozenset({"strict"})},
            )

    def test_argument_range_invariant_accepts_inclusive_bounds_and_middle_values(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        test_cases = (
            (0, (0, 10)),
            (10.0, (0, 10)),
            (5.5, (0, 10)),
            (0, (0, None)),
            (10, (None, 10)),
        )
        for index, (value, bounds) in enumerate(test_cases):
            with self.subTest(value=value, bounds=bounds):
                event = AgentEvent(
                    "range-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "search", "arguments": {"count": value}},
                    event_id=f"in-range-{index}",
                )
                findings = analyze_trace(
                    Trace("range-run", (event,)),
                    invariants=(
                        ToolArgumentRangesInvariant("count-range", "search", {"count": bounds}),
                    ),
                )

                self.assertNotIn("tool-argument-ranges", [item.rule_id for item in findings])

    def test_argument_range_invariant_reports_missing_non_numeric_and_out_of_range_values(
        self,
    ) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        events = (
            AgentEvent(
                "range-run",
                0,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search", "arguments": {}},
                event_id="range-missing",
            ),
            AgentEvent(
                "range-run",
                1,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search", "arguments": {"private-range-name": True}},
                event_id="range-boolean",
            ),
            AgentEvent(
                "range-run",
                2,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search", "arguments": {"private-range-name": "not-a-number"}},
                event_id="range-string",
            ),
            AgentEvent(
                "range-run",
                3,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search", "arguments": {"private-range-name": -1}},
                event_id="range-too-low",
            ),
            AgentEvent(
                "range-run",
                4,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search", "arguments": {"private-range-name": 11}},
                event_id="range-too-high",
            ),
        )

        findings = analyze_trace(
            Trace("range-run", events),
            invariants=(
                ToolArgumentRangesInvariant(
                    "private-range-check",
                    "search",
                    {"private-range-name": (0, 10)},
                ),
            ),
        )
        range_findings = [item for item in findings if item.rule_id == "tool-argument-ranges"]

        self.assertEqual(len(range_findings), len(events))
        self.assertEqual(
            [item.evidence[0].event_id for item in range_findings],
            [
                "[REDACTED]:event:0",
                "[REDACTED]:event:1",
                "[REDACTED]:event:2",
                "[REDACTED]:event:3",
                "[REDACTED]:event:4",
            ],
        )
        self.assertTrue(all(item.severity.value == "error" for item in range_findings))

    def test_argument_range_findings_do_not_expose_argument_or_range_values(self) -> None:
        event = AgentEvent(
            "range-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"private-range-name": 999.999}},
            event_id="range-private-call",
        )

        trace = Trace("range-run", (event,))
        invariant = ToolArgumentRangesInvariant(
            "range-private-check",
            "search",
            {"private-range-name": (123.456, 987.654)},
        )
        findings = analyze_trace(trace, invariants=(invariant,))
        repeated_findings = analyze_trace(trace, invariants=(invariant,))
        range_findings = [item for item in findings if item.rule_id == "tool-argument-ranges"]
        repeated_range_findings = [
            item for item in repeated_findings if item.rule_id == "tool-argument-ranges"
        ]
        rendered_findings = repr(range_findings)

        self.assertEqual(len(range_findings), 1)
        self.assertEqual(range_findings[0].finding_id, repeated_range_findings[0].finding_id)
        self.assertEqual(
            range_findings[0].summary,
            "Tool argument range invariant 'range-private-check' was not met at step 0.",
        )
        for private_text in ("private-range-name", "999.999", "123.456", "987.654"):
            self.assertNotIn(private_text, rendered_findings)

    def test_argument_range_invariant_normalizes_and_freezes_configuration(self) -> None:
        source_ranges = {" count ": (0, 10)}
        invariant = ToolArgumentRangesInvariant("count-range", " search ", source_ranges)
        source_ranges[" count "] = (100, 200)

        self.assertEqual(invariant.tool_name, "search")
        self.assertEqual(dict(invariant.argument_ranges), {"count": (0, 10)})
        with self.assertRaises(TypeError):
            invariant.argument_ranges["count"] = (100, 200)  # type: ignore[index]

    def test_argument_range_invariant_rejects_invalid_configuration(self) -> None:
        invalid_configs = (
            ({}, "non-empty mapping"),
            ({" ": (0, 1)}, "non-empty argument names"),
            ({"count": (None, None)}, "at least one bound"),
            ({"count": (2, 1)}, "must not exceed"),
            ({"count": (True, 1)}, "finite numbers"),
            ({"count": (0, "10")}, "finite numbers"),
            ({"count": (float("nan"), None)}, "finite numbers"),
            ({"count": (None, float("inf"))}, "finite numbers"),
            ({"count": (0,)}, "argument range must be"),
            ({"count": [0, 1]}, "argument range must be"),
            ({"count": (0, 1), " count ": (2, 3)}, "unique after trimming"),
        )
        for ranges, message in invalid_configs:
            with self.subTest(ranges=ranges):
                with self.assertRaisesRegex(ValueError, message):
                    ToolArgumentRangesInvariant("count-range", "search", ranges)


if __name__ == "__main__":
    unittest.main()
