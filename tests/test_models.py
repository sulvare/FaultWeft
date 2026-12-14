from datetime import datetime, timezone
import json
import unittest
from unittest.mock import patch

from faultweft import (
    MAX_EVENT_PAYLOAD_BYTES,
    MAX_EVENT_PAYLOAD_DEPTH,
    MAX_TRACE_EVENTS,
    MAX_TRACE_PAYLOAD_BYTES,
    AgentEvent,
    EventKind,
    Trace,
)


def make_event(
    step: int,
    *,
    run_id: str = "run-1",
    payload: dict[str, object] | None = None,
) -> AgentEvent:
    return AgentEvent(
        run_id=run_id,
        step_index=step,
        kind=EventKind.AGENT_MESSAGE,
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        payload={"text": "hello"} if payload is None else payload,
    )


class ModelTests(unittest.TestCase):
    def test_trace_limits_are_public(self) -> None:
        self.assertEqual(MAX_TRACE_EVENTS, 10_000)
        self.assertEqual(MAX_TRACE_PAYLOAD_BYTES, 10 * 1024 * 1024)

    def test_valid_trace_accepts_increasing_steps(self) -> None:
        trace = Trace(run_id="run-1", events=(make_event(0), make_event(1)))

        self.assertEqual(len(trace.events), 2)

    def test_event_rejects_naive_timestamp(self) -> None:
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            AgentEvent(
                run_id="run-1",
                step_index=0,
                kind=EventKind.AGENT_MESSAGE,
                timestamp=datetime(2026, 1, 1),
            )

    def test_trace_rejects_duplicate_step_indices(self) -> None:
        with self.assertRaisesRegex(ValueError, "strictly increasing"):
            Trace(run_id="run-1", events=(make_event(0), make_event(0)))

    def test_trace_rejects_events_from_another_run(self) -> None:
        with self.assertRaisesRegex(ValueError, "belong to the trace"):
            Trace(run_id="run-1", events=(make_event(0), make_event(1, run_id="run-2")))

    def test_event_rejects_invalid_field_types(self) -> None:
        valid = {
            "run_id": "run-1",
            "step_index": 0,
            "kind": EventKind.AGENT_MESSAGE,
            "timestamp": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "payload": {},
        }
        invalid_fields = (
            ("run_id", 7, "run_id must be a non-empty string"),
            ("step_index", True, "step_index must be a non-negative integer"),
            ("kind", "agent_message", "kind must be an EventKind"),
            ("timestamp", "2026-01-01T00:00:00Z", "timestamp must be a datetime"),
            ("payload", [], "payload must be an object"),
        )
        for field_name, value, message in invalid_fields:
            with self.subTest(field=field_name), self.assertRaisesRegex(ValueError, message):
                AgentEvent(**{**valid, field_name: value})

    def test_event_copies_nested_payload_when_created(self) -> None:
        source_payload = {"nested": {"values": ["original"]}}
        event = AgentEvent(
            run_id="run-1",
            step_index=0,
            kind=EventKind.AGENT_MESSAGE,
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
            payload=source_payload,
        )

        source_payload["nested"]["values"].append("changed later")

        self.assertEqual(event.payload, {"nested": {"values": ["original"]}})

    def test_event_payload_containers_are_read_only_recursively(self) -> None:
        event = AgentEvent(
            run_id="run-1",
            step_index=0,
            kind=EventKind.AGENT_MESSAGE,
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
            payload={"nested": {"values": [1]}},
        )

        payload = event.payload
        with self.assertRaisesRegex(TypeError, "read-only"):
            event.payload["new"] = "value"
        with self.assertRaisesRegex(TypeError, "read-only"):
            payload.update({"new": "value"})
        values = payload["nested"]["values"]
        with self.assertRaisesRegex(TypeError, "read-only"):
            values[0] = 2
        with self.assertRaisesRegex(TypeError, "read-only"):
            values += [2]
        with self.assertRaisesRegex(TypeError, "read-only"):
            payload |= {"new": "value"}

        self.assertEqual(event.payload, {"nested": {"values": [1]}})

    def test_event_rejects_recursive_or_non_json_payload_values(self) -> None:
        recursive_payload: dict[str, object] = {}
        recursive_payload["self"] = recursive_payload
        invalid_payloads = (recursive_payload, {"value": object()})

        for payload in invalid_payloads:
            with self.subTest(payload_type=type(payload).__name__), self.assertRaises(ValueError):
                AgentEvent(
                    run_id="run-1",
                    step_index=0,
                    kind=EventKind.AGENT_MESSAGE,
                    timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    payload=payload,
                )

    def test_event_enforces_payload_byte_limit(self) -> None:
        timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        largest_text = "x" * (MAX_EVENT_PAYLOAD_BYTES - 11)
        event = AgentEvent(
            run_id="run-1",
            step_index=0,
            kind=EventKind.AGENT_MESSAGE,
            timestamp=timestamp,
            payload={"text": largest_text},
        )

        self.assertEqual(
            len(json.dumps(event.payload, separators=(",", ":")).encode("utf-8")),
            MAX_EVENT_PAYLOAD_BYTES,
        )
        with self.assertRaisesRegex(ValueError, "byte limit"):
            AgentEvent(
                run_id="run-1",
                step_index=0,
                kind=EventKind.AGENT_MESSAGE,
                timestamp=timestamp,
                payload={"text": largest_text + "x"},
            )

    def test_event_enforces_payload_nesting_limit(self) -> None:
        timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        maximum_depth_payload: dict[str, object] = {}
        current = maximum_depth_payload
        for _ in range(MAX_EVENT_PAYLOAD_DEPTH - 1):
            child: dict[str, object] = {}
            current["nested"] = child
            current = child

        AgentEvent(
            run_id="run-1",
            step_index=0,
            kind=EventKind.AGENT_MESSAGE,
            timestamp=timestamp,
            payload=maximum_depth_payload,
        )

        child = {}
        current["nested"] = child
        with self.assertRaisesRegex(ValueError, "nesting limit"):
            AgentEvent(
                run_id="run-1",
                step_index=0,
                kind=EventKind.AGENT_MESSAGE,
                timestamp=timestamp,
                payload=maximum_depth_payload,
            )

    def test_trace_rejects_invalid_run_id_and_events(self) -> None:
        with self.assertRaisesRegex(ValueError, "run_id must be a non-empty string"):
            Trace(run_id=7, events=(make_event(0),))
        with self.assertRaisesRegex(ValueError, "collection of AgentEvent"):
            Trace(run_id="run-1", events=None)
        with self.assertRaisesRegex(ValueError, "only AgentEvent"):
            Trace(run_id="run-1", events=("not an event",))

    def test_trace_copies_event_iterable_to_a_tuple(self) -> None:
        original_events = [make_event(0)]
        trace = Trace(run_id="run-1", events=original_events)

        original_events.append(make_event(1))

        self.assertIsInstance(trace.events, tuple)
        self.assertEqual(len(trace.events), 1)

    def test_trace_copies_metadata_and_blocks_normal_mutation(self) -> None:
        source_metadata = {"source": {"labels": ["local"]}}
        trace = Trace(run_id="run-1", events=(make_event(0),), metadata=source_metadata)
        source_metadata["source"]["labels"].append("changed")

        self.assertEqual(trace.metadata, {"source": {"labels": ["local"]}})
        with self.assertRaisesRegex(TypeError, "read-only"):
            trace.metadata["new"] = "value"

    def test_trace_requires_aware_creation_time_and_json_metadata(self) -> None:
        with self.assertRaisesRegex(ValueError, "created_at must be timezone-aware"):
            Trace(
                run_id="run-1",
                events=(make_event(0),),
                created_at=datetime(2026, 1, 1),
            )
        with self.assertRaisesRegex(ValueError, "JSON-compatible"):
            Trace(
                run_id="run-1",
                events=(make_event(0),),
                metadata={"invalid": object()},
            )

    def test_trace_enforces_event_count_limit(self) -> None:
        with patch("faultweft.models.MAX_TRACE_EVENTS", 1):
            with self.assertRaisesRegex(ValueError, "1-event limit"):
                Trace(run_id="run-1", events=(make_event(0), make_event(1)))

    def test_trace_stops_reading_event_iterable_when_limit_is_exceeded(self) -> None:
        consumed: list[int] = []

        def events():
            for step in range(5):
                consumed.append(step)
                yield make_event(step)

        with patch("faultweft.models.MAX_TRACE_EVENTS", 1):
            with self.assertRaisesRegex(ValueError, "1-event limit"):
                Trace(run_id="run-1", events=events())

        self.assertEqual(consumed, [0, 1])

    def test_trace_enforces_aggregate_payload_budget_including_metadata(self) -> None:
        events = (make_event(0, payload={}), make_event(1, payload={}))
        with patch("faultweft.models.MAX_TRACE_PAYLOAD_BYTES", 5):
            with self.assertRaisesRegex(ValueError, "trace payload data exceeds"):
                Trace(run_id="run-1", events=events, metadata={})

        with patch("faultweft.models.MAX_TRACE_PAYLOAD_BYTES", 6):
            trace = Trace(run_id="run-1", events=events, metadata={})

        self.assertEqual(len(trace.events), 2)


if __name__ == "__main__":
    unittest.main()
