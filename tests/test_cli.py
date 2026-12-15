from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from faultweft import AgentEvent, EventKind, Trace, trace_to_json, trace_to_jsonl
from faultweft.cli import main


def make_trace() -> Trace:
    return Trace(
        run_id="cli-run",
        events=(
            AgentEvent(
                run_id="cli-run",
                step_index=0,
                kind=EventKind.AGENT_MESSAGE,
                timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
                payload={
                    "text": "synthetic secret text",
                    "api_key": "synthetic-api-key",
                },
            ),
        ),
    )


class CliTests(unittest.TestCase):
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

    def make_preview_trace_file(self) -> Path:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "preview-write-run",
            (
                AgentEvent(
                    "preview-write-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {
                        "name": "delete",
                        "arguments": {"path": "private-preview-path"},
                    },
                    event_id="private-preview-event",
                ),
                AgentEvent(
                    "preview-write-run",
                    1,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="preview-write-finish",
                ),
            ),
        )
        path = self.folder / "preview_write_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")
        return path

    def test_preview_test_write_yes_on_tty_saves_source_without_execution(self) -> None:
        trace_path = self.make_preview_trace_file()
        for index, response in enumerate(("yes", "YES")):
            with self.subTest(response=response):
                output_path = self.folder / f"preview_regression_{index}.py"
                stdin = Mock()
                stdin.isatty.return_value = True

                with (
                    patch("sys.stdin", stdin),
                    patch("builtins.input", return_value=response) as input_mock,
                    patch(
                        "builtins.exec",
                        side_effect=AssertionError("preview source must not execute"),
                    ),
                ):
                    code, stdout, stderr = self.run_cli(
                        "preview-test",
                        str(trace_path),
                        "--expected-tools",
                        "search",
                        "--test-root",
                        str(self.folder),
                        "--write",
                        str(output_path),
                    )

                self.assertEqual(code, 0)
                input_mock.assert_called_once()
                stdin.isatty.assert_called_once_with()
                self.assertTrue(output_path.is_file())
                source = output_path.read_text(encoding="utf-8")
                self.assertIn("def test_regression_", source)
                self.assertIn("analyze_trace(trace_under_test", source)
                self.assertNotIn("private-preview-path", source)
                self.assertNotIn("private-preview-event", source)
                self.assertIn("Preview only", stdout)
                self.assertEqual(stderr, "")

    def test_preview_test_write_no_or_eof_does_not_create_file(self) -> None:
        for response in ("no", "yes please", "eof"):
            with self.subTest(response=response):
                trace_path = self.make_preview_trace_file()
                output_path = self.folder / f"preview_{response.replace(' ', '_')}.py"
                stdin = Mock()
                stdin.isatty.return_value = True
                input_mock = (
                    patch("builtins.input", side_effect=EOFError)
                    if response == "eof"
                    else patch("builtins.input", return_value=response)
                )

                with patch("sys.stdin", stdin), input_mock as mocked_input:
                    _, stdout, stderr = self.run_cli(
                        "preview-test",
                        str(trace_path),
                        "--expected-tools",
                        "search",
                        "--test-root",
                        str(self.folder),
                        "--write",
                        str(output_path),
                    )

                self.assertFalse(output_path.exists())
                mocked_input.assert_called_once()
                stdin.isatty.assert_called_once_with()
                self.assertNotIn("private-preview-path", stdout + stderr)

    def test_preview_test_write_refuses_non_tty_without_prompting_or_writing(self) -> None:
        trace_path = self.make_preview_trace_file()
        output_path = self.folder / "preview_non_tty.py"
        stdin = Mock()
        stdin.isatty.return_value = False

        with (
            patch("sys.stdin", stdin),
            patch("builtins.input") as input_mock,
        ):
            code, stdout, stderr = self.run_cli(
                "preview-test",
                str(trace_path),
                "--expected-tools",
                "search",
                "--test-root",
                str(self.folder),
                "--write",
                str(output_path),
            )

        self.assertNotEqual(code, 0)
        input_mock.assert_not_called()
        stdin.isatty.assert_called_once_with()
        self.assertFalse(output_path.exists())
        self.assertIn("Preview only: not executed; review required before saving", stdout)
        self.assertNotIn(str(output_path), stderr)

    def test_preview_test_write_rejects_non_python_extension(self) -> None:
        trace_path = self.make_preview_trace_file()
        output_path = self.folder / "preview_regression.txt"
        stdin = Mock()
        stdin.isatty.return_value = True

        with (
            patch("sys.stdin", stdin),
            patch("builtins.input", return_value="yes"),
        ):
            code, stdout, stderr = self.run_cli(
                "preview-test",
                str(trace_path),
                "--expected-tools",
                "search",
                "--test-root",
                str(self.folder),
                "--write",
                str(output_path),
            )

        self.assertNotEqual(code, 0)
        self.assertFalse(output_path.exists())
        self.assertNotIn(str(output_path), stderr)
        self.assertNotIn("private-preview-path", stdout + stderr)

    def test_preview_test_write_does_not_overwrite_existing_target(self) -> None:
        trace_path = self.make_preview_trace_file()
        output_path = self.folder / "existing_preview.py"
        original = "existing content must stay intact\n"
        output_path.write_text(original, encoding="utf-8")
        stdin = Mock()
        stdin.isatty.return_value = True

        with (
            patch("sys.stdin", stdin),
            patch("builtins.input", return_value="yes"),
        ):
            code, stdout, stderr = self.run_cli(
                "preview-test",
                str(trace_path),
                "--expected-tools",
                "search",
                "--test-root",
                str(self.folder),
                "--write",
                str(output_path),
            )

        self.assertNotEqual(code, 0)
        self.assertEqual(output_path.read_text(encoding="utf-8"), original)
        self.assertNotIn(str(output_path), stderr)

    def test_preview_test_prints_reviewable_skeleton_without_payload_or_writes(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "preview-run",
            (
                AgentEvent(
                    "preview-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {
                        "name": "delete",
                        "arguments": {"path": "private-path", "token": "private-token"},
                    },
                    event_id="private-event-id",
                ),
                AgentEvent(
                    "preview-run",
                    1,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="finish-event-id",
                ),
            ),
        )
        path = self.folder / "preview_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")
        before = set(self.folder.iterdir())

        with (
            patch.object(Path, "write_text", side_effect=AssertionError("write attempted")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("write attempted")),
        ):
            code, stdout, stderr = self.run_cli(
                "preview-test", str(path), "--expected-tools", "search", "summarize"
            )

        self.assertEqual(code, 0)
        self.assertIn("Preview only: not saved or executed; review required", stdout)
        self.assertIn("Finding: fw-", stdout)
        self.assertIn("Explanation:", stdout)
        self.assertIn("def test_regression_", stdout)
        self.assertIn("analyze_trace(trace_under_test", stdout)
        self.assertNotIn("private-path", stdout)
        self.assertNotIn("private-token", stdout)
        self.assertNotIn("private-event-id", stdout)
        self.assertEqual(stderr, "")
        self.assertEqual(set(self.folder.iterdir()), before)

    def test_preview_test_supports_known_tools_allowlist_without_payload(self) -> None:
        path = self.make_preview_trace_file()

        code, stdout, stderr = self.run_cli("preview-test", str(path), "--known-tools", "search")

        self.assertEqual(code, 0)
        self.assertIn("unknown-tool", stdout)
        self.assertIn("KnownToolsInvariant", stdout)
        self.assertIn("known_tools=frozenset({'search'})", stdout)
        self.assertNotIn("delete", stdout)
        self.assertNotIn("private-preview-path", stdout)
        self.assertEqual(stderr, "")

    def test_preview_test_supports_tool_precedence_without_payload_or_writes(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "preview-precedence-run",
            (
                AgentEvent(
                    "preview-precedence-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {
                        "name": "send",
                        "arguments": {"message": "private-message"},
                    },
                    event_id="private-precedence-event",
                ),
                AgentEvent(
                    "preview-precedence-run",
                    1,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="finish-event",
                ),
            ),
        )
        path = self.folder / "precedence_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")
        before = set(self.folder.iterdir())

        with (
            patch.object(Path, "write_text", side_effect=AssertionError("write attempted")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("write attempted")),
        ):
            code, stdout, stderr = self.run_cli(
                "preview-test", str(path), "--tool-before", "approve:send"
            )

        self.assertEqual(code, 0)
        self.assertIn("Preview only: not saved or executed; review required", stdout)
        self.assertIn("from faultweft import ToolPrecedenceInvariant", stdout)
        self.assertIn("prerequisite_tool='approve'", stdout)
        self.assertIn("dependent_tool='send'", stdout)
        self.assertNotIn("private-message", stdout)
        self.assertNotIn("private-precedence-event", stdout)
        self.assertEqual(stderr, "")
        self.assertEqual(set(self.folder.iterdir()), before)

    def test_preview_test_supports_correlated_result_order_without_payload_or_writes(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "preview-result-order-run",
            (
                AgentEvent(
                    "preview-result-order-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {
                        "name": "approve",
                        "arguments": {"request": "private-request"},
                    },
                    event_id="private-approve-call",
                    correlation_id="private-correlation-id",
                ),
                AgentEvent(
                    "preview-result-order-run",
                    1,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {
                        "name": "send",
                        "arguments": {"message": "private-message"},
                    },
                    event_id="private-send-call",
                ),
                AgentEvent(
                    "preview-result-order-run",
                    2,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "ok", "output": "private-result"},
                    event_id="private-approve-result",
                    correlation_id="private-correlation-id",
                ),
                AgentEvent(
                    "preview-result-order-run",
                    3,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="finish-event",
                ),
            ),
        )
        path = self.folder / "result_order_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")
        before = set(self.folder.iterdir())

        with (
            patch.object(Path, "write_text", side_effect=AssertionError("write attempted")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("write attempted")),
        ):
            code, stdout, stderr = self.run_cli(
                "preview-test", str(path), "--tool-result-before", "approve:send"
            )

        self.assertEqual(code, 0)
        self.assertIn("Preview only: not saved or executed; review required", stdout)
        self.assertIn("from faultweft import ToolResultBeforeToolInvariant", stdout)
        self.assertIn("prerequisite_tool='approve'", stdout)
        self.assertIn("dependent_tool='send'", stdout)
        self.assertIn("does not verify that the result indicates success", stdout)
        self.assertNotIn("private-request", stdout)
        self.assertNotIn("private-message", stdout)
        self.assertNotIn("private-result", stdout)
        self.assertNotIn("private-correlation-id", stdout)
        self.assertNotIn("private-approve-call", stdout)
        self.assertEqual(stderr, "")
        self.assertEqual(set(self.folder.iterdir()), before)

    def test_preview_test_supports_required_argument_without_payload_or_writes(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "preview-required-argument-run",
            (
                AgentEvent(
                    "preview-required-argument-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {
                        "name": "search",
                        "arguments": {"private-key": "private-value"},
                    },
                    event_id="private-argument-event",
                ),
            ),
        )
        path = self.folder / "required_argument_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")
        before = set(self.folder.iterdir())

        with (
            patch.object(Path, "write_text", side_effect=AssertionError("write attempted")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("write attempted")),
        ):
            code, stdout, stderr = self.run_cli(
                "preview-test", str(path), "--require-argument", "search:query:term"
            )

        self.assertEqual(code, 0)
        self.assertIn("Preview only: not saved or executed; review required", stdout)
        self.assertIn("from faultweft import ToolArgumentsInvariant", stdout)
        self.assertIn("tool_name='search'", stdout)
        self.assertIn("required_arguments=frozenset({'query:term'})", stdout)
        self.assertNotIn("private-key", stdout)
        self.assertNotIn("private-value", stdout)
        self.assertNotIn("private-argument-event", stdout)
        self.assertEqual(stderr, "")
        self.assertEqual(set(self.folder.iterdir()), before)

    def test_preview_test_supports_argument_type_without_payload_or_writes(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "preview-argument-type-run",
            (
                AgentEvent(
                    "preview-argument-type-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {
                        "name": "search",
                        "arguments": {"query": "private-query-value"},
                    },
                    event_id="private-argument-type-event",
                ),
            ),
        )
        path = self.folder / "argument_type_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")
        before = set(self.folder.iterdir())

        with (
            patch.object(Path, "write_text", side_effect=AssertionError("write attempted")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("write attempted")),
        ):
            code, stdout, stderr = self.run_cli(
                "preview-test", str(path), "--argument-type", "search:query:number"
            )

        self.assertEqual(code, 0)
        self.assertIn("Preview only: not saved or executed; review required", stdout)
        self.assertIn("from faultweft import ToolArgumentTypesInvariant", stdout)
        self.assertIn("tool_name='search'", stdout)
        self.assertIn("argument_types={'query': 'number'}", stdout)
        self.assertNotIn("private-query-value", stdout)
        self.assertNotIn("private-argument-type-event", stdout)
        self.assertEqual(stderr, "")
        self.assertEqual(set(self.folder.iterdir()), before)

    def test_preview_test_supports_repeated_argument_value_allowlist_without_payload(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "preview-argument-value-run",
            (
                AgentEvent(
                    "preview-argument-value-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {
                        "name": "search",
                        "arguments": {"mode": "private-observed-value"},
                    },
                    event_id="private-argument-value-event",
                ),
            ),
        )
        path = self.folder / "argument_value_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")
        before = set(self.folder.iterdir())

        with (
            patch.object(Path, "write_text", side_effect=AssertionError("write attempted")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("write attempted")),
        ):
            code, stdout, stderr = self.run_cli(
                "preview-test",
                str(path),
                "--argument-value",
                "search:mode:allowed:with:colon",
                "--argument-value",
                "search:mode:second",
            )

        self.assertEqual(code, 0)
        self.assertIn("Preview only: not saved or executed; review required", stdout)
        self.assertIn("from faultweft import ToolArgumentValuesInvariant", stdout)
        self.assertIn("tool_name='search'", stdout)
        self.assertIn(
            "allowed_values={'mode': frozenset({'allowed:with:colon', 'second'})}", stdout
        )
        self.assertNotIn("private-observed-value", stdout)
        self.assertNotIn("private-argument-value-event", stdout)
        self.assertEqual(stderr, "")
        self.assertEqual(set(self.folder.iterdir()), before)

    def test_preview_test_supports_argument_ranges_without_payload(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "preview-argument-range-run",
            (
                AgentEvent(
                    "preview-argument-range-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {
                        "name": "search",
                        "arguments": {"score": 99, "attempt": 0},
                    },
                    event_id="private-argument-range-event",
                ),
            ),
        )
        path = self.folder / "argument_range_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")
        before = set(self.folder.iterdir())

        with (
            patch.object(Path, "write_text", side_effect=AssertionError("write attempted")),
            patch.object(Path, "write_bytes", side_effect=AssertionError("write attempted")),
        ):
            code, stdout, stderr = self.run_cli(
                "preview-test",
                str(path),
                "--argument-range",
                "search:score:0:10",
                "--argument-range",
                "search:attempt:1:",
            )

        self.assertEqual(code, 0)
        self.assertIn("Preview only: not saved or executed; review required", stdout)
        self.assertIn("from faultweft import ToolArgumentRangesInvariant", stdout)
        self.assertIn("argument_ranges={'attempt': (1, None), 'score': (0, 10)}", stdout)
        self.assertNotIn("private-argument-range-event", stdout)
        self.assertNotIn("score': (99", stdout)
        self.assertNotIn("attempt': (0", stdout)
        self.assertEqual(stderr, "")
        self.assertEqual(set(self.folder.iterdir()), before)

    def test_preview_test_without_matching_finding_reports_generic_error(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "preview-run",
            (
                AgentEvent(
                    "preview-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "search"},
                    event_id="search-call",
                ),
                AgentEvent(
                    "preview-run",
                    1,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="finish-event",
                ),
            ),
        )
        path = self.folder / "matching_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli("preview-test", str(path), "--expected-tools", "search")

        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "error: no matching finding is available for preview\n")
        self.assertNotIn(str(path), stderr)

    def test_preview_test_without_precedence_finding_reports_generic_error(self) -> None:
        path = self.folder / "no_precedence_finding.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "preview-test", str(path), "--tool-before", "approve:send"
        )

        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "error: no matching finding is available for preview\n")
        self.assertNotIn(str(path), stderr)

    def test_preview_test_no_finding_when_failed_correlated_result_is_before_dependent(
        self,
    ) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "failed-result-order-run",
            (
                AgentEvent(
                    "failed-result-order-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "approve"},
                    event_id="approve-call",
                    correlation_id="approval-correlation",
                ),
                AgentEvent(
                    "failed-result-order-run",
                    1,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "failed"},
                    event_id="approve-result",
                    correlation_id="approval-correlation",
                ),
                AgentEvent(
                    "failed-result-order-run",
                    2,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "send"},
                    event_id="send-call",
                ),
                AgentEvent(
                    "failed-result-order-run",
                    3,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="finish-event",
                ),
            ),
        )
        path = self.folder / "failed_result_order_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "preview-test", str(path), "--tool-result-before", "approve:send"
        )

        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "error: no matching finding is available for preview\n")

    def test_preview_test_no_finding_when_required_argument_is_present(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "present-required-argument-run",
            (
                AgentEvent(
                    "present-required-argument-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "search", "arguments": {"query": None}},
                    event_id="search-call",
                ),
                AgentEvent(
                    "present-required-argument-run",
                    1,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="finish-event",
                ),
            ),
        )
        path = self.folder / "present_required_argument_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "preview-test", str(path), "--require-argument", "search:query"
        )

        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "error: no matching finding is available for preview\n")

    def test_preview_test_no_finding_when_argument_type_matches(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        trace = Trace(
            "matching-argument-type-run",
            (
                AgentEvent(
                    "matching-argument-type-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "search", "arguments": {"query": "public query"}},
                    event_id="search-call",
                ),
            ),
        )
        path = self.folder / "matching_argument_type_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "preview-test", str(path), "--argument-type", "search:query:string"
        )

        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "error: no matching finding is available for preview\n")

    def test_preview_test_rejects_malformed_result_order_configuration_generically(self) -> None:
        path = self.folder / "invalid_result_order_trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        for specification in (
            "private-tool-name:",
            "private-tool-name:private-tool-name",
            "private-tool-name:other:extra",
        ):
            with self.subTest(specification=specification):
                code, stdout, stderr = self.run_cli(
                    "preview-test",
                    str(path),
                    "--tool-result-before",
                    specification,
                )

                self.assertEqual(code, 64)
                self.assertEqual(stdout, "")
                self.assertEqual(stderr, "error: invalid preview configuration\n")
                self.assertNotIn("private-tool-name", stderr)

    def test_preview_test_rejects_malformed_required_argument_configuration_generically(
        self,
    ) -> None:
        path = self.folder / "invalid_required_argument_trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        for specification in (
            "private-tool-name:",
            ":private-argument-name",
        ):
            with self.subTest(specification=specification):
                code, stdout, stderr = self.run_cli(
                    "preview-test",
                    str(path),
                    "--require-argument",
                    specification,
                )

                self.assertEqual(code, 64)
                self.assertEqual(stdout, "")
                self.assertEqual(stderr, "error: invalid preview configuration\n")
                self.assertNotIn("private-tool-name", stderr)
                self.assertNotIn("private-argument-name", stderr)

    def test_preview_test_rejects_malformed_argument_type_configuration_generically(self) -> None:
        path = self.folder / "invalid_argument_type_trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        for specification in (
            "private-tool-name:private-argument-name",
            "private-tool-name::string",
            "private-tool-name:private-argument-name:unknown-type",
        ):
            with self.subTest(specification=specification):
                code, stdout, stderr = self.run_cli(
                    "preview-test", str(path), "--argument-type", specification
                )

                self.assertEqual(code, 64)
                self.assertEqual(stdout, "")
                self.assertEqual(stderr, "error: invalid preview configuration\n")
                self.assertNotIn("private-tool-name", stderr)
                self.assertNotIn("private-argument-name", stderr)

    def test_preview_test_rejects_malformed_value_and_range_configurations_generically(
        self,
    ) -> None:
        path = self.folder / "invalid_value_range_preview_trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")
        invalid_arguments = (
            (
                "--argument-value",
                "private-tool-name:",
            ),
            (
                "--argument-value",
                ":private-argument-name:value",
            ),
            (
                "--argument-value",
                "private-tool-name:argument:first",
                "--argument-value",
                "other-tool:argument:second",
            ),
            (
                "--argument-range",
                "private-tool-name:score:not-a-number:10",
            ),
            (
                "--argument-range",
                "private-tool-name:score::",
            ),
            (
                "--argument-range",
                "private-tool-name:score:9:1",
            ),
            (
                "--argument-range",
                "private-tool-name:score:0:10",
                "--argument-range",
                "other-tool:attempt:0:5",
            ),
        )

        for configuration in invalid_arguments:
            with self.subTest(configuration=configuration):
                code, stdout, stderr = self.run_cli("preview-test", str(path), *configuration)

                self.assertEqual(code, 64)
                self.assertEqual(stdout, "")
                self.assertEqual(stderr, "error: invalid preview configuration\n")
                self.assertNotIn("private-tool-name", stderr)
                self.assertNotIn("private-argument-name", stderr)
                self.assertNotIn("not-a-number", stderr)

    def test_preview_test_invalid_configuration_does_not_echo_tool_name(self) -> None:
        path = self.folder / "invalid_preview_trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")
        private_tool_name = "private-tool-name"

        code, stdout, stderr = self.run_cli(
            "preview-test", str(path), "--expected-tools", private_tool_name, ""
        )

        self.assertEqual(code, 64)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "error: invalid preview configuration\n")
        self.assertNotIn(private_tool_name, stderr)

    def test_preview_test_rejects_malformed_or_identical_precedence_names_generically(self) -> None:
        path = self.folder / "invalid_precedence_trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        for specification in (
            "private-tool-name:",
            "private-tool-name:private-tool-name",
            "private-tool-name:other:extra",
        ):
            with self.subTest(specification=specification):
                code, stdout, stderr = self.run_cli(
                    "preview-test", str(path), "--tool-before", specification
                )

                self.assertEqual(code, 64)
                self.assertEqual(stdout, "")
                self.assertEqual(stderr, "error: invalid preview configuration\n")
                self.assertNotIn("private-tool-name", stderr)

    def test_preview_test_requires_exactly_one_invariant_option(self) -> None:
        path = self.folder / "exclusive_preview_options.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        invalid_arguments = (
            [
                "preview-test",
                str(path),
                "--expected-tools",
                "search",
                "--tool-before",
                "approve:send",
            ],
            [
                "preview-test",
                str(path),
                "--expected-tools",
                "search",
                "--require-argument",
                "search:query",
            ],
            [
                "preview-test",
                str(path),
                "--expected-tools",
                "search",
                "--argument-type",
                "search:query:string",
            ],
            [
                "preview-test",
                str(path),
                "--argument-value",
                "search:query:one",
                "--argument-range",
                "search:query:0:10",
            ],
            ["preview-test", str(path)],
        )
        for arguments in invalid_arguments:
            with self.subTest(arguments=arguments):
                stderr = StringIO()
                with redirect_stderr(stderr), self.assertRaises(SystemExit) as context:
                    main(arguments)

                self.assertEqual(context.exception.code, 64)
                self.assertIn("usage: faultweft preview-test", stderr.getvalue())

    def test_validate_accepts_json_trace(self) -> None:
        path = self.folder / "trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        code, stdout, stderr = self.run_cli("validate", str(path))

        self.assertEqual(code, 0)
        self.assertIn("Valid trace (1 event)", stdout)
        self.assertNotIn("cli-run", stdout)
        self.assertEqual(stderr, "")

    def test_inspect_accepts_jsonl_without_printing_payload(self) -> None:
        trace = make_trace()
        path = self.folder / "trace.jsonl"
        path.write_text(trace_to_jsonl(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli("inspect", str(path))

        self.assertEqual(code, 0)
        self.assertIn("Run: [REDACTED]:run", stdout)
        self.assertIn("0 event=[REDACTED]:event:0 agent_message", stdout)
        self.assertNotIn("cli-run", stdout)
        self.assertNotIn(trace.events[0].event_id, stdout)
        self.assertNotIn("synthetic secret text", stdout)
        self.assertEqual(stderr, "")

    def test_invalid_trace_returns_error_without_traceback(self) -> None:
        path = self.folder / "broken.json"
        path.write_text("{}", encoding="utf-8")

        code, stdout, stderr = self.run_cli("validate", str(path))

        self.assertEqual(code, 2)
        self.assertEqual(stdout, "")
        self.assertTrue(stderr.startswith("error:"))
        self.assertNotIn(str(path), stderr)

    def test_unsupported_extension_returns_error(self) -> None:
        path = self.folder / "trace.txt"
        path.write_text("{}", encoding="utf-8")

        code, stdout, stderr = self.run_cli("validate", str(path))

        self.assertEqual(code, 3)
        self.assertEqual(stdout, "")
        self.assertIn("extension must be .json or .jsonl", stderr)

    def test_sanitize_writes_a_redacted_copy(self) -> None:
        source = self.folder / "input.json"
        output = self.folder / "sanitized.jsonl"
        output_without_text_scan = self.folder / "field-only.jsonl"
        raw_json = trace_to_json(make_trace()).replace(
            "synthetic secret text",
            "token=synthetic-cli-secret",
        )
        source.write_text(raw_json, encoding="utf-8")

        code, stdout, stderr = self.run_cli("sanitize", str(source), "--output", str(output))

        self.assertEqual(code, 0)
        self.assertIn("Sanitized trace written", stdout)
        self.assertIn("best-effort", stdout)
        self.assertEqual(stderr, "")
        written = output.read_text(encoding="utf-8")
        self.assertNotIn("synthetic-cli-secret", written)
        self.assertNotIn("synthetic-api-key", written)
        self.assertIn("[REDACTED]", written)

        code, stdout, stderr = self.run_cli(
            "sanitize",
            str(source),
            "--output",
            str(output_without_text_scan),
            "--no-scan-text",
        )
        self.assertEqual(code, 0)
        self.assertIn("scanning is disabled", stdout)
        self.assertEqual(stderr, "")
        self.assertIn("synthetic-cli-secret", output_without_text_scan.read_text(encoding="utf-8"))

    def test_analyze_reports_error_evidence_without_payload(self) -> None:
        trace = make_trace()
        error_event = AgentEvent(
            run_id=trace.run_id,
            step_index=1,
            kind=EventKind.ERROR,
            timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
            payload={"message": "private error detail"},
            event_id="error-event-1",
        )
        trace = Trace(run_id=trace.run_id, events=(trace.events[0], error_event))
        path = self.folder / "errors.jsonl"
        path.write_text(trace_to_jsonl(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli("analyze", str(path))

        self.assertEqual(code, 0)
        self.assertIn("Findings: 1", stdout)
        self.assertIn("explicit-error-event", stdout)
        self.assertIn("confidence: high", stdout)
        self.assertIn("[REDACTED]:event:1", stdout)
        self.assertNotIn("error-event-1", stdout)
        self.assertNotIn("private error detail", stdout)
        self.assertEqual(stderr, "")

    def test_analyze_reports_failed_tool_result_without_output(self) -> None:
        event = AgentEvent(
            run_id="tool-run",
            step_index=0,
            kind=EventKind.TOOL_RESULT,
            timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
            payload={"status": "failed", "output": "private output"},
            event_id="tool-event-1",
        )
        path = self.folder / "tool_failure.json"
        path.write_text(trace_to_json(Trace("tool-run", (event,))), encoding="utf-8")

        code, stdout, stderr = self.run_cli("analyze", str(path))

        self.assertEqual(code, 0)
        self.assertIn("failed-tool-result", stdout)
        self.assertIn("[REDACTED]:event:0", stdout)
        self.assertNotIn("tool-event-1", stdout)
        self.assertNotIn("private output", stdout)
        self.assertEqual(stderr, "")

    def test_analyze_reports_missing_result_with_call_and_finish_evidence(self) -> None:
        call = AgentEvent(
            "missing-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "query": "private query"},
            event_id="call-missing-1",
            correlation_id="interaction-missing-1",
        )
        finish = AgentEvent(
            "missing-run",
            1,
            EventKind.RUN_FINISHED,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            event_id="finish-missing-1",
        )
        path = self.folder / "missing_result.json"
        path.write_text(trace_to_json(Trace("missing-run", (call, finish))), encoding="utf-8")

        code, stdout, stderr = self.run_cli("analyze", str(path))

        self.assertEqual(code, 0)
        self.assertIn("missing-tool-result", stdout)
        self.assertIn("[warning]", stdout)
        self.assertIn("[REDACTED]:event:0", stdout)
        self.assertIn("[REDACTED]:event:1", stdout)
        self.assertNotIn("call-missing-1", stdout)
        self.assertNotIn("finish-missing-1", stdout)
        self.assertNotIn("private query", stdout)
        self.assertEqual(stderr, "")

    def test_analyze_reports_repeated_failures_without_arguments(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        events = []
        for index in range(2):
            correlation_id = f"interaction-{index}"
            events.extend(
                (
                    AgentEvent(
                        "retry-run",
                        index * 2,
                        EventKind.TOOL_CALL,
                        timestamp,
                        {"name": "search", "arguments": {"query": "private search term"}},
                        event_id=f"call-{index}",
                        correlation_id=correlation_id,
                    ),
                    AgentEvent(
                        "retry-run",
                        index * 2 + 1,
                        EventKind.TOOL_RESULT,
                        timestamp,
                        {"status": "failed", "output": "private output"},
                        event_id=f"result-{index}",
                        correlation_id=correlation_id,
                    ),
                )
            )
        events.append(
            AgentEvent("retry-run", 4, EventKind.RUN_FINISHED, timestamp, event_id="finish")
        )
        path = self.folder / "retries.json"
        path.write_text(trace_to_json(Trace("retry-run", tuple(events))), encoding="utf-8")

        code, stdout, stderr = self.run_cli("analyze", str(path))

        self.assertEqual(code, 0)
        self.assertIn("repeated-failed-tool-call", stdout)
        self.assertNotIn("private search term", stdout)
        self.assertNotIn("private output", stdout)
        self.assertEqual(stderr, "")

    def test_analyze_checks_explicit_expected_tool_order(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        trace = Trace(
            "workflow-run",
            (
                AgentEvent(
                    "workflow-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "search"},
                    event_id="search-call",
                ),
                AgentEvent(
                    "workflow-run",
                    1,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "delete", "arguments": {"path": "private path"}},
                    event_id="unexpected-call",
                ),
                AgentEvent(
                    "workflow-run",
                    2,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="workflow-finish",
                ),
            ),
        )
        path = self.folder / "workflow.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--expected-tools", "search", "summarize"
        )

        self.assertEqual(code, 0)
        self.assertIn("declared-tool-sequence", stdout)
        self.assertIn("[REDACTED]:event:1", stdout)
        self.assertNotIn("unexpected-call", stdout)
        self.assertNotIn("private path", stdout)
        self.assertEqual(stderr, "")

    def test_analyze_checks_explicit_known_tools_in_json_without_name_or_payload(self) -> None:
        path = self.make_preview_trace_file()

        default_code, default_stdout, default_stderr = self.run_cli(
            "analyze", str(path), "--format", "json"
        )
        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--known-tools", "search", "--format", "json"
        )
        result = json.loads(stdout)

        self.assertEqual(default_code, 0)
        self.assertEqual(json.loads(default_stdout)["finding_count"], 0)
        self.assertEqual(default_stderr, "")
        self.assertEqual(code, 0)
        self.assertEqual(result["finding_count"], 1)
        self.assertEqual(result["findings"][0]["code"], "TOOL.UNKNOWN_NAME")
        self.assertEqual(result["findings"][0]["rule_id"], "unknown-tool")
        self.assertEqual(result["findings"][0]["severity"], "warning")
        self.assertNotIn("delete", stdout)
        self.assertNotIn("private-preview-path", stdout)
        self.assertNotIn("private-preview-event", stdout)
        self.assertEqual(stderr, "")

    def test_report_accepts_known_tools_allowlist(self) -> None:
        path = self.make_preview_trace_file()

        code, stdout, stderr = self.run_cli(
            "report", str(path), "--known-tools", "search", "--format", "json"
        )
        report = json.loads(stdout)

        self.assertEqual(code, 0)
        self.assertEqual(report["finding_count"], 1)
        self.assertEqual(report["findings"][0]["code"], "TOOL.UNKNOWN_NAME")
        self.assertNotIn("delete", stdout)
        self.assertNotIn("private-preview-path", stdout)
        self.assertEqual(stderr, "")

    def test_analyze_rejects_blank_known_tool_name_generically(self) -> None:
        path = self.make_preview_trace_file()

        code, stdout, stderr = self.run_cli("analyze", str(path), "--known-tools", "")

        self.assertEqual(code, 64)
        self.assertEqual(stdout, "")
        self.assertIn("invalid --known-tools configuration", stderr)
        self.assertNotIn("delete", stderr)

    def test_analyze_checks_tool_precedence_without_printing_payload(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        trace = Trace(
            "precedence-run",
            (
                AgentEvent(
                    "precedence-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "send", "arguments": {"token": "private-secret"}},
                    event_id="send-call",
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
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="precedence-finish",
                ),
            ),
        )
        path = self.folder / "precedence_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli("analyze", str(path), "--tool-before", "approve:send")

        self.assertEqual(code, 0)
        self.assertIn("declared-tool-precedence", stdout)
        self.assertIn("[REDACTED]:event:0", stdout)
        self.assertNotIn("send-call", stdout)
        self.assertNotIn("private-secret", stdout)
        self.assertEqual(stderr, "")

    def test_invalid_tool_precedence_option_returns_error(self) -> None:
        path = self.folder / "trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--tool-before", "missing-separator"
        )

        self.assertEqual(code, 64)
        self.assertEqual(stdout, "")
        self.assertIn("TOOL_A:TOOL_B", stderr)

    def test_tool_precedence_option_rejects_identical_tools(self) -> None:
        path = self.folder / "trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        code, stdout, stderr = self.run_cli("analyze", str(path), "--tool-before", "search:search")

        self.assertEqual(code, 64)
        self.assertEqual(stdout, "")
        self.assertIn("must differ", stderr)

    def test_tool_result_before_finding_uses_dependent_call_without_payload(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        trace = Trace(
            "result-order-run",
            (
                AgentEvent(
                    "result-order-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "approve", "arguments": {"token": "private-call-token"}},
                    event_id="approve-call",
                    correlation_id="approve-id",
                ),
                AgentEvent(
                    "result-order-run",
                    1,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "send", "arguments": {"body": "private-message-body"}},
                    event_id="send-call",
                    correlation_id="send-id",
                ),
                AgentEvent(
                    "result-order-run",
                    2,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"output": "private-approval-result"},
                    event_id="approve-result",
                    correlation_id="approve-id",
                ),
                AgentEvent(
                    "result-order-run",
                    3,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "ok", "output": "private-send-result"},
                    event_id="send-result",
                    correlation_id="send-id",
                ),
                AgentEvent(
                    "result-order-run",
                    4,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="result-order-finish",
                ),
            ),
        )
        path = self.folder / "result_order_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--tool-result-before", "approve:send"
        )

        self.assertEqual(code, 0)
        self.assertIn("Findings: 1", stdout)
        self.assertIn("tool-result-before-tool", stdout)
        self.assertIn("[REDACTED]:event:1", stdout)
        self.assertNotIn("send-call", stdout)
        for private_text in (
            "private-call-token",
            "private-message-body",
            "private-approval-result",
            "private-send-result",
        ):
            self.assertNotIn(private_text, stdout)
        self.assertEqual(stderr, "")

    def test_tool_result_before_accepts_correct_sequence(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        trace = Trace(
            "result-order-run",
            (
                AgentEvent(
                    "result-order-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "approve"},
                    event_id="approve-call",
                    correlation_id="approve-id",
                ),
                AgentEvent(
                    "result-order-run",
                    1,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "ok"},
                    event_id="approve-result",
                    correlation_id="approve-id",
                ),
                AgentEvent(
                    "result-order-run",
                    2,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "send"},
                    event_id="send-call",
                    correlation_id="send-id",
                ),
                AgentEvent(
                    "result-order-run",
                    3,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "ok"},
                    event_id="send-result",
                    correlation_id="send-id",
                ),
                AgentEvent(
                    "result-order-run",
                    4,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="result-order-finish",
                ),
            ),
        )
        path = self.folder / "correct_result_order_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--tool-result-before", "approve:send"
        )

        self.assertEqual(code, 0)
        self.assertIn("Findings: 0", stdout)
        self.assertNotIn("tool-result-before-tool", stdout)
        self.assertEqual(stderr, "")

    def test_failed_prerequisite_result_still_counts_as_recorded(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        trace = Trace(
            "result-order-run",
            (
                AgentEvent(
                    "result-order-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "approve"},
                    event_id="approve-call",
                    correlation_id="approve-id",
                ),
                AgentEvent(
                    "result-order-run",
                    1,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "failed"},
                    event_id="approve-result",
                    correlation_id="approve-id",
                ),
                AgentEvent(
                    "result-order-run",
                    2,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "send"},
                    event_id="send-call",
                    correlation_id="send-id",
                ),
                AgentEvent(
                    "result-order-run",
                    3,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "ok"},
                    event_id="send-result",
                    correlation_id="send-id",
                ),
                AgentEvent(
                    "result-order-run",
                    4,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="result-order-finish",
                ),
            ),
        )
        path = self.folder / "failed_prerequisite_result_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--tool-result-before", "approve:send"
        )

        self.assertEqual(code, 0)
        self.assertIn("failed-tool-result", stdout)
        self.assertNotIn("tool-result-before-tool", stdout)
        self.assertEqual(stderr, "")

    def test_repeated_tool_result_before_flags_create_separate_invariants(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        trace = Trace(
            "result-order-run",
            (
                AgentEvent(
                    "result-order-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "approve"},
                    event_id="approve-call",
                    correlation_id="approve-id",
                ),
                AgentEvent(
                    "result-order-run",
                    1,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "send"},
                    event_id="send-call",
                    correlation_id="send-id",
                ),
                AgentEvent(
                    "result-order-run",
                    2,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "ok"},
                    event_id="send-result",
                    correlation_id="send-id",
                ),
                AgentEvent(
                    "result-order-run",
                    3,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "authorize"},
                    event_id="authorize-call",
                    correlation_id="authorize-id",
                ),
                AgentEvent(
                    "result-order-run",
                    4,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "delete"},
                    event_id="delete-call",
                    correlation_id="delete-id",
                ),
                AgentEvent(
                    "result-order-run",
                    5,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "ok"},
                    event_id="delete-result",
                    correlation_id="delete-id",
                ),
                AgentEvent(
                    "result-order-run",
                    6,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "ok"},
                    event_id="approve-result",
                    correlation_id="approve-id",
                ),
                AgentEvent(
                    "result-order-run",
                    7,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    {"status": "ok"},
                    event_id="authorize-result",
                    correlation_id="authorize-id",
                ),
                AgentEvent(
                    "result-order-run",
                    8,
                    EventKind.RUN_FINISHED,
                    timestamp,
                    event_id="result-order-finish",
                ),
            ),
        )
        path = self.folder / "multiple_result_order_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze",
            str(path),
            "--tool-result-before",
            "approve:send",
            "--tool-result-before",
            "authorize:delete",
        )

        self.assertEqual(code, 0)
        self.assertEqual(stdout.count("rule: tool-result-before-tool v1"), 2)
        self.assertEqual(stderr, "")

    def test_malformed_or_identical_tool_result_before_specs_are_generic(self) -> None:
        path = self.folder / "trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")
        invalid_specs = (
            (":send:private-value", "must use TOOL_A:TOOL_B", "private-value"),
            (
                "private-tool:private-tool",
                "invalid --tool-result-before configuration",
                "private-tool",
            ),
        )
        for specification, expected_error, private_text in invalid_specs:
            with self.subTest(specification=specification):
                code, stdout, stderr = self.run_cli(
                    "analyze", str(path), "--tool-result-before", specification
                )

                self.assertEqual(code, 64)
                self.assertEqual(stdout, "")
                self.assertIn(expected_error, stderr)
                self.assertNotIn(private_text, stderr)

    def test_analyze_checks_required_tool_argument_names(self) -> None:
        event = AgentEvent(
            "argument-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"limit": 3, "query_text": "private query"}},
            event_id="argument-call",
        )
        path = self.folder / "argument_trace.json"
        path.write_text(trace_to_json(Trace("argument-run", (event,))), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--require-argument", "search:query"
        )

        self.assertEqual(code, 0)
        self.assertIn("required-tool-arguments", stdout)
        self.assertIn("[REDACTED]:event:0", stdout)
        self.assertNotIn("argument-call", stdout)
        self.assertNotIn("private query", stdout)
        self.assertEqual(stderr, "")

    def test_invalid_required_argument_option_returns_error(self) -> None:
        path = self.folder / "trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--require-argument", "missing-separator"
        )

        self.assertEqual(code, 64)
        self.assertEqual(stdout, "")
        self.assertIn("TOOL:ARG", stderr)

    def test_analyze_checks_tool_argument_type_without_printing_value(self) -> None:
        event = AgentEvent(
            "argument-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"query": "private query text"}},
            event_id="typed-argument-call",
        )
        path = self.folder / "typed_argument_trace.json"
        path.write_text(trace_to_json(Trace("argument-run", (event,))), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--argument-type", "search:query:integer"
        )

        self.assertEqual(code, 0)
        self.assertIn("tool-argument-types", stdout)
        self.assertIn("[REDACTED]:event:0", stdout)
        self.assertNotIn("typed-argument-call", stdout)
        self.assertNotIn("private query text", stdout)
        self.assertEqual(stderr, "")

    def test_invalid_argument_type_option_returns_error(self) -> None:
        path = self.folder / "trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze", str(path), "--argument-type", "search:query:invalid"
        )

        self.assertEqual(code, 64)
        self.assertEqual(stdout, "")
        self.assertIn("JSON types", stderr)

    def test_argument_value_finding_does_not_print_actual_or_allowed_values(self) -> None:
        actual_value = "private-actual-value"
        allowed_values = ("private-allowed-value", "another-private-option")
        event = AgentEvent(
            "argument-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"mode": actual_value}},
            event_id="value-argument-call",
        )
        path = self.folder / "value_argument_trace.json"
        path.write_text(trace_to_json(Trace("argument-run", (event,))), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze",
            str(path),
            "--argument-value",
            f"search:mode:{allowed_values[0]}",
            "--argument-value",
            f"search:mode:{allowed_values[1]}",
        )

        self.assertEqual(code, 0)
        self.assertIn("Findings: 1", stdout)
        self.assertIn("[REDACTED]:event:0", stdout)
        self.assertNotIn("value-argument-call", stdout)
        self.assertNotIn(actual_value, stdout)
        for allowed_value in allowed_values:
            self.assertNotIn(allowed_value, stdout)
        self.assertEqual(stderr, "")

    def test_argument_value_accepts_allowlist_alternatives_empty_and_colons(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        alternatives = (
            ("region:east", ("region:west", "region:east"), "search:mode:region:east"),
            ("", ("",), "search:mode:"),
        )
        for index, (actual_value, allowed_values, final_specification) in enumerate(alternatives):
            with self.subTest(actual_value=actual_value):
                event = AgentEvent(
                    "argument-run",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "search", "arguments": {"mode": actual_value}},
                    event_id=f"value-argument-call-{index}",
                )
                path = self.folder / f"accepted_value_trace_{index}.json"
                path.write_text(trace_to_json(Trace("argument-run", (event,))), encoding="utf-8")
                args: list[str] = ["analyze", str(path)]
                for allowed_value in allowed_values[:-1]:
                    args.extend(("--argument-value", f"search:mode:{allowed_value}"))
                args.extend(("--argument-value", final_specification))

                code, stdout, stderr = self.run_cli(*args)

                self.assertEqual(code, 0)
                self.assertIn("Findings: 0", stdout)
                self.assertEqual(stderr, "")

    def test_invalid_argument_value_option_is_generic_and_does_not_echo_value(self) -> None:
        path = self.folder / "trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")
        hidden_value = "allowed-value-must-not-be-echoed"

        code, stdout, stderr = self.run_cli(
            "analyze",
            str(path),
            "--argument-value",
            f":mode:{hidden_value}",
        )

        self.assertEqual(code, 64)
        self.assertEqual(stdout, "")
        self.assertIn("--argument-value must use TOOL:ARG:VALUE", stderr)
        self.assertNotIn(hidden_value, stderr)

    def test_argument_range_finding_does_not_print_actual_or_bound_values(self) -> None:
        actual_value = 98765.4321
        lower_bound = "123.456"
        upper_bound = "789.012"
        event = AgentEvent(
            "range-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"score": actual_value}},
            event_id="range-call",
        )
        path = self.folder / "range_trace.json"
        path.write_text(trace_to_json(Trace("range-run", (event,))), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze",
            str(path),
            "--argument-range",
            f"search:score:{lower_bound}:{upper_bound}",
        )

        self.assertEqual(code, 0)
        self.assertIn("Findings: 1", stdout)
        self.assertIn("[REDACTED]:event:0", stdout)
        self.assertNotIn("range-call", stdout)
        for private_value in (str(actual_value), lower_bound, upper_bound):
            self.assertNotIn(private_value, stdout)
        self.assertEqual(stderr, "")

    def test_argument_range_accepts_open_bounds_and_duplicate_identical_ranges(self) -> None:
        event = AgentEvent(
            "range-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {
                "name": "search",
                "arguments": {"score": 0.95, "attempts": 1, "page": 10},
            },
            event_id="open-range-call",
        )
        path = self.folder / "open_range_trace.json"
        path.write_text(trace_to_json(Trace("range-run", (event,))), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze",
            str(path),
            "--argument-range",
            "search:score::0.95",
            "--argument-range",
            "search:attempts:1:",
            "--argument-range",
            "search:page:1:10",
            "--argument-range",
            "search:score::0.95",
        )

        self.assertEqual(code, 0)
        self.assertIn("Findings: 0", stdout)
        self.assertEqual(stderr, "")

    def test_argument_range_preserves_large_integer_bounds(self) -> None:
        value = 9007199254740993
        event = AgentEvent(
            "range-run",
            0,
            EventKind.TOOL_CALL,
            datetime(2026, 12, 13, tzinfo=timezone.utc),
            {"name": "search", "arguments": {"count": value}},
            event_id="large-integer-range-call",
        )
        path = self.folder / "large_integer_range.json"
        path.write_text(trace_to_json(Trace("range-run", (event,))), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze",
            str(path),
            "--argument-range",
            f"search:count:{value}:{value}",
        )

        self.assertEqual(code, 0)
        self.assertIn("Findings: 0", stdout)
        self.assertEqual(stderr, "")

    def test_invalid_argument_ranges_are_generic_and_do_not_echo_bounds(self) -> None:
        path = self.folder / "trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")
        invalid_specs = (
            ("search:score:1", "TOOL:ARG:MIN:MAX"),
            ("search:score:low:10", "finite numeric bounds"),
            ("search:score:nan:10", "finite numeric bounds"),
            ("search:score:Infinity:10", "finite numeric bounds"),
            ("search:score:1e9999:10", "finite numeric bounds"),
            ("search:score::", "finite numeric bounds"),
            ("search:score:9:1", "invalid --argument-range configuration"),
        )
        for specification, expected_error in invalid_specs:
            with self.subTest(specification=specification):
                code, stdout, stderr = self.run_cli(
                    "analyze", str(path), "--argument-range", specification
                )

                self.assertEqual(code, 64)
                self.assertEqual(stdout, "")
                self.assertIn(expected_error, stderr)
                self.assertNotIn(specification, stderr)

    def test_conflicting_argument_ranges_are_rejected_without_echoing_bounds(self) -> None:
        path = self.folder / "trace.json"
        path.write_text(trace_to_json(make_trace()), encoding="utf-8")

        code, stdout, stderr = self.run_cli(
            "analyze",
            str(path),
            "--argument-range",
            "search:score:101.25:202.5",
            "--argument-range",
            "search:score:303.75:404.125",
        )

        self.assertEqual(code, 64)
        self.assertEqual(stdout, "")
        self.assertIn("conflicting --argument-range values", stderr)
        self.assertNotIn("101.25", stderr)
        self.assertNotIn("404.125", stderr)


if __name__ == "__main__":
    unittest.main()
