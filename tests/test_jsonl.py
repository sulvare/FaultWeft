from datetime import datetime, timezone
import json
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from faultweft import MAX_EVENT_PAYLOAD_BYTES, AgentEvent, EventKind, Trace, redact_trace
from faultweft.ingest.jsonl import (
    TraceFileError,
    TraceJsonlError,
    iter_trace_jsonl_lines,
    read_trace_jsonl_file,
    trace_from_jsonl,
    trace_from_jsonl_lines,
    trace_to_jsonl,
    write_trace_jsonl,
)


def make_trace(event_count: int = 1) -> Trace:
    events = tuple(
        AgentEvent(
            run_id="run-1",
            step_index=index,
            kind=EventKind.TOOL_CALL,
            timestamp=datetime(2026, 1, 1, 12, index, tzinfo=timezone.utc),
            payload={"tool": "lookup", "text": "Пример"},
            event_id=f"event-{index}",
            source="unit-test",
            parent_event_id=f"event-{index - 1}" if index else None,
            duration_ms=index * 1.5,
            status="ok",
        )
        for index in range(event_count)
    )
    return Trace(
        run_id="run-1",
        events=events,
        trace_id="trace-1",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        metadata={"source": "test"},
    )


def legacy_jsonl(version: int) -> str:
    header = {"record_type": "trace", "schema_version": version, "run_id": "legacy-run"}
    if version == 3:
        header.update(
            {
                "trace_id": "legacy-trace",
                "created_at": "2026-01-01T00:00:00+00:00",
                "metadata": {"source": "legacy"},
            }
        )
    event = {
        "record_type": "event",
        "run_id": "legacy-run",
        "step_index": 0,
        "kind": "agent_message",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "payload": {"text": "legacy"},
    }
    if version >= 2:
        event.update({"event_id": "legacy-event", "correlation_id": None})
    return json.dumps(header) + "\n" + json.dumps(event) + "\n"


