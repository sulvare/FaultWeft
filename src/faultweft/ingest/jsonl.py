"""Streaming JSONL encoding and bounded local-file reading for traces."""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from io import StringIO
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, TextIO

from faultweft.ingest._file_reader import (
    DEFAULT_MAX_TRACE_BYTES as DEFAULT_MAX_TRACE_BYTES,
    TraceFileError as TraceFileError,
    iter_bounded_trace_file_lines,
)
from faultweft.models import MAX_TRACE_EVENTS, AgentEvent, Trace
from faultweft.redaction import (
    _redact_payload,
    _resolve_policy,
    redact_text,
)
from faultweft.serialization import (
    SCHEMA_VERSION,
    LEGACY_SCHEMA_VERSIONS,
    _EVENT_FIELDS,
    _EVENT_FIELDS_V1,
    _EVENT_FIELDS_V1_0_OPTIONAL,
    _EVENT_FIELDS_V1_0_REQUIRED,
    TraceFormatError,
    _decode_json,
    _expect_fields,
    _expect_optional_fields,
    _legacy_trace_id,
    _parse_event,
    _parse_timestamp,
    _supported_schema_versions_text,
)

if TYPE_CHECKING:
    from faultweft.redaction import RedactionPolicy

_HEADER_FIELDS_V1_V2 = {"record_type", "schema_version", "run_id"}
_HEADER_FIELDS_V3 = _HEADER_FIELDS_V1_V2 | {
    "trace_id",
    "created_at",
    "metadata",
}
_JSONL_EVENT_FIELDS = _EVENT_FIELDS | {"record_type"}
_JSONL_EVENT_FIELDS_V1 = _EVENT_FIELDS_V1 | {"record_type"}
_TRACE_ROW_COMMON_FIELDS = {"schema_version", "run_id", "trace_id"}
_TRACE_ROW_FIRST_REQUIRED_FIELDS = (
    _TRACE_ROW_COMMON_FIELDS | {"created_at", "metadata"} | _EVENT_FIELDS_V1_0_REQUIRED
)
_TRACE_ROW_EVENT_REQUIRED_FIELDS = _TRACE_ROW_COMMON_FIELDS | _EVENT_FIELDS_V1_0_REQUIRED


class TraceJsonlError(TraceFormatError):
    """A JSONL error with a stable line, byte offset, field, and code."""

    def __init__(
        self,
        *,
        line_number: int,
        byte_offset: int,
        code: str,
        message: str,
        field: str | None = None,
    ) -> None:
        self.line_number = line_number
        self.byte_offset = byte_offset
        self.code = code
        self.field = field
        location = f"JSONL line {line_number} byte offset {byte_offset} [{code}]"
        if field is not None:
            location += f" field {field!r}"
        super().__init__(
            f"{location}: {message}",
            machine_code=f"JSONL.{code.upper()}",
            path="$.events",
            line=line_number,
        )


def iter_trace_jsonl_lines(
    trace: Trace,
    *,
    policy: RedactionPolicy | None = None,
) -> Iterator[str]:
    """Yield one sanitized schema 1.0 JSON record per event.

    Trace-level metadata and creation time appear on the first event row. Each
    later row repeats only the trace identity needed to validate event links.
    """
    if not isinstance(trace, Trace):
        raise TraceFormatError("trace must be a Trace instance")

    encoder = _TraceJsonlEncoder(trace, policy=policy)
    for index, event in enumerate(trace.events):
        yield encoder.encode_event(event, index=index)


