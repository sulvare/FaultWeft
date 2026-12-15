"""Read and write trace files in the supported JSON and JSONL formats."""

from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
import tempfile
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
from faultweft.ingest.jsonl import (
    _TraceJsonlEncoder,
    iter_trace_jsonl_lines,
    read_trace_jsonl_file,
)
from faultweft.models import AgentEvent, Trace
from faultweft.redaction import RedactionPolicy
from faultweft.serialization import TraceFormatError, trace_from_json, trace_to_json


class _JsonlTraceSessionWriter:
    """Stage sanitized JSONL rows and publish one complete trace on finish."""

    __slots__ = (
        "_destination",
        "_partial_path",
        "_stream",
        "_encoder",
        "_max_bytes",
        "_byte_count",
        "_closed",
        "_failed",
    )

    def __init__(
        self,
        path: str | Path,
        trace: Trace,
        *,
        policy: RedactionPolicy | None = None,
        max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
    ) -> None:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")
        try:
            destination = Path(path).expanduser()
        except (OSError, TypeError, ValueError):
            raise TraceFileError("cannot write trace file") from None
        if destination.suffix.lower() != ".jsonl":
            raise TraceFileError(
                "session output extension must be .jsonl",
                machine_code="FILE.UNSUPPORTED_FORMAT",
            )
        encoder = _TraceJsonlEncoder(trace, policy=policy)
        try:
            if destination.exists() or destination.is_symlink():
                raise TraceFileError(
                    "output file already exists",
                    machine_code="FILE.ALREADY_EXISTS",
                )
            descriptor, partial_name = tempfile.mkstemp(
                prefix=f".{destination.name}.",
                suffix=".partial",
                dir=destination.parent,
            )
        except TraceFileError:
            raise
        except (OSError, TypeError, ValueError, NotImplementedError):
            raise TraceFileError("cannot write trace file") from None

        partial_path = Path(partial_name)
        try:
            stream = os.fdopen(descriptor, "wb")
        except OSError:
            try:
                os.close(descriptor)
            except OSError:
                pass
            try:
                partial_path.unlink()
            except OSError:
                pass
            raise TraceFileError("cannot write trace file") from None

        self._destination = destination
        self._partial_path = partial_path
        self._stream = stream
        self._encoder = encoder
        self._max_bytes = max_bytes
        self._byte_count = 0
        self._closed = False
        self._failed = False

    @property
    def partial_path(self) -> Path:
        """Return the staging path, which remains after an interrupted session."""
        return self._partial_path

    def append(self, event: AgentEvent, *, index: int) -> int:
        if self._closed or self._failed:
            raise RuntimeError("trace session writer is no longer available")
        try:
            content = self._encoder.encode_event(event, index=index).encode("utf-8")
            if self._byte_count + len(content) > self._max_bytes:
                raise TraceFileError(
                    f"trace file exceeds the {self._max_bytes}-byte limit",
                    machine_code="FILE.TOO_LARGE",
                )
            written = self._stream.write(content)
            if written != len(content):
                raise OSError("incomplete JSONL record write")
            self._stream.flush()
            self._byte_count += written
            return written
        except TraceFileError:
            self._fail()
            raise
        except (OSError, UnicodeError, ValueError):
            self._fail()
            raise TraceFileError("cannot write trace file") from None

    def finish(self) -> int:
        if self._closed or self._failed:
            raise RuntimeError("trace session writer is no longer available")
        try:
            self._stream.flush()
            os.fsync(self._stream.fileno())
            self._stream.close()
            self._closed = True
            byte_count = write_new_file_chunks(
                _iter_file_chunks(self._partial_path),
                self._destination,
                prefix=".faultweft-",
                max_bytes=self._max_bytes,
            )
        except AtomicWriteError as exc:
            self._failed = True
            _raise_atomic_write_error(exc)
        except TraceFileError:
            self._failed = True
            raise
        except (OSError, UnicodeError, ValueError):
            self._failed = True
            self._close_preserving_partial()
            raise TraceFileError("cannot write trace file") from None
        try:
            self._partial_path.unlink()
        except OSError:
            self._failed = True
            raise TraceFileError(
                "trace was saved, but a .partial recovery file could not be removed"
            ) from None
        return byte_count

    def _fail(self) -> None:
        self._failed = True
        self._close_preserving_partial()

    def _close_preserving_partial(self) -> None:
        if not self._closed:
            try:
                self._stream.close()
            except OSError:
                pass
            self._closed = True


def _iter_file_chunks(path: Path) -> Iterator[bytes]:
    with path.open("rb") as stream:
        while chunk := stream.read(64 * 1024):
            yield chunk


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
