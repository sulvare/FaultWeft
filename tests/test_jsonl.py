from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from faultweft import AgentEvent, EventKind, Trace, redact_trace
from faultweft.ingest.jsonl import (
    TraceFileError,
    read_trace_jsonl_file,
    trace_from_jsonl,
    trace_to_jsonl,
)
from faultweft.serialization import TraceFormatError


def make_trace(event_count: int = 1) -> Trace:
    events = tuple(
        AgentEvent(
            run_id="run-1",
            step_index=index,
            kind=EventKind.TOOL_CALL,
            timestamp=datetime(2026, 1, 1, 12, index, tzinfo=timezone.utc),
            payload={"tool": "lookup", "text": "Пример"},
        )
        for index in range(event_count)
    )
    return Trace(run_id="run-1", events=events)


class JsonlTests(unittest.TestCase):
    def test_round_trip_has_header_and_event_records(self) -> None:
        trace = make_trace(event_count=2)
        encoded = trace_to_jsonl(trace)

        self.assertTrue(encoded.endswith("\n"))
        self.assertEqual(len(encoded.splitlines()), 3)
        self.assertEqual(trace_from_jsonl(encoded), redact_trace(trace))

    def test_v1_jsonl_is_read_and_assigns_event_id(self) -> None:
        encoded = (
            '{"record_type":"trace","schema_version":1,"run_id":"legacy-run"}\n'
            '{"record_type":"event","run_id":"legacy-run","step_index":0,'
            '"kind":"agent_message","timestamp":"2026-01-01T00:00:00+00:00",'
            '"payload":{}}\n'
        )

        trace = trace_from_jsonl(encoded)

        self.assertTrue(trace.events[0].event_id)
        self.assertIsNone(trace.events[0].correlation_id)

    def test_v1_jsonl_migration_preserves_ids_when_written_as_v3(self) -> None:
        encoded_v1 = (
            '{"record_type":"trace","schema_version":1,"run_id":"legacy-run"}\n'
            '{"record_type":"event","run_id":"legacy-run","step_index":0,'
            '"kind":"agent_message","timestamp":"2026-01-01T00:00:00+00:00",'
            '"payload":{"text":"legacy"}}\n'
        )

        first_read = trace_from_jsonl(encoded_v1)
        second_read = trace_from_jsonl(encoded_v1)
        first_event = first_read.events[0]
        second_event = second_read.events[0]
        encoded_v3 = trace_to_jsonl(first_read).splitlines()
        v3_header = json.loads(encoded_v3[0])
        v3_event = json.loads(encoded_v3[1])

        self.assertEqual(first_event.event_id, second_event.event_id)
        self.assertIsNone(first_event.correlation_id)
        self.assertEqual(v3_header["schema_version"], 3)
        self.assertTrue(v3_header["trace_id"])
        self.assertTrue(v3_header["created_at"])
        self.assertEqual(v3_header["metadata"], {})
        self.assertEqual(v3_event["event_id"], "[REDACTED]:event:0")
        self.assertIsNone(v3_event["correlation_id"])

    def test_v3_jsonl_round_trip_preserves_trace_fields(self) -> None:
        trace = Trace(
            run_id="run-1",
            events=make_trace().events,
            trace_id="trace-1",
            created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            metadata={"source": "test"},
        )

        encoded = trace_to_jsonl(trace)
        header = json.loads(encoded.splitlines()[0])
        decoded = trace_from_jsonl(encoded)

        self.assertEqual(header["trace_id"], "[REDACTED]:trace")
        self.assertEqual(header["metadata"], {"source": "test"})
        self.assertEqual(decoded, redact_trace(trace))

    def test_v2_jsonl_migration_preserves_event_ids_and_adds_trace_fields(self) -> None:
        source_trace = make_trace()
        v3_lines = trace_to_jsonl(source_trace).splitlines()
        legacy_header = json.loads(v3_lines[0])
        for field in ("trace_id", "created_at", "metadata"):
            legacy_header.pop(field)
        legacy_header["schema_version"] = 2
        legacy_text = "\n".join([json.dumps(legacy_header), v3_lines[1]]) + "\n"

        first = trace_from_jsonl(legacy_text)
        second = trace_from_jsonl(legacy_text)
        migrated_header = json.loads(trace_to_jsonl(first).splitlines()[0])
        migrated_event = json.loads(trace_to_jsonl(first).splitlines()[1])

        self.assertEqual(first.trace_id, second.trace_id)
        self.assertEqual(first.events[0].event_id, "[REDACTED]:event:0")
        self.assertEqual(first.events[0].correlation_id, source_trace.events[0].correlation_id)
        self.assertEqual(first.created_at, first.events[0].timestamp)
        self.assertEqual(migrated_header["schema_version"], 3)
        self.assertEqual(migrated_event["event_id"], "[REDACTED]:event:0")

    def test_duplicate_event_ids_report_the_record_line(self) -> None:
        lines = trace_to_jsonl(make_trace(event_count=2)).splitlines()
        first = json.loads(lines[1])
        second = json.loads(lines[2])
        second["event_id"] = first["event_id"]
        lines[2] = json.dumps(second)

        with self.assertRaisesRegex(TraceFormatError, "line 3.*event_id must be unique"):
            trace_from_jsonl("\n".join(lines) + "\n")

    def test_malformed_json_reports_physical_line(self) -> None:
        with self.assertRaisesRegex(TraceFormatError, "line 2"):
            trace_from_jsonl('{"record_type":"trace","schema_version":1,"run_id":"run-1"}\n{')

    def test_blank_record_is_rejected(self) -> None:
        with self.assertRaisesRegex(TraceFormatError, "line 2 is blank"):
            trace_from_jsonl('{"record_type":"trace","schema_version":1,"run_id":"run-1"}\n\n')

    def test_unknown_schema_version_is_rejected(self) -> None:
        data = json.loads(trace_to_jsonl(make_trace()).splitlines()[0])
        data["schema_version"] = 99

        with patch(
            "faultweft.serialization.SUPPORTED_SCHEMA_VERSIONS",
            frozenset({1, 2, 3}),
        ):
            with self.assertRaisesRegex(
                TraceFormatError,
                "supported versions are 1, 2, 3",
            ):
                trace_from_jsonl(json.dumps(data) + "\n")

    def test_non_increasing_steps_report_event_line(self) -> None:
        lines = trace_to_jsonl(make_trace(event_count=2)).splitlines()
        second_event = json.loads(lines[2])
        second_event["step_index"] = 0
        lines[2] = json.dumps(second_event)

        with self.assertRaisesRegex(TraceFormatError, "line 3.*strictly increasing"):
            trace_from_jsonl("\n".join(lines) + "\n")

    def test_file_reader_loads_valid_trace(self) -> None:
        trace = make_trace()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "trace.jsonl"
            path.write_text(trace_to_jsonl(trace), encoding="utf-8")

            self.assertEqual(read_trace_jsonl_file(path), redact_trace(trace))

    def test_file_reader_enforces_size_limit(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "large.jsonl"
            path.write_bytes(b"x" * 12)

            with self.assertRaisesRegex(TraceFileError, "11-byte limit"):
                read_trace_jsonl_file(path, max_bytes=12 - 1)

    def test_file_reader_rejects_invalid_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "invalid.jsonl"
            path.write_bytes(b"\xff")

            with self.assertRaisesRegex(TraceFormatError, "UTF-8"):
                read_trace_jsonl_file(path)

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