class JsonlTests(unittest.TestCase):
    def test_writer_emits_one_schema_1_0_record_per_event(self) -> None:
        trace = make_trace(event_count=2)
        encoded = trace_to_jsonl(trace)
        records = [json.loads(line) for line in encoded.splitlines()]

        self.assertTrue(encoded.endswith("\n"))
        self.assertEqual(len(records), len(trace.events))
        self.assertEqual([record["schema_version"] for record in records], ["1.0", "1.0"])
        self.assertIn("metadata", records[0])
        self.assertNotIn("metadata", records[1])
        self.assertNotIn("parent_event_id", records[0])
        self.assertEqual(records[1]["parent_event_id"], "[REDACTED]:event:0")
        self.assertEqual(trace_from_jsonl(encoded), redact_trace(trace))

    def test_line_iterator_yields_each_record_before_consuming_all_events(self) -> None:
        trace = make_trace(event_count=3)
        lines = iter_trace_jsonl_lines(trace)

        first = json.loads(next(lines))

        self.assertEqual(first["step_index"], 0)
        self.assertEqual(json.loads(next(lines))["step_index"], 1)

    def test_text_stream_writer_matches_string_writer(self) -> None:
        trace = make_trace(event_count=2)
        stream = StringIO()

        byte_count = write_trace_jsonl(trace, stream)

        self.assertEqual(stream.getvalue(), trace_to_jsonl(trace))
        self.assertEqual(byte_count, len(stream.getvalue().encode("utf-8")))
        self.assertEqual(
            trace_from_jsonl_lines(iter(stream.getvalue().splitlines(keepends=True))),
            redact_trace(trace),
        )

    def test_v1_jsonl_is_read_and_assigns_stable_event_id(self) -> None:
        first = trace_from_jsonl(legacy_jsonl(1))
        second = trace_from_jsonl(legacy_jsonl(1))

        self.assertTrue(first.events[0].event_id)
        self.assertEqual(first.events[0].event_id, second.events[0].event_id)
        self.assertIsNone(first.events[0].correlation_id)

    def test_v2_jsonl_migration_preserves_event_id(self) -> None:
        trace = trace_from_jsonl(legacy_jsonl(2))
        record = json.loads(trace_to_jsonl(trace))

        self.assertEqual(trace.events[0].event_id, "legacy-event")
        self.assertEqual(record["schema_version"], "1.0")
        self.assertTrue(trace.trace_id)

    def test_v3_jsonl_round_trip_preserves_trace_fields(self) -> None:
        trace = trace_from_jsonl(legacy_jsonl(3))

        self.assertEqual(trace.trace_id, "legacy-trace")
        self.assertEqual(trace.metadata, {"source": "legacy"})
        self.assertEqual(trace.created_at, datetime(2026, 1, 1, tzinfo=timezone.utc))

    def test_duplicate_event_ids_report_line_field_and_byte_offset(self) -> None:
        lines = trace_to_jsonl(make_trace(event_count=2)).splitlines()
        second = json.loads(lines[1])
        second["event_id"] = json.loads(lines[0])["event_id"]
        lines[1] = json.dumps(second)

        with self.assertRaises(TraceJsonlError) as context:
            trace_from_jsonl("\n".join(lines) + "\n")

        self.assertEqual(context.exception.line_number, 2)
        self.assertGreater(context.exception.byte_offset, 0)
        self.assertEqual(context.exception.code, "duplicate_event_id")
        self.assertEqual(context.exception.field, "event_id")

    def test_unknown_field_reports_its_name(self) -> None:
        record = json.loads(trace_to_jsonl(make_trace()))
        record["unexpected"] = True

        with self.assertRaises(TraceJsonlError) as context:
            trace_from_jsonl(json.dumps(record))

        self.assertEqual(context.exception.code, "unknown_field")
        self.assertEqual(context.exception.field, "unexpected")

    def test_mixed_run_ids_are_rejected_on_the_event_line(self) -> None:
        records = trace_to_jsonl(make_trace(event_count=2)).splitlines()
        second = json.loads(records[1])
        second["run_id"] = "different-run"
        records[1] = json.dumps(second)

        with self.assertRaises(TraceJsonlError) as context:
            trace_from_jsonl("\n".join(records))

        self.assertEqual(context.exception.line_number, 2)
        self.assertEqual(context.exception.field, "run_id")
        self.assertEqual(context.exception.code, "inconsistent_trace")

    def test_oversized_event_payload_reports_payload_field(self) -> None:
        record = json.loads(trace_to_jsonl(make_trace()))
        record["payload"] = {"large": "x" * (MAX_EVENT_PAYLOAD_BYTES + 1)}

        with self.assertRaises(TraceJsonlError) as context:
            trace_from_jsonl(json.dumps(record))

        self.assertEqual(context.exception.field, "payload")

    def test_malformed_json_reports_physical_line(self) -> None:
        with self.assertRaisesRegex(TraceJsonlError, "line 2 byte offset"):
            trace_from_jsonl(legacy_jsonl(1).splitlines()[0] + "\n{")

    def test_blank_record_is_rejected(self) -> None:
        with self.assertRaisesRegex(TraceJsonlError, "line 2.*blank_line"):
            trace_from_jsonl(legacy_jsonl(1).splitlines()[0] + "\n\n")

    def test_empty_and_newline_only_inputs_have_clear_errors(self) -> None:
        for text in ("", "\n\n"):
            with self.subTest(text=text), self.assertRaises(TraceJsonlError):
                trace_from_jsonl(text)

    def test_unknown_schema_version_is_rejected(self) -> None:
        with patch(
            "faultweft.serialization.SUPPORTED_SCHEMA_VERSIONS",
            frozenset({1, 2, 3}),
        ):
            with self.assertRaisesRegex(TraceJsonlError, "supported versions are 1, 2, 3"):
                trace_from_jsonl('{"schema_version":99}\n')

    def test_non_increasing_steps_report_event_line(self) -> None:
        lines = trace_to_jsonl(make_trace(event_count=2)).splitlines()
        second_event = json.loads(lines[1])
        second_event["step_index"] = 0
        lines[1] = json.dumps(second_event)

        with self.assertRaisesRegex(TraceJsonlError, "line 2.*strictly increasing"):
            trace_from_jsonl("\n".join(lines) + "\n")

    def test_incomplete_final_line_without_newline_is_accepted_if_valid(self) -> None:
        encoded = trace_to_jsonl(make_trace()).rstrip("\n")

        self.assertEqual(trace_from_jsonl(encoded), redact_trace(make_trace()))

    def test_event_cannot_reference_itself_as_an_earlier_parent(self) -> None:
        record = json.loads(trace_to_jsonl(make_trace()).splitlines()[0])
        record["parent_event_id"] = record["event_id"]

        with self.assertRaises(TraceJsonlError) as context:
            trace_from_jsonl(json.dumps(record))

        self.assertEqual(context.exception.code, "invalid_parent_event_id")

    def test_arbitrary_line_stream_obeys_byte_limit_before_json_decode(self) -> None:
        with self.assertRaises(TraceJsonlError) as context:
            trace_from_jsonl_lines(["{" + " " * 100], max_bytes=16)

        self.assertEqual(context.exception.code, "input_too_large")
        self.assertEqual(context.exception.line_number, 1)

    def test_jsonl_parser_rejects_event_over_limit_before_accumulating(self) -> None:
        encoded = trace_to_jsonl(make_trace(event_count=2))
        with (
            patch("faultweft.ingest.jsonl.MAX_TRACE_EVENTS", 1),
            self.assertRaises(TraceJsonlError) as context,
        ):
            trace_from_jsonl(encoded)

        self.assertEqual(context.exception.code, "too_many_events")
        self.assertEqual(context.exception.line_number, 2)

    def test_file_reader_loads_valid_trace_incrementally(self) -> None:
        trace = make_trace(event_count=2)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "trace.jsonl"
            path.write_text(trace_to_jsonl(trace), encoding="utf-8")

            self.assertEqual(read_trace_jsonl_file(path), redact_trace(trace))

    def test_file_reader_enforces_size_limit(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "large.jsonl"
            path.write_bytes(b"x" * 12)

            with self.assertRaisesRegex(TraceFileError, "11-byte limit"):
                read_trace_jsonl_file(path, max_bytes=11)

    def test_file_reader_rejects_invalid_utf8_with_location(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "invalid.jsonl"
            path.write_bytes(legacy_jsonl(1).splitlines()[0].encode("utf-8") + b"\n\xff")

            with self.assertRaises(TraceJsonlError) as context:
                read_trace_jsonl_file(path)

            self.assertEqual(context.exception.line_number, 2)
            self.assertEqual(context.exception.code, "invalid_utf8")

    def test_file_reader_does_not_echo_path_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "missing-secret-name.jsonl"

            with self.assertRaises(TraceFileError) as context:
                read_trace_jsonl_file(path)

            self.assertNotIn("missing-secret-name", str(context.exception))

    def test_max_bytes_must_be_positive_integer(self) -> None:
        with self.assertRaisesRegex(ValueError, "positive integer"):
            read_trace_jsonl_file("unused.jsonl", max_bytes=0)


if __name__ == "__main__":
    unittest.main()
