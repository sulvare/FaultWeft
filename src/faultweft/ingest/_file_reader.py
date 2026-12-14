"""Shared, size-limited reading for local trace files."""

from __future__ import annotations

from pathlib import Path

from faultweft.serialization import TraceFormatError

DEFAULT_MAX_TRACE_BYTES = 10 * 1024 * 1024


class TraceFileError(OSError):
    """Raised when a local trace file cannot be read safely."""


def read_utf8_trace_text(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
) -> tuple[Path, str]:
    """Read a selected file as bounded UTF-8 without echoing its path in errors."""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")

    try:
        source = Path(path).expanduser()
        with source.open("rb") as stream:
            content = stream.read(max_bytes + 1)
    except (OSError, TypeError, ValueError) as exc:
        raise TraceFileError("cannot read trace file") from exc

    if len(content) > max_bytes:
        raise TraceFileError(f"trace file exceeds the {max_bytes}-byte limit")

    try:
        return source, content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TraceFormatError("trace file must use UTF-8 encoding") from exc
