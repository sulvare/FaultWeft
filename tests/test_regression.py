import ast
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from faultweft import (
    AgentEvent,
    EventKind,
    KnownToolsInvariant,
    RegressionPreviewError,
    ToolArgumentRangesInvariant,
    ToolArgumentTypesInvariant,
    ToolArgumentValuesInvariant,
    ToolArgumentsInvariant,
    ToolPrecedenceInvariant,
    ToolResultBeforeToolInvariant,
    ToolSequenceInvariant,
    Trace,
    analyze_trace,
    preview_regression_test,
)


_TIMESTAMP = datetime(2026, 12, 14, tzinfo=timezone.utc)


def _event(
    run_id: str,
    step: int,
    kind: EventKind,
    *,
    name: str | None = None,
    payload: dict[str, object] | None = None,
    event_id: str,
    correlation_id: str | None = None,
) -> AgentEvent:
    event_payload = {} if payload is None else dict(payload)
    if name is not None:
        event_payload["name"] = name
    return AgentEvent(
        run_id,
        step,
        kind,
        _TIMESTAMP,
        event_payload,
        event_id=event_id,
        correlation_id=correlation_id,
    )


def _supported_cases() -> tuple[tuple[str, Trace, object], ...]:
    known_tools_trace = Trace(
        "known-tools-run",
        (_event("known-tools-run", 0, EventKind.TOOL_CALL, name="delete", event_id="known-call"),),
    )
    sequence_trace = Trace(
        "sequence-run",
        (
            _event("sequence-run", 0, EventKind.TOOL_CALL, name="delete", event_id="seq-call"),
            _event("sequence-run", 1, EventKind.RUN_FINISHED, event_id="seq-finish"),
        ),
    )
    precedence_trace = Trace(
        "precedence-run",
        (
            _event("precedence-run", 0, EventKind.TOOL_CALL, name="send", event_id="prec-call"),
            _event("precedence-run", 1, EventKind.RUN_FINISHED, event_id="prec-finish"),
        ),
    )
    result_trace = Trace(
        "result-run",
        (
            _event(
                "result-run",
                0,
                EventKind.TOOL_CALL,
                name="approve",
                event_id="approve-call",
                correlation_id="approve-correlation",
            ),
            _event(
                "result-run",
                1,
                EventKind.TOOL_CALL,
                name="send",
                event_id="result-send-call",
            ),
            _event("result-run", 2, EventKind.RUN_FINISHED, event_id="result-finish"),
        ),
    )
    arguments_trace = Trace(
        "arguments-run",
        (
            _event(
                "arguments-run",
                0,
                EventKind.TOOL_CALL,
                name="search",
                payload={"arguments": {"page": 2}},
                event_id="args-call",
            ),
        ),
    )
    types_trace = Trace(
        "types-run",
        (
            _event(
                "types-run",
                0,
                EventKind.TOOL_CALL,
                name="search",
                payload={"arguments": {"query": 7}},
                event_id="types-call",
            ),
        ),
    )
    values_trace = Trace(
        "values-run",
        (
            _event(
                "values-run",
                0,
                EventKind.TOOL_CALL,
                name="search",
                payload={"arguments": {"mode": "private-actual-value"}},
                event_id="values-call",
            ),
        ),
    )
    ranges_trace = Trace(
        "ranges-run",
        (
            _event(
                "ranges-run",
                0,
                EventKind.TOOL_CALL,
                name="search",
                payload={"arguments": {"score": 99}},
                event_id="ranges-call",
            ),
        ),
    )
    return (
        (
            "unknown-tool",
            known_tools_trace,
            KnownToolsInvariant("original-known-tools-id", frozenset({"search"})),
        ),
        (
            "declared-tool-sequence",
            sequence_trace,
            ToolSequenceInvariant("original-sequence-id", ("search",)),
        ),
        (
            "declared-tool-precedence",
            precedence_trace,
            ToolPrecedenceInvariant("original-precedence-id", "approve", "send"),
        ),
        (
            "tool-result-before-tool",
            result_trace,
            ToolResultBeforeToolInvariant("original-result-id", "approve", "send"),
        ),
        (
            "required-tool-arguments",
            arguments_trace,
            ToolArgumentsInvariant("original-arguments-id", "search", frozenset({"query"})),
        ),
        (
            "tool-argument-types",
            types_trace,
            ToolArgumentTypesInvariant("original-types-id", "search", {"query": "string"}),
        ),
        (
            "tool-argument-values",
            values_trace,
            ToolArgumentValuesInvariant(
                "original-values-id",
                "search",
                {"mode": frozenset({"private-allowed-value", "safe-mode"})},
            ),
        ),
        (
            "tool-argument-ranges",
            ranges_trace,
            ToolArgumentRangesInvariant(
                "original-ranges-id",
                "search",
                {"score": (0, 10), "attempt": (None, 5)},
            ),
        ),
    )


