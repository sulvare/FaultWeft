from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from faultweft import AgentEvent, EventKind, Trace, analyze_trace, trace_to_json, trace_to_jsonl
from faultweft.cli import main


def make_trace(error_count: int = 1) -> Trace:
    timestamp = datetime(2026, 12, 15, tzinfo=timezone.utc)
    events = tuple(
        AgentEvent(
            run_id="report-run",
            step_index=index,
            kind=EventKind.ERROR,
            timestamp=timestamp,
            payload={"message": "private diagnostic", "api_key": "test-secret"},
        )
        for index in range(error_count)
    )
    return Trace(run_id="report-run", events=events)


class CliReportingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.folder = Path(self.temp_dir.name)

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        stdout = StringIO()
        stderr = StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def write_trace(self, trace: Trace, name: str = "trace.json") -> Path:
        path = self.folder / name
        path.write_text(trace_to_json(trace), encoding="utf-8")
        return path

    def test_inspect_json_contains_full_safe_summary_and_no_payload(self) -> None:
        timestamp = datetime(2026, 12, 15, tzinfo=timezone.utc)
        trace = Trace(
            run_id="inspect-run",
            events=(
                AgentEvent(
                    "inspect-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "search", "api_key": "test-secret"},
                    correlation_id="inspect-call",
                ),
                AgentEvent(
                    "inspect-run",
                    1,
                    EventKind.TOOL_RESULT,
                    timestamp.replace(second=1),
                    {"output": "private diagnostic"},
                    correlation_id="inspect-call",
                ),
            ),
        )
        path = self.write_trace(trace)

        code, stdout, stderr = self.run_cli("inspect", str(path), "--format", "json")

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        summary = json.loads(stdout)
        self.assertEqual(summary["trace_id"], "[REDACTED]:trace")
        self.assertEqual(summary["run_id"], "[REDACTED]:run")
        self.assertEqual(summary["schema_version"], "1.0")
        self.assertEqual(summary["event_count"], 2)
        self.assertEqual(summary["event_kind_counts"], {"tool_call": 1, "tool_result": 1})
        self.assertEqual(summary["time_range"]["start"], "2026-12-15T00:00:00+00:00")
        self.assertEqual(summary["time_range"]["end"], "2026-12-15T00:00:01+00:00")
        self.assertEqual(summary["tool_call_count"], 1)
        self.assertEqual(summary["tool_result_count"], 1)
        self.assertEqual(summary["validation_summary"]["status"], "valid")
        self.assertNotIn("test-secret", stdout)
        self.assertNotIn("private diagnostic", stdout)

    def test_inspect_text_contains_full_summary(self) -> None:
        path = self.write_trace(make_trace())

        code, stdout, stderr = self.run_cli("inspect", str(path))

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        for label in (
            "Trace ID:",
            "Run:",
            "Schema version:",
            "Events:",
            "Time range:",
            "Event kinds:",
            "Tool calls:",
            "Tool results:",
            "Validation:",
        ):
            self.assertIn(label, stdout)
        self.assertNotIn("test-secret", stdout)

    def test_json_validation_error_has_stable_shape_and_documented_exit_code(self) -> None:
        path = self.folder / "broken.json"
        path.write_text("{\nnot json", encoding="utf-8")

        code, stdout, stderr = self.run_cli("validate", str(path), "--format=json")

        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        issue = json.loads(stderr)
        self.assertEqual(set(issue), {"code", "path", "line", "severity", "message"})
        self.assertEqual(issue["code"], "JSON.INVALID")
        self.assertEqual(issue["path"], "$")
        self.assertEqual(issue["line"], 2)
        self.assertEqual(issue["severity"], "error")
        self.assertNotIn(str(path), stderr)

    def test_unsupported_schema_uses_exit_code_four(self) -> None:
        path = self.folder / "future.json"
        path.write_text('{"schema_version":"99.0"}', encoding="utf-8")

        code, stdout, stderr = self.run_cli("validate", str(path), "--format", "json")

        self.assertEqual(code, 4)
        self.assertEqual(stdout, "")
        issue = json.loads(stderr)
        self.assertEqual(issue["code"], "SCHEMA.UNSUPPORTED")
        self.assertEqual(issue["path"], "$.schema_version")

    def test_unsupported_jsonl_schema_uses_exit_code_four(self) -> None:
        path = self.folder / "future.jsonl"
        path.write_text('{"schema_version":99}\n', encoding="utf-8")

        code, stdout, stderr = self.run_cli("validate", str(path), "--format", "json")

        self.assertEqual(code, 4)
        self.assertEqual(stdout, "")
        issue = json.loads(stderr)
        self.assertEqual(issue["code"], "JSONL.UNSUPPORTED_SCHEMA_VERSION")
        self.assertEqual(issue["line"], 1)

    def test_jsonl_validation_error_includes_physical_line(self) -> None:
        path = self.folder / "broken.jsonl"
        valid_first_line = trace_to_jsonl(make_trace(error_count=2)).splitlines()[0]
        path.write_text(valid_first_line + "\n{", encoding="utf-8")

        code, stdout, stderr = self.run_cli("validate", str(path), "--format", "json")

        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        issue = json.loads(stderr)
        self.assertEqual(issue["code"], "JSONL.INVALID_JSON")
        self.assertEqual(issue["path"], "$.events")
        self.assertEqual(issue["line"], 2)

    def test_missing_file_uses_exit_code_three(self) -> None:
        missing = self.folder / "absent.json"

        code, stdout, stderr = self.run_cli("validate", str(missing), "--format", "json")

        self.assertEqual(code, 3)
        self.assertEqual(stdout, "")
        issue = json.loads(stderr)
        self.assertEqual(issue["code"], "FILE.IO")
        self.assertNotIn(str(missing), stderr)

    def test_bad_cli_arguments_use_exit_64_and_structured_error(self) -> None:
        stdout = StringIO()
        stderr = StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as context:
                main(["validate", "missing.json", "--format", "json", "--unknown"])

        self.assertEqual(context.exception.code, 64)
        issue = json.loads(stderr.getvalue())
        self.assertEqual(issue["code"], "CLI.INVALID_ARGUMENTS")
        self.assertEqual(issue["path"], None)
        self.assertEqual(stdout.getvalue(), "")

    def test_report_json_is_redacted_and_includes_diagnostics(self) -> None:
        path = self.write_trace(make_trace())

        code, stdout, stderr = self.run_cli("report", str(path), "--format", "json")

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        report = json.loads(stdout)
        self.assertEqual(report["report_version"], "1.0")
        self.assertEqual(report["finding_count"], 1)
        self.assertFalse(report["truncated"])
        finding = report["findings"][0]
        self.assertEqual(finding["category"], "explicit_error")
        self.assertEqual(finding["severity"], "error")
        self.assertEqual(finding["detector_version"], 1)
        self.assertTrue(finding["evidence"])
        self.assertTrue(finding["limitations"])
        self.assertTrue(finding["suggested_reproduction"])
        self.assertNotIn("test-secret", stdout)
        self.assertNotIn("private diagnostic", stdout)
        self.assertLessEqual(len(stdout.encode("utf-8")), report["max_output_bytes"])

    def test_report_text_includes_findings_and_reproduction_guidance(self) -> None:
        path = self.write_trace(make_trace())

        code, stdout, stderr = self.run_cli("report", str(path))

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertIn("Trace report (1.0)", stdout)
        self.assertIn("[error]", stdout)
        self.assertIn("category: explicit_error", stdout)
        self.assertIn("detector: explicit-error-event v1", stdout)
        self.assertIn("limitations:", stdout)
        self.assertIn("suggested reproduction:", stdout)
        self.assertNotIn("test-secret", stdout)
        self.assertNotIn("private diagnostic", stdout)

    def test_report_uses_stable_sequence_error_code_for_missing_result(self) -> None:
        timestamp = datetime(2026, 12, 15, tzinfo=timezone.utc)
        trace = Trace(
            run_id="missing-result-run",
            events=(
                AgentEvent(
                    "missing-result-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "search"},
                    correlation_id="call-1",
                ),
                AgentEvent(
                    "missing-result-run",
                    1,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    {},
                ),
            ),
        )
        path = self.folder / "missing-result.jsonl"
        path.write_text(trace_to_jsonl(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli("report", str(path), "--format", "json")

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        finding = json.loads(stdout)["findings"][0]
        self.assertEqual(finding["code"], "SEQUENCE.MISSING_TOOL_RESULT")
        self.assertEqual(finding["path"], "$.events[0]")
        self.assertEqual(finding["line"], 1)
        self.assertEqual(finding["severity"], "warning")

    def test_report_truncates_findings_at_the_configured_limit(self) -> None:
        path = self.write_trace(make_trace(error_count=8))

        with patch("faultweft.cli.MAX_REPORT_BYTES", 1600):
            code, stdout, stderr = self.run_cli("report", str(path), "--format", "json")

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        report = json.loads(stdout)
        self.assertTrue(report["truncated"])
        self.assertEqual(report["finding_count"], 8)
        self.assertLessEqual(len(stdout.encode("utf-8")), 1600)

        with patch("faultweft.cli.MAX_REPORT_BYTES", 1600):
            code, text_report, stderr = self.run_cli("report", str(path))

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertIn("Output truncated at 1600 bytes.", text_report)
        self.assertLessEqual(len(text_report.encode("utf-8")), 1600)

    def test_analyze_json_returns_structured_safe_findings(self) -> None:
        path = self.write_trace(make_trace())

        code, stdout, stderr = self.run_cli("analyze", str(path), "--format", "json")

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        result = json.loads(stdout)
        self.assertEqual(result["finding_count"], 1)
        finding = result["findings"][0]
        self.assertEqual(finding["severity"], "error")
        self.assertEqual(finding["path"], "$.events[0]")
        self.assertTrue(finding["detector_version"])
        self.assertNotIn("test-secret", stdout)
        self.assertNotIn("private diagnostic", stdout)

    def test_analyze_does_not_infer_answer_truth_from_natural_language(self) -> None:
        timestamp = datetime(2026, 12, 16, tzinfo=timezone.utc)
        answer_text = "Synthetic answer text: FLORP-42."
        natural_language_trace = Trace(
            run_id="semantic-scope-run",
            events=(
                AgentEvent(
                    "semantic-scope-run",
                    0,
                    EventKind.AGENT_MESSAGE,
                    timestamp,
                    {"text": answer_text},
                ),
                AgentEvent(
                    "semantic-scope-run",
                    1,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    {"message": answer_text},
                ),
            ),
        )

        self.assertEqual(analyze_trace(natural_language_trace), ())

        path = self.write_trace(natural_language_trace, "natural-language-only.json")
        code, stdout, stderr = self.run_cli("analyze", str(path), "--format", "json")

        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertEqual(json.loads(stdout), {"finding_count": 0, "findings": []})
        self.assertNotIn(answer_text, stdout)

        trace_with_explicit_marker = Trace(
            run_id="trace-evidence-run",
            events=(
                AgentEvent(
                    "trace-evidence-run",
                    0,
                    EventKind.AGENT_MESSAGE,
                    timestamp,
                    {"text": answer_text},
                ),
                AgentEvent(
                    "trace-evidence-run",
                    1,
                    EventKind.ERROR,
                    timestamp,
                    {"message": "Synthetic error marker."},
                ),
                AgentEvent(
                    "trace-evidence-run",
                    2,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    {"message": answer_text},
                ),
            ),
        )
        findings = analyze_trace(trace_with_explicit_marker)

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].rule_id, "explicit-error-event")
        self.assertTrue(findings[0].deterministic)
        self.assertEqual([item.step_index for item in findings[0].evidence], [1])
        self.assertNotIn(answer_text, repr(findings[0]))

        marker_path = self.write_trace(trace_with_explicit_marker, "trace-marker.json")
        code, stdout, stderr = self.run_cli("analyze", str(marker_path), "--format", "json")
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        result = json.loads(stdout)
        self.assertEqual(result["finding_count"], 1)
        finding = result["findings"][0]
        self.assertEqual(finding["rule_id"], "explicit-error-event")
        self.assertEqual(finding["evidence"][0]["step_index"], 1)
        self.assertNotIn(answer_text, stdout)

    def test_invalid_custom_analyzer_option_uses_json_exit_code_64(self) -> None:
        path = self.write_trace(make_trace())

        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--require-argument", "invalid", "--format", "json"
        )

        self.assertEqual(code, 64)
        self.assertEqual(stdout, "")
        issue = json.loads(stderr)
        self.assertEqual(issue["code"], "CLI.INVALID_ARGUMENTS")


if __name__ == "__main__":
    unittest.main()
