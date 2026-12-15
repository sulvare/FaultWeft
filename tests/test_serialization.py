from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from faultweft import (
    MAX_EVENT_PAYLOAD_BYTES,
    MAX_EVENT_PAYLOAD_DEPTH,
    AgentEvent,
    EventKind,
    Trace,
    redact_trace,
)
from faultweft.serialization import (
    SCHEMA_VERSION,
    SUPPORTED_SCHEMA_VERSIONS,
    TraceFormatError,
    trace_from_dict,
    trace_from_json,
    trace_to_dict,
    trace_to_json,
)


def make_trace() -> Trace:
    event = AgentEvent(
        run_id="run-1",
        step_index=0,
        kind=EventKind.AGENT_MESSAGE,
        timestamp=datetime(2026, 1, 1, 12, 30, tzinfo=timezone(timedelta(hours=3))),
        payload={"text": "Привет", "metadata": {"attempt": 1}},
        event_id="event-1",
        correlation_id="group-1",
    )
    return Trace(
        run_id="run-1",
        events=(event,),
        trace_id="trace-1",
        created_at=datetime(2026, 1, 1, 9, 30, tzinfo=timezone.utc),
        metadata={"source": "unit-test"},
    )


def legacy_data(trace: Trace, version: int) -> dict[str, object]:
    data = trace_to_dict(trace)
    data["schema_version"] = version
    if version < 3:
        for field in ("trace_id", "created_at", "metadata"):
            data.pop(field)
    for event in data["events"]:
        for field in ("trace_id", "source", "parent_event_id", "duration_ms", "status"):
            event.pop(field)
        if version == 1:
            event.pop("event_id")
            event.pop("correlation_id")
    return data