class _TraceJsonlEncoder:
    """Encode successive events from one trace with stable redacted IDs."""

    __slots__ = ("_trace", "_policy", "_event_ids", "_correlation_ids")

    def __init__(self, trace: Trace, *, policy: RedactionPolicy | None = None) -> None:
        self._trace = trace
        self._policy = _resolve_policy(policy)
        self._event_ids: dict[str, str] = {}
        self._correlation_ids: dict[str, str] = {}

    def encode_event(self, event: AgentEvent, *, index: int) -> str:
        replacement = self._policy.replacement
        safe_event_id = f"{replacement}:event:{event.step_index}"
        self._event_ids[event.event_id] = safe_event_id
        record: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "run_id": f"{replacement}:run",
            "trace_id": f"{replacement}:trace",
            "event_id": safe_event_id,
            "step_index": event.step_index,
            "kind": event.kind.value,
            "timestamp": event.timestamp.isoformat(),
            "payload": _redact_payload(event.payload, policy=self._policy),
        }
        if index == 0:
            record["created_at"] = self._trace.created_at.isoformat()
            record["metadata"] = _redact_payload(self._trace.metadata, policy=self._policy)
        if event.correlation_id is not None:
            if event.correlation_id not in self._correlation_ids:
                self._correlation_ids[event.correlation_id] = (
                    f"{replacement}:correlation:{len(self._correlation_ids) + 1}"
                )
            record["correlation_id"] = self._correlation_ids[event.correlation_id]
        if event.source is not None:
            record["source"] = redact_text(event.source, policy=self._policy)
        if event.parent_event_id is not None:
            try:
                record["parent_event_id"] = self._event_ids[event.parent_event_id]
            except KeyError as exc:
                raise TraceFormatError(
                    "JSONL parent_event_id must reference an earlier event"
                ) from exc
        if event.duration_ms is not None:
            record["duration_ms"] = event.duration_ms
        if event.status is not None:
            record["status"] = redact_text(event.status, policy=self._policy)
        return _encode_line(record) + "\n"


def trace_to_jsonl(
    trace: Trace,
    *,
    policy: RedactionPolicy | None = None,
) -> str:
    """Serialize a sanitized trace to a string (use the iterator for streaming)."""
    return "".join(iter_trace_jsonl_lines(trace, policy=policy))


def write_trace_jsonl(
    trace: Trace,
    stream: TextIO,
    *,
    policy: RedactionPolicy | None = None,
) -> int:
    """Write a trace one complete UTF-8 text record at a time to a text stream."""
    byte_count = 0
    for line in iter_trace_jsonl_lines(trace, policy=policy):
        if stream.write(line) != len(line):
            raise TraceFormatError("JSONL stream write did not accept a complete record")
        byte_count += len(line.encode("utf-8"))
    return byte_count


def trace_from_jsonl(
    text: str,
    *,
    max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
) -> Trace:
    """Parse a JSONL string without making a second full list of its lines."""
    if not isinstance(text, str):
        raise TraceFormatError("JSONL input must be a string")
    return trace_from_jsonl_lines(StringIO(text), max_bytes=max_bytes)


