"""Read and write trace files in the supported JSON and JSONL formats."""

from __future__ import annotations

from pathlib import Path
from typing import NoReturn

from faultweft.ingest._atomic_writer import (
    AtomicWriteError,
    write_new_file,
    write_new_file_chunks,
)
from faultweft.ingest._file_reader import (
    DEFAULT_MAX_TRACE_BYTES,
    TraceFileError,
    read_utf8_trace_text,
)
from faultweft.ingest.jsonl import iter_trace_jsonl_lines, read_trace_jsonl_file
from faultweft.models import Trace
from faultweft.redaction import RedactionPolicy
from faultweft.serialization import TraceFormatError, trace_from_json, trace_to_json


def read_trace_file(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
) -> Trace:
    """Read and validate a `.json` or `.jsonl` trace selected by the user."""
    try:
        source = Path(path).expanduser()
    except (OSError, TypeError, ValueError) as exc:
        raise TraceFileError("cannot read trace file") from exc

    suffix = source.suffix.lower()
    if suffix == ".jsonl":
        return read_trace_jsonl_file(source, max_bytes=max_bytes)
    if suffix == ".json":
        _, text = read_utf8_trace_text(source, max_bytes=max_bytes)
        return trace_from_json(text)
    raise TraceFileError(
        "trace file extension must be .json or .jsonl",
        machine_code="FILE.UNSUPPORTED_FORMAT",
    )


def write_trace_file(
    trace: Trace,
    path: str | Path,
    *,
    policy: RedactionPolicy | None = None,
    max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
) -> int:
    """Write a redacted JSON/JSONL trace to a new file, without overwriting.

    JSONL output is encoded one event at a time. The JSON format remains a
    single document and is materialized before the atomic file write.
    """
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")

    try:
        destination = Path(path).expanduser()
    except (OSError, TypeError, ValueError) as exc:
        raise TraceFileError("cannot write trace file") from exc

    suffix = destination.suffix.lower()
    if suffix == ".jsonl":
        chunks = (line.encode("utf-8") for line in iter_trace_jsonl_lines(trace, policy=policy))
        try:
            return write_new_file_chunks(
                chunks,
                destination,
                prefix=".faultweft-",
                max_bytes=max_bytes,
            )
        except AtomicWriteError as exc:
            if exc.too_large:
                if exc.cleanup_failed:
                    raise TraceFileError(
                        f"trace file exceeds the {max_bytes}-byte limit; temporary cleanup "
                        "failed and a hidden temporary file may remain"
                    ) from None
                raise TraceFileError(f"trace file exceeds the {max_bytes}-byte limit") from None
            _raise_atomic_write_error(exc)
        except ValueError as exc:
            raise TraceFormatError(f"{path} is invalid: {exc}") from exc

    if suffix != ".json":
        raise TraceFileError(
            "trace file extension must be .json or .jsonl",
            machine_code="FILE.UNSUPPORTED_FORMAT",
        )

    try:
        content = trace_to_json(trace, policy=policy).encode("utf-8")
    except (UnicodeError, ValueError) as exc:
        raise TraceFormatError(f"{path} is invalid: {exc}") from exc
    if len(content) > max_bytes:
        raise TraceFileError(f"trace file exceeds the {max_bytes}-byte limit")

    try:
        return write_new_file(content, destination, prefix=".faultweft-")
    except AtomicWriteError as exc:
        _raise_atomic_write_error(exc)


def _raise_atomic_write_error(exc: AtomicWriteError) -> NoReturn:
    if exc.cleanup_failed and exc.published:
        message = "trace was written, but temporary cleanup failed; a temp file may remain"
        raise TraceFileError(message) from None
    if exc.cleanup_failed:
        reason = "output file already exists" if exc.already_exists else "cannot write trace file"
        raise TraceFileError(
            f"{reason}; temporary cleanup failed and a hidden temporary file may remain"
        ) from None
    if exc.already_exists:
        raise TraceFileError("output file already exists") from None
    raise TraceFileError("cannot write trace file") from None