class SerializationTests(unittest.TestCase):
    def test_json_round_trip_preserves_timezone_and_unicode(self) -> None:
        trace = make_trace()
        encoded = trace_to_json(trace)
        decoded = trace_from_json(encoded)

        self.assertEqual(decoded, redact_trace(trace))
        self.assertIn("Привет", encoded)
        self.assertIn("+03:00", encoded)
        self.assertNotIn("run-1", encoded)
        self.assertNotIn("trace-1", encoded)
        self.assertNotIn("event-1", encoded)
        self.assertNotIn("group-1", encoded)

    def test_serialized_format_has_schema_version(self) -> None:
        self.assertEqual(trace_to_dict(make_trace())["schema_version"], SCHEMA_VERSION)

    def test_schema_1_0_includes_trace_and_event_fields(self) -> None:
        event = AgentEvent(
            run_id="run-1",
            step_index=0,
            kind=EventKind.MODEL_REQUEST,
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
            payload={"model": "demo"},
            source="test-adapter",
            duration_ms=2.5,
            status="started",
        )
        trace = Trace(run_id="run-1", events=(event,), trace_id="trace-1")

        data = trace.to_dict()
        decoded = Trace.from_dict(data)

        self.assertEqual(data["schema_version"], "1.0")
        self.assertEqual(data["events"][0]["trace_id"], "[REDACTED]:trace")
        self.assertEqual(data["events"][0]["source"], "test-adapter")
        self.assertEqual(data["events"][0]["duration_ms"], 2.5)
        self.assertEqual(data["events"][0]["status"], "started")
        self.assertEqual(decoded.events[0].trace_id, decoded.trace_id)
        self.assertEqual(decoded.events[0].source, "test-adapter")

    def test_parent_event_id_must_point_to_an_earlier_event(self) -> None:
        first = make_trace().events[0]
        second = AgentEvent(
            run_id=first.run_id,
            step_index=1,
            kind=EventKind.TOOL_RESULT,
            timestamp=first.timestamp,
            payload={},
            parent_event_id="missing-event",
        )

        with self.assertRaisesRegex(ValueError, "earlier event"):
            Trace(run_id=first.run_id, events=(first, second), trace_id=first.trace_id)

    def test_duration_ms_rejects_boolean_negative_and_non_finite_values(self) -> None:
        base = make_trace().events[0]
        for duration in (True, -1, float("inf")):
            with self.subTest(duration=duration), self.assertRaisesRegex(ValueError, "duration_ms"):
                AgentEvent(
                    run_id=base.run_id,
                    step_index=0,
                    kind=base.kind,
                    timestamp=base.timestamp,
                    duration_ms=duration,
                )

    def test_json_serializers_redact_sensitive_fields_before_output(self) -> None:
        trace = Trace(
            run_id="customer-run",
            events=(
                AgentEvent(
                    run_id="customer-run",
                    step_index=0,
                    kind=EventKind.AGENT_MESSAGE,
                    timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    payload={
                        "request": {"Authorization": "Bearer secret-value"},
                        "message": "token=visible-text",
                    },
                    event_id="customer-event",
                    correlation_id="customer-correlation",
                ),
            ),
            trace_id="customer-trace",
            metadata={"password": "metadata-secret"},
        )

        output = trace_to_json(trace)
        serialized = trace_to_dict(trace)

        for private_value in (
            "Bearer secret-value",
            "metadata-secret",
            "customer-run",
            "customer-trace",
            "customer-event",
            "customer-correlation",
        ):
            self.assertNotIn(private_value, output)
        self.assertEqual(
            serialized["events"][0]["payload"]["request"]["Authorization"],
            "[REDACTED]",
        )
        self.assertEqual(serialized["metadata"]["password"], "[REDACTED]")
        self.assertEqual(serialized["events"][0]["payload"]["message"], "token=visible-text")
        self.assertEqual(trace.events[0].payload["request"]["Authorization"], "Bearer secret-value")

    def test_supported_schema_versions_are_explicit(self) -> None:
        self.assertEqual(SUPPORTED_SCHEMA_VERSIONS, frozenset({1, 2, 3, "1.0"}))

    def test_unknown_schema_version_is_rejected(self) -> None:
        data = trace_to_dict(make_trace())
        data["schema_version"] = 99

        with patch(
            "faultweft.serialization.SUPPORTED_SCHEMA_VERSIONS",
            frozenset({1, 2, 3, 4}),
        ):
            with self.assertRaisesRegex(
                TraceFormatError,
                "unsupported schema_version 99; supported versions are 1, 2, 3, 4",
            ):
                trace_from_dict(data)

    def test_unknown_field_is_rejected(self) -> None:
        data = trace_to_dict(make_trace())
        data["unexpected"] = True

        with self.assertRaisesRegex(TraceFormatError, "unknown field"):
            trace_from_dict(data)

    def test_v1_json_is_read_and_upgraded_on_write(self) -> None:
        data = {
            "schema_version": 1,
            "run_id": "legacy-run",
            "events": [
                {
                    "run_id": "legacy-run",
                    "step_index": 0,
                    "kind": "agent_message",
                    "timestamp": "2026-01-01T12:30:00+00:00",
                    "payload": {"text": "legacy"},
                }
            ],
        }

        trace = trace_from_dict(data)
        repeated_trace = trace_from_dict(data)

        self.assertTrue(trace.events[0].event_id)
        self.assertEqual(trace.events[0].event_id, repeated_trace.events[0].event_id)
        self.assertIsNone(trace.events[0].correlation_id)
        self.assertEqual(trace.trace_id, repeated_trace.trace_id)
        self.assertEqual(trace.created_at, repeated_trace.created_at)
        self.assertEqual(trace.metadata, {})
        self.assertEqual(trace_to_dict(trace)["schema_version"], SCHEMA_VERSION)

    def test_v2_json_is_read_and_upgraded_with_stable_trace_metadata(self) -> None:
        data = legacy_data(make_trace(), 2)

        first = trace_from_dict(data)
        second = trace_from_dict(data)

        self.assertEqual(first.trace_id, second.trace_id)
        self.assertEqual(first.created_at, make_trace().events[0].timestamp)
        self.assertEqual(first.metadata, {})
        self.assertEqual(trace_to_dict(first)["schema_version"], SCHEMA_VERSION)

    def test_legacy_trace_ids_distinguish_different_traces_with_reused_run_id(self) -> None:
        first_data = legacy_data(make_trace(), 2)

        second_data = {
            **first_data,
            "events": [dict(first_data["events"][0])],
        }
        second_data["events"][0]["payload"] = {"text": "different"}

        self.assertNotEqual(
            trace_from_dict(first_data).trace_id,
            trace_from_dict(second_data).trace_id,
        )

    def test_event_and_correlation_ids_round_trip(self) -> None:
        decoded = trace_from_json(trace_to_json(make_trace()))

        self.assertEqual(decoded.events[0].event_id, "[REDACTED]:event:0")
        self.assertEqual(decoded.events[0].correlation_id, "[REDACTED]:correlation:1")
        self.assertEqual(decoded.trace_id, "[REDACTED]:trace")
        self.assertEqual(decoded.created_at, make_trace().created_at)
        self.assertEqual(decoded.metadata, {"source": "unit-test"})

    def test_version_two_requires_event_id_fields(self) -> None:
        data = legacy_data(make_trace(), 2)
        del data["events"][0]["event_id"]

        with self.assertRaisesRegex(TraceFormatError, "missing required field 'event_id'"):
            trace_from_dict(data)

    def test_v3_requires_trace_metadata_fields(self) -> None:
        data = trace_to_dict(make_trace())
        del data["metadata"]

        with self.assertRaisesRegex(TraceFormatError, "missing required field 'metadata'"):
            trace_from_dict(data)

    def test_v3_rejects_invalid_trace_metadata_and_creation_time(self) -> None:
        invalid_metadata = legacy_data(make_trace(), 3)
        invalid_metadata["metadata"] = {"unsupported": object()}
        with self.assertRaisesRegex(TraceFormatError, "JSON-compatible"):
            trace_from_dict(invalid_metadata)

        invalid_time = legacy_data(make_trace(), 3)
        invalid_time["created_at"] = "2026-01-01T09:30:00"
        with self.assertRaisesRegex(TraceFormatError, "must include a timezone"):
            trace_from_dict(invalid_time)

    def test_duplicate_event_ids_in_input_are_rejected(self) -> None:
        data = trace_to_dict(make_trace())
        second = dict(data["events"][0])
        second["step_index"] = 1
        data["events"].append(second)

        with self.assertRaisesRegex(TraceFormatError, "event_id must be unique"):
            trace_from_dict(data)

    def test_invalid_correlation_id_is_rejected(self) -> None:
        data = trace_to_dict(make_trace())
        data["events"][0]["correlation_id"] = " "

        with self.assertRaisesRegex(TraceFormatError, "correlation_id"):
            trace_from_dict(data)

    def test_duplicate_event_ids_are_rejected(self) -> None:
        first = make_trace().events[0]
        second = AgentEvent(
            run_id="run-1",
            step_index=1,
            kind=EventKind.AGENT_MESSAGE,
            timestamp=first.timestamp,
            event_id=first.event_id,
        )

        with self.assertRaisesRegex(ValueError, "event_id values must be unique"):
            Trace(run_id="run-1", events=(first, second), trace_id=first.trace_id)

    def test_duplicate_json_keys_are_rejected(self) -> None:
        with self.assertRaisesRegex(TraceFormatError, "duplicate key"):
            trace_from_json('{"schema_version":1,"schema_version":1}')

    def test_invalid_json_has_line_and_column(self) -> None:
        with self.assertRaisesRegex(TraceFormatError, "line 1, column"):
            trace_from_json('{"schema_version":')

    def test_timezone_is_required(self) -> None:
        data = trace_to_dict(make_trace())
        data["events"][0]["timestamp"] = "2026-01-01T12:30:00"

        with self.assertRaisesRegex(TraceFormatError, "must include a timezone"):
            trace_from_dict(data)

    def test_boolean_is_not_accepted_as_step_index(self) -> None:
        data = trace_to_dict(make_trace())
        data["events"][0]["step_index"] = True

        with self.assertRaisesRegex(TraceFormatError, "non-negative integer"):
            trace_from_dict(data)

    def test_nonstandard_json_numbers_are_rejected(self) -> None:
        with self.assertRaisesRegex(TraceFormatError, "non-standard number"):
            trace_from_json('{"value":NaN}')

    def test_circular_payload_is_rejected(self) -> None:
        payload = {}
        payload["self"] = payload

        with self.assertRaisesRegex(ValueError, "recursive containers"):
            AgentEvent(
                run_id="run-1",
                step_index=0,
                kind=EventKind.AGENT_MESSAGE,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                payload=payload,
            )

    def test_payload_must_be_json_compatible(self) -> None:
        data = trace_to_dict(make_trace())
        data["events"][0]["payload"]["bad"] = object()

        with self.assertRaisesRegex(TraceFormatError, "JSON-compatible"):
            trace_from_dict(data)

    def test_serialization_returns_detached_mutable_json_data(self) -> None:
        trace = make_trace()
        data = trace_to_dict(trace)
        data["events"][0]["payload"]["text"] = "changed copy"

        self.assertEqual(trace.events[0].payload["text"], "Привет")

    def test_trace_reader_enforces_payload_limits(self) -> None:
        oversized_data = trace_to_dict(make_trace())
        oversized_data["events"][0]["payload"]["text"] = "x" * (MAX_EVENT_PAYLOAD_BYTES + 1)
        with self.assertRaisesRegex(TraceFormatError, "byte limit"):
            trace_from_dict(oversized_data)

        deep_data = trace_to_dict(make_trace())
        nested: dict[str, object] = {}
        current = nested
        for _ in range(MAX_EVENT_PAYLOAD_DEPTH):
            child: dict[str, object] = {}
            current["nested"] = child
            current = child
        deep_data["events"][0]["payload"]["deep"] = nested

        with self.assertRaisesRegex(TraceFormatError, "nesting limit"):
            trace_from_dict(deep_data)


if __name__ == "__main__":
    unittest.main()
