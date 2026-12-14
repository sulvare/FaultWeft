"""Read and write trace files in the supported JSON and JSONL formats."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from faultweft.ingest._atomic_writer import AtomicWriteError, write_new_file
from faultweft.ingest._file_reader import (
    DEFAULT_MAX_TRACE_BYTES,
    TraceFileError,
    read_utf8_trace_text,
)
from faultweft.ingest.jsonl import trace_from_jsonl, trace_to_jsonl
from faultweft.models import Trace
from faultweft.redaction import RedactionPolicy, redact_trace
from faultweft.serialization import trace_from_json, trace_to_json


def read_trace_file(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
) -> Trace:
    """Read and validate a `.json` or `.jsonl` trace selected by the user."""
    source, text = read_utf8_trace_text(path, max_bytes=max_bytes)
    suffix = source.suffix.lower()
    if suffix == ".json":
        return trace_from_json(text)
    if suffix == ".jsonl":
        return trace_from_jsonl(text)
    raise TraceFileError("trace file extension must be .json or .jsonl")


def write_trace_file(
    trace: Trace,
    path: str | Path,
    *,
    policy: RedactionPolicy | None = None,
    max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
) -> int:
    """Write a redacted JSON/JSONL trace to a new file, without overwriting.

    The default policy redacts common secret field names. Pass an explicit
    policy to customize those names. The returned value is the byte count.
    """
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")

    try:
        destination = Path(path).expanduser()
    except (OSError, TypeError, ValueError) as exc:
        raise TraceFileError("cannot write trace file") from exc

    suffix = destination.suffix.lower()
    encode: Callable[[Trace], str]
    if suffix == ".json":
        encode = trace_to_json
    elif suffix == ".jsonl":
        encode = trace_to_jsonl
    else:
        raise TraceFileError("trace file extension must be .json or .jsonl")

    redacted = redact_trace(trace, policy=policy)
    content = encode(redacted).encode("utf-8")
    if len(content) > max_bytes:
        raise TraceFileError(f"trace file exceeds the {max_bytes}-byte limit")

    try:
        return write_new_file(content, destination, prefix=".faultweft-")
    except AtomicWriteError as exc:
        if exc.cleanup_failed and exc.published:
            raise TraceFileError(
                "trace was written, but temporary cleanup failed; "
                "a hidden temporary file may remain"
            ) from None
        if exc.cleanup_failed:
            reason = (
                "output file already exists" if exc.already_exists else "cannot write trace file"
            )
            raise TraceFileError(
                f"{reason}; temporary cleanup failed and a hidden temporary file may remain"
            ) from None
        if exc.already_exists:
            raise TraceFileError("output file already exists") from None
        raise TraceFileError("cannot write trace file") from None