class RegressionPreviewTests(unittest.TestCase):
    def test_supported_structural_invariants_produce_valid_pytest_skeletons(self) -> None:
        for expected_rule, trace, invariant in _supported_cases():
            with self.subTest(rule=expected_rule):
                finding = next(
                    item
                    for item in analyze_trace(trace, invariants=(invariant,))
                    if item.rule_id == expected_rule
                )

                preview = preview_regression_test(trace, finding, invariant)

                self.assertEqual(preview.rule_id, expected_rule)
                self.assertTrue(preview.requires_review)
                self.assertTrue(
                    preview.source.startswith(
                        '"""Generated detector/trace regression test preview.'
                    )
                )
                self.assertIn("trace_under_test", preview.source)
                self.assertIn(
                    "analyze_trace(trace_under_test, invariants=(invariant,))", preview.source
                )
                self.assertIn(f"item.rule_id != {expected_rule!r}", preview.source)
                self.assertIn(
                    "fixture supplies a FaultWeft Trace already produced by an agent/run",
                    preview.source,
                )
                self.assertIn("this test only analyzes that trace", preview.source)
                self.assertIn("not runnable until connected", preview.source)
                self.assertIn("Generated; review before use", preview.source)
                if expected_rule == "tool-result-before-tool":
                    self.assertIn(
                        "does not verify that the result indicates success", preview.explanation
                    )
                ast.parse(preview.source)

    def test_builtin_findings_remain_unsupported(self) -> None:
        error_trace = Trace(
            "builtin-run",
            (
                _event(
                    "builtin-run",
                    0,
                    EventKind.ERROR,
                    payload={"message": "private payload"},
                    event_id="error-event",
                ),
            ),
        )
        builtin_finding = analyze_trace(error_trace)[0]
        safe_invariant = ToolArgumentsInvariant("safe-id", "search", frozenset({"query"}))

        with self.assertRaises(RegressionPreviewError) as context:
            preview_regression_test(error_trace, builtin_finding, safe_invariant)
        self.assertIn(
            str(context.exception),
            {
                "this finding cannot be represented as a supported structural test preview",
                "the finding could not be verified against this trace",
            },
        )
        self.assertNotIn("private", str(context.exception))

    def test_value_and_range_previews_include_settings_but_exclude_observed_values(self) -> None:
        for expected_rule in ("tool-argument-values", "tool-argument-ranges"):
            with self.subTest(rule=expected_rule):
                _, trace, invariant = next(
                    case for case in _supported_cases() if case[0] == expected_rule
                )
                finding = next(
                    item
                    for item in analyze_trace(trace, invariants=(invariant,))
                    if item.rule_id == expected_rule
                )

                preview = preview_regression_test(trace, finding, invariant)

                self.assertNotIn("private-actual-value", preview.source)
                self.assertNotIn("(99", preview.source)
                self.assertIn("Configured invariant settings may appear", preview.explanation)
                self.assertIn("trace payload values are excluded", preview.explanation)
                if expected_rule == "tool-argument-values":
                    self.assertIn("private-allowed-value", preview.source)
                else:
                    self.assertIn("(0, 10)", preview.source)
                    self.assertIn("(None, 5)", preview.source)

    def test_allowed_value_preview_escapes_python_source(self) -> None:
        hostile_value = "safe')\n__import__('os').system('unsafe')#"
        run_id = "value-injection-run"
        trace = Trace(
            run_id,
            (
                _event(
                    run_id,
                    0,
                    EventKind.TOOL_CALL,
                    name="search",
                    payload={"arguments": {"mode": "not-allowed"}},
                    event_id="value-injection-call",
                ),
            ),
        )
        invariant = ToolArgumentValuesInvariant(
            "value-injection-id",
            "search",
            {"mode": frozenset({hostile_value})},
        )
        finding = next(
            item
            for item in analyze_trace(trace, invariants=(invariant,))
            if item.rule_id == "tool-argument-values"
        )

        preview = preview_regression_test(trace, finding, invariant)

        ast.parse(preview.source)
        self.assertIn(repr(hostile_value), preview.source)
        self.assertNotIn("__import__('os').system('unsafe')#\n", preview.source)

    def test_mismatched_finding_is_rejected_without_echoing_payload(self) -> None:
        rule, trace, invariant = _supported_cases()[0]
        finding = next(
            item for item in analyze_trace(trace, invariants=(invariant,)) if item.rule_id == rule
        )
        mismatches = (
            replace(finding, finding_id="different-finding"),
            replace(finding, run_id="different-run"),
            replace(finding, evidence=()),
            replace(finding, rule_version=finding.rule_version + 1),
            replace(finding, summary="altered finding summary"),
        )
        for mismatch in mismatches:
            with self.subTest(mismatch=mismatch.finding_id):
                with self.assertRaises(RegressionPreviewError) as context:
                    preview_regression_test(trace, mismatch, invariant)
                self.assertNotIn("delete", str(context.exception))

    def test_source_excludes_trace_payload_event_ids_values_and_original_invariant_id(self) -> None:
        run_id = "privacy-run"
        trace = Trace(
            run_id,
            (
                _event(
                    run_id,
                    0,
                    EventKind.TOOL_CALL,
                    name="private-tool-name",
                    payload={
                        "arguments": {
                            "private-argument-name": "private-actual-value",
                            "other": "private-trace-payload",
                        }
                    },
                    event_id="private-event-id",
                    correlation_id="private-correlation-id",
                ),
                _event(run_id, 1, EventKind.RUN_FINISHED, event_id="private-finish-id"),
            ),
        )
        invariant = ToolSequenceInvariant("private-original-invariant-id", ("safe-tool",))
        finding = next(
            item
            for item in analyze_trace(trace, invariants=(invariant,))
            if item.rule_id == "declared-tool-sequence"
        )

        preview = preview_regression_test(trace, finding, invariant)

        for private_text in (
            "private-tool-name",
            "private-argument-name",
            "private-actual-value",
            "private-trace-payload",
            "private-event-id",
            "private-finish-id",
            "private-correlation-id",
            "private-original-invariant-id",
        ):
            self.assertNotIn(private_text, preview.source)
            self.assertNotIn(private_text, preview.explanation)
        self.assertIn("safe-tool", preview.source)
        self.assertIn("Configured invariant settings may appear", preview.explanation)
        self.assertIn("trace payload values are excluded", preview.explanation)

    def test_source_escapes_hostile_tool_and_argument_names_as_literals(self) -> None:
        hostile_tool = "search')\n__import__('os').system('unsafe')#"
        hostile_argument = "query'), __import__('os').system('unsafe')#"
        run_id = "injection-run"
        trace = Trace(
            run_id,
            (
                _event(
                    run_id,
                    0,
                    EventKind.TOOL_CALL,
                    name=hostile_tool,
                    payload={"arguments": {}},
                    event_id="injection-call",
                ),
            ),
        )
        invariant = ToolArgumentsInvariant(
            "source-injection-id", hostile_tool, frozenset({hostile_argument})
        )
        finding = next(
            item
            for item in analyze_trace(trace, invariants=(invariant,))
            if item.rule_id == "required-tool-arguments"
        )

        preview = preview_regression_test(trace, finding, invariant)

        ast.parse(preview.source)
        self.assertIn(repr(hostile_tool), preview.source)
        self.assertIn(repr(hostile_argument), preview.source)
        self.assertNotIn("__import__('os').system('unsafe')#\n", preview.source)

    def test_test_name_and_source_are_stable(self) -> None:
        rule, trace, invariant = _supported_cases()[0]
        finding = next(
            item for item in analyze_trace(trace, invariants=(invariant,)) if item.rule_id == rule
        )

        first = preview_regression_test(trace, finding, invariant)
        second = preview_regression_test(trace, finding, invariant)

        self.assertEqual(first.test_name, second.test_name)
        self.assertEqual(first.source, second.source)
        self.assertNotIn(invariant.invariant_id, first.source)
        self.assertNotIn(invariant.invariant_id, first.source)

    def test_preview_performs_no_file_writes_or_subprocess_calls(self) -> None:
        rule, trace, invariant = _supported_cases()[0]
        finding = next(
            item for item in analyze_trace(trace, invariants=(invariant,)) if item.rule_id == rule
        )
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            before = set(folder.iterdir())
            with (
                patch.object(Path, "write_text", side_effect=AssertionError("write attempted")),
                patch.object(Path, "write_bytes", side_effect=AssertionError("write attempted")),
                patch.object(subprocess, "run", side_effect=AssertionError("subprocess attempted")),
            ):
                preview = preview_regression_test(trace, finding, invariant)
            self.assertEqual(set(folder.iterdir()), before)
            self.assertTrue(preview.source)

    def test_requires_review_defaults_to_true(self) -> None:
        rule, trace, invariant = _supported_cases()[0]
        finding = next(
            item for item in analyze_trace(trace, invariants=(invariant,)) if item.rule_id == rule
        )

        preview = preview_regression_test(trace, finding, invariant)

        self.assertTrue(preview.requires_review)


if __name__ == "__main__":
    unittest.main()
