from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from types import MappingProxyType
import unittest
from unittest.mock import patch

import faultweft
from faultweft import (
    AgentEvent,
    EventKind,
    Trace,
    TraceFormatError,
    TraceRecorder,
    TraceSession,
    trace_to_jsonl,
)
from faultweft.ingest.files import read_trace_file
from faultweft.ingest._file_reader import TraceFileError
from faultweft.ingest.jsonl import trace_from_jsonl


class TraceRecorderTests(unittest.TestCase):
    def test_recorder_enforces_event_count_before_appending(self) -> None:
        recorder = TraceRecorder("sdk-run")
        with patch("faultweft.sdk.MAX_TRACE_EVENTS", 1):
            recorder.record(EventKind.AGENT_MESSAGE)
            with self.assertRaisesRegex(TraceFormatError, "1-event limit"):
                recorder.record(EventKind.AGENT_MESSAGE)

        self.assertEqual(len(recorder.snapshot().events), 1)

    def test_recorder_enforces_aggregate_payload_budget_before_appending(self) -> None:
        recorder = TraceRecorder("sdk-run")
        with patch("faultweft.sdk.MAX_TRACE_PAYLOAD_BYTES", 5):
            recorder.record(EventKind.AGENT_MESSAGE)
            with self.assertRaisesRegex(TraceFormatError, "trace payload data exceeds"):
                recorder.record(EventKind.AGENT_MESSAGE)

        self.assertEqual(len(recorder.snapshot().events), 1)

    def test_trace_identity_and_metadata_are_stable_across_snapshots(self) -> None:
        source_metadata = {"labels": ["local"]}
        recorder = TraceRecorder(
            "sdk-run",
            trace_id="trace-sdk",
            metadata=source_metadata,
        )
        source_metadata["labels"].append("changed")
        recorder.record(EventKind.AGENT_MESSAGE)

        first = recorder.snapshot()
        second = recorder.snapshot()

        self.assertEqual(first.trace_id, "trace-sdk")
        self.assertEqual(second.trace_id, first.trace_id)
        self.assertEqual(second.created_at, first.created_at)
        self.assertEqual(second.metadata, {"labels": ["local"]})

    def test_recorder_rejects_invalid_metadata(self) -> None:
        with self.assertRaisesRegex(TraceFormatError, "JSON-compatible"):
            TraceRecorder("sdk-run", metadata={"bad": object()})

    def test_empty_snapshot_is_rejected(self) -> None:
        recorder = TraceRecorder("sdk-run")

        with self.assertRaisesRegex(ValueError, "empty trace"):
            recorder.snapshot()

    def test_record_preserves_kind_payload_and_correlation_id(self) -> None:
        timestamp = datetime(2026, 12, 14, tzinfo=timezone.utc)
        recorder = TraceRecorder("sdk-run", clock=lambda: timestamp)

        event = recorder.record(
            EventKind.TOOL_CALL,
            {"name": "search", "arguments": {"query": "synthetic"}},
            correlation_id="call-1",
        )

        self.assertEqual(event.kind, EventKind.TOOL_CALL)
        self.assertEqual(event.payload["name"], "search")
        self.assertEqual(event.correlation_id, "call-1")
        self.assertEqual(recorder.snapshot().events, (event,))

    def test_steps_and_timestamps_follow_record_order(self) -> None:
        start = datetime(2026, 12, 14, tzinfo=timezone.utc)
        timestamps = iter((start, start + timedelta(seconds=1), start + timedelta(seconds=2)))
        recorder = TraceRecorder("sdk-run", clock=lambda: next(timestamps))

        recorder.record(EventKind.AGENT_MESSAGE, {"text": "start"})
        recorder.record(EventKind.TOOL_CALL, {"name": "search"})
        trace = recorder.finish({"status": "done"})

        self.assertEqual([event.step_index for event in trace.events], [0, 1, 2])
        self.assertEqual(
            [event.timestamp for event in trace.events],
            [
                start,
                start + timedelta(seconds=1),
                start + timedelta(seconds=2),
            ],
        )

    def test_original_returned_event_and_snapshot_mutations_do_not_change_recorder(self) -> None:
        source_payload = {"nested": {"values": ["original"]}}
        recorder = TraceRecorder("sdk-run")
        returned_event = recorder.record(EventKind.AGENT_MESSAGE, source_payload)
        source_payload["nested"]["values"].append("source mutation")
        with self.assertRaisesRegex(TypeError, "read-only"):
            returned_event.payload["nested"]["values"].append("returned event mutation")

        first_snapshot = recorder.snapshot()
        with self.assertRaisesRegex(TypeError, "read-only"):
            first_snapshot.events[0].payload["nested"]["values"].append("snapshot mutation")
        second_snapshot = recorder.snapshot()

        self.assertEqual(
            second_snapshot.events[0].payload,
            {"nested": {"values": ["original"]}},
        )

    def test_invalid_payloads_are_rejected_without_appending(self) -> None:
        recorder = TraceRecorder("sdk-run")
        circular: dict[str, object] = {}
        circular["self"] = circular
        invalid_payloads = (
            {"bad": object()},
            {"bad": float("nan")},
            circular,
        )

        for payload in invalid_payloads:
            with self.subTest(payload_type=type(payload).__name__):
                with self.assertRaises(TraceFormatError):
                    recorder.record(EventKind.AGENT_MESSAGE, payload)

        event = recorder.record(EventKind.AGENT_MESSAGE, {"text": "still first"})
        self.assertEqual(event.step_index, 0)
        self.assertEqual(len(recorder.snapshot().events), 1)

    def test_mapping_payloads_are_copied_to_json_objects(self) -> None:
        recorder = TraceRecorder("sdk-run")
        source_payload = {"nested": {"values": [1]}}
        event = recorder.record(
            EventKind.AGENT_MESSAGE,
            MappingProxyType(source_payload),
        )
        source_payload["nested"]["values"].append(2)

        self.assertEqual(event.payload, {"nested": {"values": [1]}})

    def test_non_mapping_payload_is_rejected(self) -> None:
        recorder = TraceRecorder("sdk-run")
        with self.assertRaisesRegex(TypeError, "payload must be a mapping"):
            recorder.record(EventKind.AGENT_MESSAGE, [("text", "not a mapping")])  # type: ignore[arg-type]
        event = recorder.record(EventKind.AGENT_MESSAGE)
        self.assertEqual(event.payload, {})
        self.assertEqual(event.step_index, 0)

    def test_record_rejects_run_finished_without_appending(self) -> None:
        recorder = TraceRecorder("sdk-run")
        with self.assertRaisesRegex(ValueError, "use finish"):
            recorder.record(EventKind.RUN_FINISHED)

        event = recorder.record(EventKind.AGENT_MESSAGE)
        self.assertEqual(event.step_index, 0)

    def test_finish_adds_run_finished_and_returns_detached_trace(self) -> None:
        payload = {"result": {"items": [1]}}
        recorder = TraceRecorder("sdk-run")
        recorder.record(EventKind.AGENT_MESSAGE, {"text": "working"})

        finished = recorder.finish(payload)
        payload["result"]["items"].append(2)
        with self.assertRaisesRegex(TypeError, "read-only"):
            finished.events[-1].payload["result"]["items"].append(3)

        later_snapshot = recorder.snapshot()
        self.assertEqual(later_snapshot.events[-1].kind, EventKind.RUN_FINISHED)
        self.assertEqual(later_snapshot.events[-1].payload, {"result": {"items": [1]}})
        self.assertEqual(later_snapshot.events[-1].step_index, 1)

    def test_finish_payload_validation_failure_leaves_recorder_open(self) -> None:
        recorder = TraceRecorder("sdk-run")

        with self.assertRaises(TraceFormatError):
            recorder.finish({"bad": float("inf")})

        event = recorder.record(EventKind.AGENT_MESSAGE)
        self.assertEqual(event.step_index, 0)
        self.assertEqual(recorder.finish().events[-1].step_index, 1)

    def test_duplicate_finish_and_post_finish_record_raise_runtime_error(self) -> None:
        recorder = TraceRecorder("sdk-run")
        recorder.finish()

        with self.assertRaisesRegex(RuntimeError, "already been finished"):
            recorder.finish()
        with self.assertRaisesRegex(RuntimeError, "after finish"):
            recorder.record(EventKind.AGENT_MESSAGE)

    def test_clock_failure_does_not_append_or_finish_trace(self) -> None:
        timestamps = iter(
            (
                datetime(2026, 12, 14, tzinfo=timezone.utc),
                None,
                datetime(2026, 12, 14, 0, 0, 1, tzinfo=timezone.utc),
            )
        )
        recorder = TraceRecorder("sdk-run", clock=lambda: next(timestamps))  # type: ignore[arg-type]
        first = recorder.record(EventKind.AGENT_MESSAGE)

        with self.assertRaisesRegex(ValueError, "timestamp must be a datetime"):
            recorder.finish()

        self.assertEqual(recorder.snapshot().events, (first,))
        finished = recorder.finish()
        self.assertEqual(finished.events[-1].step_index, 1)

    def test_public_package_exports_recorder_and_core_types(self) -> None:
        self.assertIs(faultweft.TraceRecorder, TraceRecorder)
        self.assertIsInstance(TraceRecorder("export-run"), TraceRecorder)
        self.assertIs(faultweft.TraceSession, TraceSession)
        self.assertIs(AgentEvent.__name__, "AgentEvent")
        self.assertIs(Trace.__name__, "Trace")


class TraceSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.folder = Path(self.temp_dir.name)

    def test_session_records_one_run_and_publishes_sanitized_jsonl_on_finish(self) -> None:
        path = self.folder / "managed.jsonl"
        session = TraceSession(
            "private-run-id",
            path,
            trace_id="private-trace-id",
            metadata={"password": "do-not-save", "purpose": "synthetic"},
            clock=lambda: datetime(2026, 12, 14, tzinfo=timezone.utc),
        )

        self.assertFalse(path.exists())
        partial_paths = list(self.folder.glob(".*.partial"))
        self.assertEqual(len(partial_paths), 1)
        self.assertEqual(session.partial_path, partial_paths[0])
        partial = trace_from_jsonl(partial_paths[0].read_text(encoding="utf-8"))
        self.assertEqual([event.kind for event in partial.events], [EventKind.RUN_STARTED])

        call = session.record(
            EventKind.TOOL_CALL,
            {"name": "search", "api_key": "do-not-save"},
            correlation_id="private-correlation-id",
            source="synthetic-agent",
            status="started",
        )
        session.record(
            EventKind.TOOL_RESULT,
            {"result": "synthetic"},
            correlation_id="private-correlation-id",
            parent_event_id=call.event_id,
            duration_ms=12.5,
            status="ok",
        )

        trace = session.finish({"status": "done"})
        content = path.read_text(encoding="utf-8")
        loaded = read_trace_file(path)

        self.assertTrue(session.finished)
        self.assertEqual(
            [event.kind for event in loaded.events],
            [
                EventKind.RUN_STARTED,
                EventKind.TOOL_CALL,
                EventKind.TOOL_RESULT,
                EventKind.RUN_FINISHED,
            ],
        )
        self.assertEqual(content, trace_to_jsonl(trace))
        self.assertEqual(loaded.events[2].parent_event_id, loaded.events[1].event_id)
        self.assertEqual(loaded.events[1].correlation_id, loaded.events[2].correlation_id)
        self.assertEqual(loaded.events[1].source, "synthetic-agent")
        self.assertEqual(loaded.events[1].status, "started")
        self.assertEqual(loaded.events[2].duration_ms, 12.5)
        self.assertNotIn("private-run-id", content)
        self.assertNotIn("private-trace-id", content)
        self.assertNotIn("private-correlation-id", content)
        self.assertNotIn("do-not-save", content)
        self.assertFalse(session.partial_path.exists())
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_session_context_manager_finishes_failed_run_without_exception_text(self) -> None:
        path = self.folder / "failed.jsonl"

        with self.assertRaisesRegex(ValueError, "private exception text"):
            with TraceSession("failed-run", path) as session:
                session.record(EventKind.AGENT_MESSAGE, {"text": "synthetic"})
                raise ValueError("private exception text")

        trace = read_trace_file(path)
        self.assertEqual(trace.events[-1].kind, EventKind.RUN_FINISHED)
        self.assertEqual(trace.events[-1].payload, {"status": "failed"})
        self.assertNotIn("private exception text", path.read_text(encoding="utf-8"))

    def test_session_refuses_existing_output_and_non_jsonl_path(self) -> None:
        path = self.folder / "existing.jsonl"
        path.write_text("keep", encoding="utf-8")

        with self.assertRaisesRegex(OSError, "already exists"):
            TraceSession("sdk-run", path)
        with self.assertRaisesRegex(OSError, "extension must be .jsonl"):
            TraceSession("sdk-run", self.folder / "trace.json")

        self.assertEqual(path.read_text(encoding="utf-8"), "keep")
        self.assertEqual(list(self.folder.iterdir()), [path])

    def test_publish_failure_keeps_partial_and_poisoned_session(self) -> None:
        path = self.folder / "publish-failure.jsonl"
        session = TraceSession("publish-failure", path)
        partial_path = next(self.folder.glob(".*.partial"))
        session.record(EventKind.AGENT_MESSAGE, {"text": "synthetic"})

        with patch(
            "faultweft.ingest.files.write_new_file_chunks",
            side_effect=TraceFileError("simulated publish failure"),
        ):
            with self.assertRaisesRegex(TraceFileError, "simulated publish failure"):
                session.finish()

        self.assertFalse(path.exists())
        self.assertEqual(session.partial_path, partial_path)
        self.assertTrue(session.partial_path.exists())
        with self.assertRaisesRegex(RuntimeError, "session failed"):
            session.record(EventKind.AGENT_MESSAGE)

    def test_parent_event_must_belong_to_the_current_run(self) -> None:
        session = TraceSession("parent-run", self.folder / "parent.jsonl")
        with self.assertRaisesRegex(TraceFormatError, "earlier event"):
            session.record(EventKind.TOOL_RESULT, parent_event_id="missing-event")

        trace = session.finish()
        self.assertEqual(len(trace.events), 2)
        self.assertEqual(trace.events[-1].kind, EventKind.RUN_FINISHED)


if __name__ == "__main__":
    unittest.main()
