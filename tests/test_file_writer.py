from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from threading import Barrier
import tempfile
import unittest
from unittest.mock import patch

from faultweft import (
    DEFAULT_MAX_TRACE_BYTES,
    MAX_TRACE_EVENTS,
    AgentEvent,
    EventKind,
    RedactionPolicy,
    Trace,
    redact_trace,
    write_trace_file,
)
from faultweft.ingest._file_reader import TraceFileError
from faultweft.ingest.files import read_trace_file
from faultweft.ingest.jsonl import trace_to_jsonl


def make_trace(safe_value: str = "kept") -> Trace:
    return Trace(
        run_id="writer-run",
        events=(
            AgentEvent(
                run_id="writer-run",
                step_index=0,
                kind=EventKind.TOOL_CALL,
                timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
                payload={"api_key": "do-not-save", "safe": safe_value},
            ),
        ),
    )


def make_max_event_trace() -> Trace:
    events = tuple(
        AgentEvent(
            run_id="max-run",
            step_index=index,
            kind=EventKind.TOOL_CALL,
            timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
            payload={"index": index},
            event_id=f"event-{index}",
            source="synthetic-" + "x" * 640,
            parent_event_id=f"event-{index - 1}" if index else None,
        )
        for index in range(MAX_TRACE_EVENTS)
    )
    return Trace(
        run_id="max-run",
        events=events,
        trace_id="max-trace",
        created_at=datetime(2026, 12, 13, tzinfo=timezone.utc),
    )


class FileWriterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.folder = Path(self.temp_dir.name)

    def test_writes_redacted_json_and_returns_byte_count(self) -> None:
        path = self.folder / "trace.json"

        byte_count = write_trace_file(make_trace(), path)

        content = path.read_bytes()
        loaded = read_trace_file(path)
        self.assertEqual(byte_count, len(content))
        self.assertNotIn(b"do-not-save", content)
        self.assertEqual(loaded.events[0].payload["api_key"], "[REDACTED]")
        self.assertEqual(loaded.events[0].payload["safe"], "kept")
        self.assertEqual([item.name for item in self.folder.iterdir()], ["trace.json"])

    def test_writes_jsonl_with_custom_policy(self) -> None:
        path = self.folder / "trace.jsonl"
        trace = make_trace()

        write_trace_file(
            trace,
            path,
            policy=RedactionPolicy(
                sensitive_fields=frozenset({"safe"}),
                replacement="hidden",
            ),
        )

        loaded = read_trace_file(path)
        self.assertEqual(loaded.events[0].payload["safe"], "hidden")
        self.assertEqual(loaded.events[0].payload["api_key"], "do-not-save")

    def test_jsonl_writer_streams_records_and_honors_exact_size_limit(self) -> None:
        path = self.folder / "trace.jsonl"
        trace = make_trace()
        expected_content = trace_to_jsonl(trace).encode("utf-8")

        byte_count = write_trace_file(trace, path, max_bytes=len(expected_content))

        content = path.read_bytes()
        self.assertEqual(content, expected_content)
        self.assertEqual(byte_count, len(content))
        self.assertEqual(len(content.splitlines()), len(trace.events))
        self.assertIn(b'"schema_version":"1.0"', content)

    def test_jsonl_size_limit_does_not_publish_partial_output(self) -> None:
        path = self.folder / "trace.jsonl"

        with self.assertRaisesRegex(TraceFileError, "byte limit"):
            write_trace_file(make_trace(), path, max_bytes=10)

        self.assertFalse(path.exists())
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_max_event_count_jsonl_round_trip_preserves_integrity(self) -> None:
        path = self.folder / "max-trace.jsonl"
        trace = make_max_event_trace()

        byte_count = write_trace_file(trace, path)

        self.assertEqual(byte_count, path.stat().st_size)
        self.assertGreater(byte_count, 8 * 1024 * 1024)
        self.assertLessEqual(byte_count, DEFAULT_MAX_TRACE_BYTES)
        with path.open("rb") as stream:
            self.assertEqual(sum(1 for _ in stream), MAX_TRACE_EVENTS)
        self.assertEqual(read_trace_file(path), redact_trace(trace))

    def test_concurrent_writers_to_same_path_publish_one_complete_trace(self) -> None:
        path = self.folder / "shared.jsonl"
        traces = (make_trace("writer-one"), make_trace("writer-two"))
        barrier = Barrier(len(traces))

        def write_after_barrier(trace: Trace) -> tuple[str, int | str]:
            barrier.wait(timeout=10)
            try:
                return "written", write_trace_file(trace, path)
            except TraceFileError as exc:
                return "rejected", str(exc)

        with ThreadPoolExecutor(max_workers=len(traces)) as executor:
            futures = [executor.submit(write_after_barrier, trace) for trace in traces]
            outcomes = [future.result(timeout=20) for future in futures]

        self.assertCountEqual([outcome[0] for outcome in outcomes], ["written", "rejected"])
        self.assertEqual(
            [message for status, message in outcomes if status == "rejected"],
            ["output file already exists"],
        )
        self.assertIn(read_trace_file(path), [redact_trace(trace) for trace in traces])
        self.assertEqual({item.name for item in self.folder.iterdir()}, {path.name})

    def test_concurrent_writers_to_different_paths_both_publish(self) -> None:
        traces = (make_trace("writer-one"), make_trace("writer-two"))
        paths = (self.folder / "one.jsonl", self.folder / "two.jsonl")
        barrier = Barrier(len(traces))

        def write_after_barrier(trace: Trace, path: Path) -> int:
            barrier.wait(timeout=10)
            return write_trace_file(trace, path)

        with ThreadPoolExecutor(max_workers=len(traces)) as executor:
            futures = [
                executor.submit(write_after_barrier, trace, path)
                for trace, path in zip(traces, paths, strict=True)
            ]
            byte_counts = [future.result(timeout=20) for future in futures]

        self.assertEqual(byte_counts, [path.stat().st_size for path in paths])
        self.assertEqual(
            [read_trace_file(path) for path in paths],
            [redact_trace(trace) for trace in traces],
        )
        self.assertEqual(
            {path.name for path in self.folder.iterdir()},
            {path.name for path in paths},
        )

    def test_existing_file_is_not_overwritten(self) -> None:
        path = self.folder / "trace.json"
        path.write_text("keep this", encoding="utf-8")

        with self.assertRaisesRegex(TraceFileError, "already exists"):
            write_trace_file(make_trace(), path)

        self.assertEqual(path.read_text(encoding="utf-8"), "keep this")

    def test_jsonl_existing_file_is_not_overwritten(self) -> None:
        path = self.folder / "trace.jsonl"
        path.write_text("keep this", encoding="utf-8")

        with self.assertRaisesRegex(TraceFileError, "already exists"):
            write_trace_file(make_trace(), path)

        self.assertEqual(path.read_text(encoding="utf-8"), "keep this")

    def test_partial_write_does_not_publish_or_leave_a_file(self) -> None:
        path = self.folder / "trace.json"

        class PartialWriter:
            def __init__(self, descriptor: int) -> None:
                self.descriptor = descriptor

            def __enter__(self) -> "PartialWriter":
                return self

            def write(self, content: bytes) -> int:
                partial = content[: max(1, len(content) // 2)]
                os.write(self.descriptor, partial)
                return len(partial)

            def __exit__(self, *_: object) -> None:
                os.close(self.descriptor)

        with patch(
            "faultweft.ingest._atomic_writer.os.fdopen",
            side_effect=lambda descriptor, _mode: PartialWriter(descriptor),
        ):
            with self.assertRaisesRegex(TraceFileError, "cannot write trace file"):
                write_trace_file(make_trace(), path)

        self.assertFalse(path.exists())
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_publish_failure_cleans_temporary_file(self) -> None:
        path = self.folder / "trace.json"
        publish_function = "rename" if os.name == "nt" else "link"

        with patch(
            f"faultweft.ingest._atomic_writer.os.{publish_function}",
            side_effect=OSError("simulated publish failure"),
        ):
            with self.assertRaisesRegex(TraceFileError, "cannot write trace file"):
                write_trace_file(make_trace(), path)

        self.assertFalse(path.exists())
        self.assertEqual(list(self.folder.iterdir()), [])

    @unittest.skipIf(
        os.name == "nt",
        "Windows rename removes the temporary path during publication",
    )
    def test_temporary_cleanup_failure_reports_published_output(self) -> None:
        path = self.folder / "trace.json"
        original_unlink = Path.unlink
        temporary_paths: list[Path] = []

        def fail_temporary_unlink(
            candidate: Path,
            *args: object,
            **kwargs: object,
        ) -> None:
            if candidate.parent == self.folder and candidate.name.startswith(".faultweft-"):
                temporary_paths.append(candidate)
                raise OSError("simulated temporary cleanup failure")
            original_unlink(candidate, *args, **kwargs)

        with patch.object(Path, "unlink", new=fail_temporary_unlink):
            with self.assertRaises(TraceFileError) as context:
                write_trace_file(make_trace(), path)

        self.assertTrue(path.is_file())
        self.assertEqual(len(temporary_paths), 1)
        self.assertTrue(temporary_paths[0].exists())
        temporary_content = temporary_paths[0].read_bytes()
        self.assertIn(b"[REDACTED]", temporary_content)
        self.assertNotIn(b"do-not-save", temporary_content)
        error_message = str(context.exception).casefold()
        self.assertTrue(
            any(word in error_message for word in ("output", "trace")),
            error_message,
        )
        self.assertTrue(
            any(word in error_message for word in ("published", "written", "success")),
            error_message,
        )
        self.assertTrue(
            any(word in error_message for word in ("temporary", "temp")),
            error_message,
        )
        self.assertTrue(
            any(word in error_message for word in ("cleanup", "remove", "unlink")),
            error_message,
        )
        self.assertTrue(
            any(word in error_message for word in ("fail", "error", "unable")),
            error_message,
        )
        self.assertNotIn("do-not-save", error_message)
        self.assertNotIn(str(path).casefold(), error_message)
        self.assertNotIn(str(temporary_paths[0]).casefold(), error_message)

    def test_size_limit_is_checked_before_file_creation(self) -> None:
        path = self.folder / "trace.json"

        with self.assertRaisesRegex(TraceFileError, "byte limit"):
            write_trace_file(make_trace(), path, max_bytes=10)

        self.assertFalse(path.exists())

    def test_unsupported_extension_is_rejected(self) -> None:
        path = self.folder / "trace.txt"

        with self.assertRaisesRegex(TraceFileError, "extension must be"):
            write_trace_file(make_trace(), path)

        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
