"""Synthetic checks that redaction happens before persisted output."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from faultweft import (
    AgentEvent,
    EventKind,
    Trace,
    TraceSession,
    ToolArgumentValuesInvariant,
    analyze_trace,
    preview_regression_test,
    write_trace_file,
)
from faultweft.ingest.files import read_trace_file
from faultweft.regression_files import write_regression_test_preview
from faultweft.serialization import trace_to_json


def _trace() -> Trace:
    event = AgentEvent(
        run_id="privacy-synthetic-run",
        step_index=0,
        kind=EventKind.TOOL_CALL,
        timestamp=datetime(2026, 12, 16, tzinfo=timezone.utc),
        source="api_key=synthetic-source-value",
        status="token=synthetic-status-value",
        payload={
            "message": "request had password: synthetic-message-value",
            "nested": [{"authorization": "Bearer synthetic-bearer-value"}],
            "attempt": 2,
            "enabled": True,
            "optional": None,
        },
    )
    return Trace(
        run_id="privacy-synthetic-run",
        events=(event,),
        metadata={"note": "client_secret=synthetic-metadata-value"},
    )


class PrivacyPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.folder = Path(self.temp_dir.name)

    def test_json_and_jsonl_files_are_scrubbed_before_write(self) -> None:
        trace = _trace()
        secrets = (
            "synthetic-source-value",
            "synthetic-status-value",
            "synthetic-message-value",
            "synthetic-bearer-value",
            "synthetic-metadata-value",
        )

        for suffix in (".json", ".jsonl"):
            with self.subTest(format=suffix):
                path = self.folder / f"written{suffix}"
                write_trace_file(trace, path)
                stored = path.read_text(encoding="utf-8")
                for secret in secrets:
                    self.assertNotIn(secret, stored)
                self.assertIn("[REDACTED]", stored)
                loaded = read_trace_file(path)
                self.assertEqual(loaded.events[0].payload["attempt"], 2)
                self.assertIs(loaded.events[0].payload["enabled"], True)
                self.assertIsNone(loaded.events[0].payload["optional"])

    def test_trace_session_partial_and_final_files_are_scrubbed(self) -> None:
        output = self.folder / "session.jsonl"
        session = TraceSession(
            "session-synthetic-run",
            output,
            metadata={"token": "synthetic-session-metadata"},
        )
        partial = session.partial_path
        session.record(
            EventKind.AGENT_MESSAGE,
            {"text": "token=synthetic-partial-value"},
            source="password=synthetic-partial-source",
        )

        partial_text = partial.read_text(encoding="utf-8")
        self.assertNotIn("synthetic-session-metadata", partial_text)
        self.assertNotIn("synthetic-partial-value", partial_text)
        self.assertNotIn("synthetic-partial-source", partial_text)
        self.assertIn("[REDACTED]", partial_text)

        session.finish()
        final_text = output.read_text(encoding="utf-8")
        self.assertNotIn("synthetic-partial-value", final_text)
        self.assertNotIn("synthetic-session-metadata", final_text)
        self.assertFalse(partial.exists())

    def test_regression_preview_and_saved_template_are_scrubbed(self) -> None:
        event = AgentEvent(
            run_id="preview-synthetic-run",
            step_index=0,
            kind=EventKind.TOOL_CALL,
            timestamp=datetime(2026, 12, 16, tzinfo=timezone.utc),
            payload={"name": "search", "arguments": {"mode": "unsafe"}},
        )
        trace = Trace("preview-synthetic-run", (event,))
        invariant = ToolArgumentValuesInvariant(
            invariant_id="privacy-preview",
            tool_name="search",
            allowed_values={"mode": frozenset({"token=synthetic-template-secret"})},
        )
        finding = next(
            finding
            for finding in analyze_trace(trace, invariants=(invariant,))
            if finding.rule_id == "tool-argument-values"
        )

        preview = preview_regression_test(trace, finding, invariant)
        destination = self.folder / "test_generated_preview.py"
        write_regression_test_preview(
            preview,
            destination,
            allowed_root=self.folder,
        )

        self.assertNotIn("synthetic-template-secret", preview.source)
        self.assertNotIn("synthetic-template-secret", destination.read_text(encoding="utf-8"))
        compile(destination.read_text(encoding="utf-8"), str(destination), "exec")

    def test_input_trace_keeps_raw_values_in_memory(self) -> None:
        trace = _trace()

        cleaned = trace_to_json(trace)

        self.assertIn("synthetic-message-value", trace.events[0].payload["message"])
        self.assertNotIn("synthetic-message-value", cleaned)


if __name__ == "__main__":
    unittest.main()