def trace_from_jsonl_lines(
    lines: Iterable[str | bytes],
    *,
    max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
) -> Trace:
    """Validate JSONL input with byte and event-count limits."""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    iterator = iter(lines)
    first_record: dict[str, Any] | None = None
    events: list[AgentEvent] = []
    event_ids: set[str] = set()
    previous_step = -1
    line_number = 0
    byte_offset = 0
    legacy = False
    version: int | str | None = None
    run_id: str | None = None
    trace_id: str | None = None
    created_at: str | None = None
    metadata: object = None

    for raw_line in iterator:
        line_number += 1
        line_start = byte_offset
        if isinstance(raw_line, bytes):
            raw_line_size = len(raw_line)
        elif isinstance(raw_line, str):
            raw_line_size = len(raw_line)
        else:
            raw_line_size = 0
        if byte_offset + raw_line_size > max_bytes:
            raise _error(
                line_number,
                line_start,
                code="input_too_large",
                message=f"JSONL input exceeds the {max_bytes}-byte limit",
            )
        line, line_bytes = _decode_line_bytes(raw_line, line_number, line_start)
        if byte_offset + line_bytes > max_bytes:
            raise _error(
                line_number,
                line_start,
                code="input_too_large",
                message=f"JSONL input exceeds the {max_bytes}-byte limit",
            )
        byte_offset += line_bytes
        content = line.rstrip("\r\n")
        if not content.strip():
            raise _error(
                line_number,
                line_start,
                code="blank_line",
                message="blank records are not allowed",
            )
        if len(events) >= MAX_TRACE_EVENTS:
            raise _error(
                line_number,
                line_start,
                code="too_many_events",
                message=f"trace exceeds the {MAX_TRACE_EVENTS}-event limit",
            )

        try:
            decoded = _decode_json(content)
        except TraceFormatError as exc:
            error_message = str(exc)
            duplicate = "duplicate key" in error_message
            code = "duplicate_key" if duplicate else "invalid_json"
            field_match = re.search(r"duplicate key '([^']+)'", error_message)
            raise _error(
                line_number,
                line_start,
                code=code,
                message=error_message,
                field=field_match.group(1) if field_match is not None else None,
            ) from exc
        if not isinstance(decoded, dict):
            raise _error(
                line_number,
                line_start,
                code="invalid_record",
                message="record must be an object",
            )

        if first_record is None:
            first_record = decoded
            version = decoded.get("schema_version")
            if type(version) is int and decoded.get("record_type") == "trace":
                legacy = True
                _parse_legacy_header(decoded, version, line_number, line_start)
                run_id = decoded["run_id"]
                if version == 3:
                    trace_id = decoded["trace_id"]
                    created_at = decoded["created_at"]
                    metadata = decoded["metadata"]
                continue
            if version != SCHEMA_VERSION:
                supported = _supported_schema_versions_text()
                version_error = (
                    f"unsupported schema_version {version}; supported versions are {supported}"
                )
                raise _error(
                    line_number,
                    line_start,
                    code="unsupported_schema_version",
                    field="schema_version",
                    message=version_error,
                )
            try:
                first_record = _expect_optional_fields(
                    decoded,
                    _TRACE_ROW_FIRST_REQUIRED_FIELDS,
                    _EVENT_FIELDS_V1_0_OPTIONAL,
                    "JSONL trace row",
                )
                run_id = _non_empty_string(first_record["run_id"], "run_id")
                trace_id = _non_empty_string(first_record["trace_id"], "trace_id")
                created_at = first_record["created_at"]
                metadata = first_record["metadata"]
                _parse_timestamp(created_at, "trace.created_at")
                if not isinstance(metadata, dict):
                    raise TraceFormatError("metadata must be an object")
            except TraceFormatError as exc:
                raise _error_from_validation(exc, line_number, line_start) from exc
        else:
            if version == SCHEMA_VERSION and not legacy:
                try:
                    decoded = _expect_optional_fields(
                        decoded,
                        _TRACE_ROW_EVENT_REQUIRED_FIELDS,
                        _EVENT_FIELDS_V1_0_OPTIONAL,
                        "JSONL event row",
                    )
                    if decoded["schema_version"] != version:
                        raise TraceFormatError("schema_version must match first record")
                    if decoded["run_id"] != run_id:
                        raise TraceFormatError("run_id must match the first record")
                    if decoded["trace_id"] != trace_id:
                        raise TraceFormatError("trace_id must match the first record")
                except TraceFormatError as exc:
                    raise _error_from_validation(exc, line_number, line_start) from exc
            elif not legacy:
                raise _error(
                    line_number,
                    line_start,
                    code="invalid_header",
                    message="JSONL must start with a trace header or schema 1.0 event row",
                )

        try:
            if version is None:
                raise TraceFormatError("schema_version must be present")
            event_data = _event_data(decoded, legacy=legacy, version=version)
            event, previous_step = _parse_event(
                event_data,
                version=version,
                run_id=run_id or "",
                trace_id=trace_id,
                index=len(events),
                previous_step=previous_step,
                event_ids=event_ids,
                add_event_id=False,
            )
        except TraceFormatError as exc:
            raise _error_from_validation(exc, line_number, line_start) from exc
        if event.parent_event_id is not None and event.parent_event_id not in event_ids:
            raise _error(
                line_number,
                line_start,
                code="invalid_parent_event_id",
                field="parent_event_id",
                message="parent_event_id must reference an earlier event in the trace",
            )
        event_ids.add(event.event_id)
        events.append(event)

    if first_record is None:
        raise _error(
            1,
            0,
            code="empty_trace",
            message="JSONL input contains no trace records",
        )
    if not events:
        empty_trace_line_number = max(line_number, 1)
        raise _error(
            empty_trace_line_number,
            byte_offset,
            code="empty_trace",
            message="trace must contain at least one event",
        )

    if legacy and version != 3:
        assert run_id is not None
        trace_id = _legacy_trace_id(run_id, events)
        created_at = events[0].timestamp.isoformat()
        metadata = {}
    try:
        parsed_created_at = _parse_timestamp(created_at, "trace.created_at")
        if not isinstance(metadata, dict):
            raise TraceFormatError("trace.metadata must be an object")
        return Trace(
            run_id=run_id or "",
            events=tuple(events),
            trace_id=trace_id or "",
            created_at=parsed_created_at,
            metadata=metadata,
        )
    except (TraceFormatError, ValueError) as exc:
        raise _error_from_validation(exc, max(line_number, 1), 0) from exc


def read_trace_jsonl_file(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
) -> Trace:
    """Read a bounded UTF-8 JSONL file as a stream of binary lines."""
    lines = iter_bounded_trace_file_lines(path, max_bytes=max_bytes)
    try:
        return trace_from_jsonl_lines(lines, max_bytes=max_bytes)
    finally:
        close = getattr(lines, "close", None)
        if callable(close):
            close()


