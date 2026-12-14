from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from faultweft import AgentEvent, EventKind, Trace, trace_to_json
from faultweft.cli import main


_TIMESTAMP = datetime(2026, 12, 14, tzinfo=timezone.utc)


class ResultStatusBeforeToolCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.folder = Path(self.temp_dir.name)

    def _event(
        self,
        step: int,
        kind: EventKind,
        *,
        name: str | None = None,
        status: str | None = None,
        correlation_id: str | None = None,
    ) -> AgentEvent:
        payload: dict[str, object] = {}
        if name is not None:
            payload["name"] = name
        if status is not None:
            payload["status"] = status
        if kind == EventKind.TOOL_RESULT:
            payload["private_result_text"] = "do-not-print-this-payload"
        return AgentEvent(
            run_id="status-before-run",
            step_index=step,
            kind=kind,
            timestamp=_TIMESTAMP,
            payload=payload,
            event_id=f"status-before-event-{step}",
            correlation_id=correlation_id,
        )

    def _trace_file(self, *, result_status: str | None) -> Path:
        events = [
            self._event(
                0,
                EventKind.TOOL_CALL,
                name="fetch",
                correlation_id="fetch-call-1",
            ),
            self._event(
                1,
                EventKind.TOOL_RESULT,
                status=result_status,
                correlation_id="fetch-call-1",
            ),
            self._event(2, EventKind.TOOL_CALL, name="search"),
            self._event(3, EventKind.RUN_FINISHED),
        ]
        trace = Trace(run_id="status-before-run", events=tuple(events))
        path = self.folder / "status_before_trace.json"
        path.write_text(trace_to_json(trace), encoding="utf-8")
        return path

    def _run_cli(self, *args: str) -> tuple[int, str, str]:
        stdout = StringIO()
        stderr = StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_analyze_accepts_matching_status_case_insensitively(self) -> None:
        trace_path = self._trace_file(result_status="  SuCcEsS  ")

        code, stdout, stderr = self._run_cli(
            "analyze",
            str(trace_path),
            "--tool-result-status-before",
            "fetch:success:search",
        )

        self.assertEqual(code, 0)
        self.assertIn("Findings: 0", stdout)
        self.assertNotIn("tool-result-status-before-tool", stdout)
        self.assertEqual(stderr, "")

    def test_analyze_reports_mismatched_or_missing_status_without_disclosing_it(self) -> None:
        for status in ("private-actual-status", None):
            with self.subTest(status=status):
                trace_path = self._trace_file(result_status=status)

                code, stdout, stderr = self._run_cli(
                    "analyze",
                    str(trace_path),
                    "--tool-result-status-before",
                    "fetch:success:search",
                )

                self.assertEqual(code, 0)
                self.assertIn("tool-result-status-before-tool", stdout)
                self.assertNotIn("private-actual-status", stdout + stderr)
                self.assertNotIn("do-not-print-this-payload", stdout + stderr)
                self.assertEqual(stderr, "")

    def test_analyze_accepts_repeated_status_rules(self) -> None:
        events = (
            self._event(0, EventKind.TOOL_CALL, name="fetch", correlation_id="fetch-1"),
            self._event(1, EventKind.TOOL_RESULT, status="ok", correlation_id="fetch-1"),
            self._event(2, EventKind.TOOL_CALL, name="search"),
            self._event(3, EventKind.TOOL_CALL, name="approve", correlation_id="approve-1"),
            self._event(4, EventKind.TOOL_RESULT, status="accepted", correlation_id="approve-1"),
            self._event(5, EventKind.TOOL_CALL, name="send"),
            self._event(6, EventKind.RUN_FINISHED),
        )
        path = self.folder / "repeated_status_rules.json"
        path.write_text(
            trace_to_json(Trace(run_id="status-before-run", events=events)),
            encoding="utf-8",
        )

        code, stdout, stderr = self._run_cli(
            "analyze",
            str(path),
            "--tool-result-status-before",
            "fetch:ok:search",
            "--tool-result-status-before",
            "approve:accepted:send",
        )

        self.assertEqual(code, 0)
        self.assertIn("Findings: 0", stdout)
        self.assertEqual(stderr, "")

    def test_malformed_status_rule_is_generic_and_does_not_echo_input(self) -> None:
        trace_path = self._trace_file(result_status="success")
        private_specification = "private-tool:private-status:dependent:extra"

        code, stdout, stderr = self._run_cli(
            "analyze",
            str(trace_path),
            "--tool-result-status-before",
            private_specification,
        )

        self.assertNotEqual(code, 0)
        self.assertIn("--tool-result-status-before must use TOOL_A:STATUS:TOOL_B", stderr)
        self.assertNotIn("private-tool", stdout + stderr)
        self.assertNotIn("private-status", stdout + stderr)

    def test_preview_includes_only_configured_status_and_does_not_execute_source(self) -> None:
        trace_path = self._trace_file(result_status="private-actual-status")
        before = set(self.folder.iterdir())

        with patch(
            "builtins.exec",
            side_effect=AssertionError("preview source must not execute"),
        ):
            code, stdout, stderr = self._run_cli(
                "preview-test",
                str(trace_path),
                "--tool-result-status-before",
                "fetch:success:search",
            )

        self.assertEqual(code, 0)
        self.assertIn("ToolResultStatusBeforeToolInvariant", stdout)
        self.assertIn("expected_status='success'", stdout)
        self.assertIn("tool-result-status-before-tool", stdout)
        self.assertNotIn("private-actual-status", stdout + stderr)
        self.assertNotIn("do-not-print-this-payload", stdout + stderr)
        self.assertEqual(stderr, "")
        self.assertEqual(set(self.folder.iterdir()), before)

    def test_preview_rejects_malformed_status_rule_without_echoing_input(self) -> None:
        trace_path = self._trace_file(result_status="private-actual-status")
        private_specification = "private-tool:private-status:dependent:extra"

        code, stdout, stderr = self._run_cli(
            "preview-test",
            str(trace_path),
            "--tool-result-status-before",
            private_specification,
        )

        self.assertNotEqual(code, 0)
        self.assertIn("invalid preview configuration", stderr)
        self.assertNotIn("private-tool", stdout + stderr)
        self.assertNotIn("private-status", stdout + stderr)
        self.assertNotIn("private-actual-status", stdout + stderr)


if __name__ == "__main__":
    unittest.main()
