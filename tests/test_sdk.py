from datetime import datetime, timedelta, timezone
from types import MappingProxyType
import unittest
from unittest.mock import patch

import faultweft
from faultweft import AgentEvent, EventKind, Trace, TraceFormatError, TraceRecorder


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
        self.assertIs(AgentEvent.__name__, "AgentEvent")
        self.assertIs(Trace.__name__, "Trace")


if __name__ == "__main__":
    unittest.main()
