"""Shared, size-limited reading for local trace files."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from faultweft.serialization import TraceFormatError

DEFAULT_MAX_TRACE_BYTES = 10 * 1024 * 1024


class TraceFileError(OSError):
    """Raised when a local trace file cannot be read safely."""

    def __init__(self, message: str, *, machine_code: str = "FILE.IO") -> None:
        super().__init__(message)
        self.machine_code = machine_code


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
        raise TraceFileError(
            f"trace file exceeds the {max_bytes}-byte limit",
            machine_code="FILE.TOO_LARGE",
        )

    try:
        return source, content.decode("utf-8")
    except UnicodeDecodeError as exc:
        line = content[: exc.start].count(b"\n") + 1
        raise TraceFormatError(
            "trace file must use UTF-8 encoding",
            machine_code="JSON.INVALID_UTF8",
            line=line,
        ) from exc


def iter_bounded_trace_file_lines(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
) -> Iterator[bytes]:
    """Yield binary file lines without reading the whole file into memory."""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")

    try:
        source = Path(path).expanduser()
        with source.open("rb") as stream:
            total_bytes = 0
            while True:
                raw_line = stream.readline(max_bytes - total_bytes + 1)
                if not raw_line:
                    return
                total_bytes += len(raw_line)
                if total_bytes > max_bytes:
                    raise TraceFileError(f"trace file exceeds the {max_bytes}-byte limit")
                yield raw_line
    except TraceFileError:
        raise
    except (OSError, TypeError, ValueError) as exc:
        raise TraceFileError("cannot read trace file") from exc