def _parse_legacy_header(
    header: dict[str, Any],
    version: int,
    line_number: int,
    byte_offset: int,
) -> None:
    if version not in LEGACY_SCHEMA_VERSIONS:
        raise _error(
            line_number,
            byte_offset,
            code="unsupported_schema_version",
            field="schema_version",
            message=f"unsupported schema_version {version}",
        )
    fields = _HEADER_FIELDS_V3 if version == 3 else _HEADER_FIELDS_V1_V2
    try:
        _expect_fields(header, fields, "JSONL trace header")
        _non_empty_string(header["run_id"], "run_id")
        if version == 3:
            _non_empty_string(header["trace_id"], "trace_id")
            _parse_timestamp(header["created_at"], "trace.created_at")
            if not isinstance(header["metadata"], dict):
                raise TraceFormatError("metadata must be an object")
    except TraceFormatError as exc:
        raise _error_from_validation(exc, line_number, byte_offset) from exc


def _event_data(
    record: dict[str, Any],
    *,
    legacy: bool,
    version: int | str | None,
) -> dict[str, Any]:
    if legacy:
        expected = _JSONL_EVENT_FIELDS_V1 if version == 1 else _JSONL_EVENT_FIELDS
        record = _expect_fields(record, expected, "JSONL event record")
        if record["record_type"] != "event":
            raise TraceFormatError("record_type must be 'event'")
        return {key: value for key, value in record.items() if key != "record_type"}
    return {
        key: value
        for key, value in record.items()
        if key not in {"schema_version", "created_at", "metadata"}
    }


def _decode_line_bytes(
    raw_line: str | bytes,
    line_number: int,
    byte_offset: int,
) -> tuple[str, int]:
    if isinstance(raw_line, bytes):
        line_bytes = raw_line
        try:
            return line_bytes.decode("utf-8"), len(line_bytes)
        except UnicodeDecodeError as exc:
            raise _error(
                line_number,
                byte_offset + exc.start,
                code="invalid_utf8",
                message="record must use UTF-8 encoding",
            ) from exc
    if isinstance(raw_line, str):
        try:
            encoded = raw_line.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise _error(
                line_number,
                byte_offset,
                code="invalid_utf8",
                message="record contains text that is not valid UTF-8",
            ) from exc
        return raw_line, len(encoded)
    raise _error(
        line_number,
        byte_offset,
        code="invalid_record",
        message="line stream must contain strings or bytes",
    )


def _non_empty_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TraceFormatError(f"{field} must be a non-empty string")
    return value


def _error_from_validation(
    exc: BaseException,
    line_number: int,
    byte_offset: int,
) -> TraceJsonlError:
    message = str(exc)
    field = None
    unknown_field = re.search(r"unknown field '([^']+)'", message)
    missing_field = re.search(r"missing required field '([^']+)'", message)
    if unknown_field is not None:
        field = unknown_field.group(1)
    elif missing_field is not None:
        field = missing_field.group(1)
    for candidate in (
        "schema_version",
        "run_id",
        "trace_id",
        "event_id",
        "step_index",
        "kind",
        "timestamp",
        "payload",
        "correlation_id",
        "source",
        "parent_event_id",
        "duration_ms",
        "status",
        "created_at",
        "metadata",
    ):
        if field is None and candidate in message:
            field = candidate
            break
    code = "duplicate_event_id" if "event_id must be unique" in message else "invalid_record"
    if "unknown field" in message:
        code = "unknown_field"
    elif "unknown value" in message and field == "kind":
        code = "unknown_kind"
    elif "schema_version" in message and "unsupported" in message:
        code = "unsupported_schema_version"
    elif "mixed" in message or "must match" in message:
        code = "inconsistent_trace"
    return _error(
        line_number,
        byte_offset,
        code=code,
        field=field,
        message=message,
    )


def _error(
    line_number: int,
    byte_offset: int,
    *,
    code: str,
    message: str,
    field: str | None = None,
) -> TraceJsonlError:
    return TraceJsonlError(
        line_number=line_number,
        byte_offset=byte_offset,
        code=code,
        message=message,
        field=field,
    )


def _encode_line(record: dict[str, Any]) -> str:
    try:
        return json.dumps(
            record,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise TraceFormatError(f"JSONL record cannot be encoded: {exc}") from exc
