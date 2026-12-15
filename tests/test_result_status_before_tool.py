from datetime import datetime, timezone
import unittest

from faultweft import (
    AgentEvent,
    EventKind,
    ToolResultStatusBeforeToolInvariant,
    Trace,
    TraceAnalysisError,
    analyze_trace,
)


_TIMESTAMP = datetime(2026, 12, 14, tzinfo=timezone.utc)
_RUN_ID = "result-status-run"
_RULE_ID = "tool-result-status-before-tool"


def _event(
    step: int,
    kind: EventKind,
    *,
    event_id: str,
    name: str | None = None,
    correlation_id: str | None = None,
    payload: dict[str, object] | None = None,
) -> AgentEvent:
    values = {} if payload is None else dict(payload)
    if name is not None:
        values["name"] = name
    return AgentEvent(
        run_id=_RUN_ID,
        step_index=step,
        kind=kind,
        timestamp=_TIMESTAMP,
        payload=values,
        event_id=event_id,
        correlation_id=correlation_id,
    )


def _trace_with_status(
    status: str | None = "ok",
    *,
    result_correlation_id: str | None = "approval-1",
    duplicate_prerequisite_id: bool = False,
    result_after_dependent: bool = False,
    completed: bool = True,
) -> Trace:
    events = [
        _event(
            0,
            EventKind.TOOL_CALL,
            event_id="approve-call",
            name="approve",
            correlation_id="approval-1",
        ),
    ]
    result_step = 3 if result_after_dependent else 1
    dependent_step = 2 if result_after_dependent else 2
    if status is None:
        result_payload: dict[str, object] = {"output": "private result body"}
    else:
        result_payload = {"status": status, "output": "private result body"}
    if not result_after_dependent:
        events.append(
            _event(
                result_step,
                EventKind.TOOL_RESULT,
                event_id="approve-result",
                correlation_id=result_correlation_id,
                payload=result_payload,
            )
        )
    events.append(
        _event(
            dependent_step,
            EventKind.TOOL_CALL,
            event_id="send-call",
            name="send",
            payload={"arguments": {"message": "private dependent payload"}},
        )
    )
    if duplicate_prerequisite_id:
        events.append(
            _event(
                3,
                EventKind.TOOL_CALL,
                event_id="other-call",
                name="other",
                correlation_id="approval-1",
            )
        )
    if result_after_dependent:
        events.append(
            _event(
                result_step,
                EventKind.TOOL_RESULT,
                event_id="approve-result",
                correlation_id=result_correlation_id,
                payload=result_payload,
            )
        )
    if completed:
        finish_step = max(event.step_index for event in events) + 1
        events.append(
            _event(
                finish_step,
                EventKind.RUN_FINISHED,
                event_id="run-finished",
            )
        )
    return Trace(_RUN_ID, tuple(events))


def _invariant(
    *, expected_status: str = "ok", invariant_id: str = "approval-status-before-send"
) -> ToolResultStatusBeforeToolInvariant:
    return ToolResultStatusBeforeToolInvariant(
        invariant_id=invariant_id,
        prerequisite_tool="approve",
        dependent_tool="send",
        expected_status=expected_status,
    )


class ToolResultStatusBeforeToolTests(unittest.TestCase):
    def status_findings(self, trace: Trace, *invariants: ToolResultStatusBeforeToolInvariant):
        return tuple(
            item for item in analyze_trace(trace, invariants=invariants) if item.rule_id == _RULE_ID
        )

    def test_accepts_matching_status_after_trimming_and_casefolding(self) -> None:
        findings = self.status_findings(
            _trace_with_status("  OK  "),
            _invariant(expected_status=" Ok "),
        )

        self.assertEqual(findings, ())

    def test_reports_mismatching_status_on_dependent_call(self) -> None:
        findings = self.status_findings(
            _trace_with_status("failed"),
            _invariant(expected_status="ok"),
        )

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].evidence[0].event_id, "[REDACTED]:event:2")

    def test_reports_result_without_status(self) -> None:
        findings = self.status_findings(
            _trace_with_status(None),
            _invariant(),
        )

        self.assertEqual(len(findings), 1)

    def test_requires_result_correlation_and_unique_prerequisite_call(self) -> None:
        uncorrelated = self.status_findings(
            _trace_with_status("ok", result_correlation_id=None),
            _invariant(),
        )
        ambiguous = self.status_findings(
            _trace_with_status("ok", duplicate_prerequisite_id=True),
            _invariant(),
        )

        self.assertEqual(len(uncorrelated), 1)
        self.assertEqual(len(ambiguous), 1)

    def test_rejects_result_after_dependent_call(self) -> None:
        findings = self.status_findings(
            _trace_with_status("ok", result_after_dependent=True),
            _invariant(),
        )

        self.assertEqual(len(findings), 1)

    def test_skips_status_rule_for_unfinished_trace(self) -> None:
        findings = self.status_findings(
            _trace_with_status("failed", completed=False),
            _invariant(),
        )

        self.assertEqual(findings, ())

    def test_rejects_duplicate_invariant_ids(self) -> None:
        trace = _trace_with_status("failed")

        with self.assertRaisesRegex(TraceAnalysisError, "invariant IDs must be unique"):
            analyze_trace(
                trace,
                invariants=(
                    _invariant(expected_status="ok"),
                    _invariant(expected_status="failed"),
                ),
            )

    def test_finding_does_not_expose_status_or_payload_values(self) -> None:
        private_status = "private-status-value"
        private_expected = "private-expected-status"
        findings = self.status_findings(
            _trace_with_status(private_status),
            _invariant(expected_status=private_expected),
        )
        rendered = repr(findings)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].evidence[0].event_id, "[REDACTED]:event:2")
        self.assertNotIn(private_status, rendered)
        self.assertNotIn(private_expected, rendered)
        self.assertNotIn("private result body", rendered)
        self.assertNotIn("private dependent payload", rendered)

    def test_rejects_invalid_status_configuration_and_trims_names(self) -> None:
        invariant = ToolResultStatusBeforeToolInvariant(
            "trimmed-status-rule",
            " approve ",
            " send ",
            " ok ",
        )
        self.assertEqual(invariant.prerequisite_tool, "approve")
        self.assertEqual(invariant.dependent_tool, "send")
        self.assertEqual(invariant.expected_status, "ok")
        with self.assertRaisesRegex(ValueError, "expected_status"):
            ToolResultStatusBeforeToolInvariant("invalid-status", "approve", "send", " ")
        with self.assertRaisesRegex(ValueError, "must differ"):
            ToolResultStatusBeforeToolInvariant("same-tools", "approve", "approve", "ok")


if __name__ == "__main__":
    unittest.main()
