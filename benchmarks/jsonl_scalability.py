"""Opt-in, stdlib-only synthetic JSONL scalability benchmark.

Run from the repository root with:
    python benchmarks/jsonl_scalability.py --repeats 5
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import statistics
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from faultweft import (  # noqa: E402
    MAX_TRACE_EVENTS,
    AgentEvent,
    EventKind,
    Trace,
    TraceSession,
    read_trace_file,
    redact_trace,
    trace_to_jsonl,
    write_trace_file,
    write_trace_jsonl,
)


DEFAULT_COUNTS = (100, 1_000, 10_000)
DEFAULT_PAYLOAD_CHARS = 512


class _CountingTextStream:
    """Accept text without retaining it, as a streaming sink would."""

    def __init__(self) -> None:
        self.byte_count = 0

    def write(self, value: str) -> int:
        self.byte_count += len(value.encode("utf-8"))
        return len(value)


def _synthetic_trace(event_count: int) -> Trace:
    timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
    payload_text = "x" * DEFAULT_PAYLOAD_CHARS
    events = tuple(
        AgentEvent(
            run_id="benchmark-run",
            step_index=index,
            kind=EventKind.TOOL_CALL,
            timestamp=timestamp,
            payload={"index": index, "text": payload_text},
            event_id=f"event-{index}",
            parent_event_id=f"event-{index - 1}" if index else None,
        )
        for index in range(event_count)
    )
    return Trace(
        run_id="benchmark-run",
        events=events,
        trace_id="benchmark-trace",
        created_at=timestamp,
    )


def _measure(
    operation: Callable[[int], object],
    validate: Callable[[object], None],
    *,
    repeats: int,
) -> tuple[float, float]:
    """Return median elapsed seconds and Python allocation peak in MiB."""
    times: list[float] = []
    peaks: list[float] = []

    warmup_result = operation(-1)
    validate(warmup_result)
    del warmup_result

    for iteration in range(repeats):
        tracemalloc.start()
        started = time.perf_counter()
        result = operation(iteration)
        elapsed = time.perf_counter() - started
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        validate(result)
        del result
        times.append(elapsed)
        peaks.append(peak_bytes / (1024 * 1024))

    return statistics.median(times), statistics.median(peaks)


def _parse_counts(value: str) -> tuple[int, ...]:
    try:
        counts = tuple(int(part.strip()) for part in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("counts must be comma-separated integers") from exc
    if not counts or any(count < 2 or count > MAX_TRACE_EVENTS for count in counts):
        raise argparse.ArgumentTypeError(f"each count must be between 2 and {MAX_TRACE_EVENTS}")
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--counts",
        type=_parse_counts,
        default=DEFAULT_COUNTS,
        help="comma-separated event counts (default: 100,1000,10000)",
    )
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.repeats <= 0:
        parser.error("--repeats must be positive")

    print(f"Python: {sys.version.split()[0]}")
    print(f"OS: {platform.platform()} ({os.name})")
    print(f"Architecture: {platform.machine()}")
    print(f"Processor: {platform.processor() or 'unknown'}")
    print(f"Repeats per operation: {args.repeats}; warm-up runs: 1")
    print("Peak memory is Python tracemalloc allocation, not process RSS.")

    with tempfile.TemporaryDirectory(prefix="faultweft-jsonl-bench-") as folder:
        root = Path(folder)
        for count in args.counts:
            trace = _synthetic_trace(count)
            expected_trace = redact_trace(trace)
            input_path = root / f"input-{count}.jsonl"
            input_bytes = write_trace_file(trace, input_path)

            def check_trace(result: object) -> None:
                if result != expected_trace:
                    raise RuntimeError("JSONL read did not round-trip the synthetic trace")

            def read_file(_: int) -> object:
                return read_trace_file(input_path)

            def stream_write(_: int) -> object:
                sink = _CountingTextStream()
                written = write_trace_jsonl(trace, sink)
                return written, sink.byte_count

            def check_stream_write(result: object) -> None:
                if result != (input_bytes, input_bytes):
                    raise RuntimeError("stream writer byte count differs from fixture")

            def string_write(_: int) -> object:
                return trace_to_jsonl(trace)

            def check_string_write(result: object) -> None:
                if not isinstance(result, str) or len(result.encode("utf-8")) != input_bytes:
                    raise RuntimeError("string writer byte count differs from fixture")

            def file_write(iteration: int) -> object:
                output_path = root / f"output-{count}-{iteration}.jsonl"
                return output_path, write_trace_file(trace, output_path)

            def check_file_write(result: object) -> None:
                if not isinstance(result, tuple):
                    raise RuntimeError("file writer did not return its output path")
                output_path, written = result
                if not isinstance(output_path, Path) or written != input_bytes:
                    raise RuntimeError("file writer byte count differs from fixture")
                if output_path.stat().st_size != input_bytes:
                    raise RuntimeError("file writer output has an unexpected size")
                if read_trace_file(output_path) != expected_trace:
                    raise RuntimeError("file writer output failed round-trip validation")

            def session_write(iteration: int) -> object:
                output_path = root / f"session-{count}-{iteration}.jsonl"
                session = TraceSession(
                    "benchmark-run",
                    output_path,
                    trace_id="benchmark-session",
                    clock=lambda: datetime(2026, 12, 13, tzinfo=timezone.utc),
                )
                parent_event_id: str | None = None
                for index in range(count - 2):
                    event = session.record(
                        EventKind.TOOL_CALL,
                        {"index": index, "text": "x" * DEFAULT_PAYLOAD_CHARS},
                        parent_event_id=parent_event_id,
                    )
                    parent_event_id = event.event_id
                return output_path, session.finish()

            def check_session_write(result: object) -> None:
                if not isinstance(result, tuple) or len(result) != 2:
                    raise RuntimeError("TraceSession did not return its output and trace")
                output_path, completed_trace = result
                if not isinstance(output_path, Path) or not isinstance(completed_trace, Trace):
                    raise RuntimeError("TraceSession returned an unexpected result")
                if read_trace_file(output_path) != redact_trace(completed_trace):
                    raise RuntimeError("TraceSession output failed round-trip validation")

            operations = (
                ("read_trace_file", read_file, check_trace),
                ("write_trace_jsonl", stream_write, check_stream_write),
                ("trace_to_jsonl", string_write, check_string_write),
                ("write_trace_file", file_write, check_file_write),
                ("TraceSession", session_write, check_session_write),
            )
            print(f"\nEvents: {count}; fixture bytes: {input_bytes}")
            print("operation             median_seconds   median_peak_MiB")
            for name, operation, validate in operations:
                median_seconds, median_peak_mib = _measure(
                    operation,
                    validate,
                    repeats=args.repeats,
                )
                print(f"{name:<22} {median_seconds:>14.6f} {median_peak_mib:>17.3f}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
