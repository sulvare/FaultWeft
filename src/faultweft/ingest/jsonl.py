"""JSONL encoding and bounded local-file reading for traces."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from faultweft.ingest._file_reader import (
    DEFAULT_MAX_TRACE_BYTES as DEFAULT_MAX_TRACE_BYTES,
    TraceFileError as TraceFileError,
    read_utf8_trace_text,
)
from faultweft.models import Trace

if TYPE_CHECKING:
    from faultweft.redaction import RedactionPolicy
from faultweft.serialization import (
    SCHEMA_VERSION,
    TraceFormatError,
    _EVENT_FIELDS,
    _EVENT_FIELDS_V1,
    SUPPORTED_SCHEMA_VERSIONS,
    _decode_json,
    _expect_fields,
    _supported_schema_versions_text,
    trace_from_dict,
    trace_to_dict,
)

_HEADER_FIELDS_V1_V2 = {"record_type", "schema_version", "run_id"}
_HEADER_FIELDS_V3 = _HEADER_FIELDS_V1_V2 | {"trace_id", "created_at", "metadata"}
_JSONL_EVENT_FIELDS = _EVENT_FIELDS | {"record_type"}
_JSONL_EVENT_FIELDS_V1 = _EVENT_FIELDS_V1 | {"record_type"}


def trace_to_jsonl(
    trace: Trace,
    *,
    policy: RedactionPolicy | None = None,
) -> str:
    """Serialize a sanitized trace as a header followed by event lines."""
    data = trace_to_dict(trace, policy=policy)
    header = {
        "record_type": "trace",
        "schema_version": SCHEMA_VERSION,
        "run_id": data["run_id"],
        "trace_id": data["trace_id"],
        "created_at": data["created_at"],
        "metadata": data["metadata"],
    }
    lines = [_encode_line(header)]
    for event in data["events"]:
        lines.append(_encode_line({"record_type": "event", **event}))
    return "\n".join(lines) + "\n"


def trace_from_jsonl(text: str) -> Trace:
    """Parse one JSONL trace document and report errors by physical line."""
    if not isinstance(text, str):
        raise TraceFormatError("JSONL input must be a string")

    lines = text.splitlines()
    if not lines:
        raise TraceFormatError("JSONL input is empty")

    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            raise TraceFormatError(f"JSONL line {line_number} is blank")

    header = _decode_line(lines[0], 1)
    if not isinstance(header, dict):
        raise TraceFormatError("JSONL header must be an object")
    if header.get("record_type") != "trace":
        raise TraceFormatError("JSONL line 1 must be a trace header")

    version = header.get("schema_version")
    if type(version) is not int:
        raise TraceFormatError("JSONL line 1 schema_version must be an integer")
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise TraceFormatError(
            f"JSONL line 1 has unsupported schema_version {version}; "
            f"supported versions are {_supported_schema_versions_text()}"
        )

    header_fields = _HEADER_FIELDS_V3 if version == 3 else _HEADER_FIELDS_V1_V2
    header = _expect_fields(header, header_fields, "JSONL header")

    run_id = header["run_id"]
    if not isinstance(run_id, str) or not run_id.strip():
        raise TraceFormatError("JSONL line 1 run_id must be a non-empty string")

    events: list[dict[str, Any]] = []
    previous_step = -1
    event_ids: set[str] = set()
    event_fields = _JSONL_EVENT_FIELDS_V1 if version == 1 else _JSONL_EVENT_FIELDS
    trace_data: dict[str, Any] = {"schema_version": version, "run_id": run_id}
    if version == 3:
        trace_data.update(
            {
                "trace_id": header["trace_id"],
                "created_at": header["created_at"],
                "metadata": header["metadata"],
            }
        )
    for line_number, line in enumerate(lines[1:], start=2):
        record = _decode_line(line, line_number)
        record = _expect_fields(record, event_fields, f"JSONL line {line_number}")
        if record["record_type"] != "event":
            raise TraceFormatError(f"JSONL line {line_number} must contain an event record")

        event_data = {key: value for key, value in record.items() if key != "record_type"}
        try:
            single_event_trace = trace_from_dict({**trace_data, "events": [event_data]})
        except TraceFormatError as exc:
            raise TraceFormatError(f"JSONL line {line_number}: {exc}") from exc

        event = single_event_trace.events[0]
        if event.step_index <= previous_step:
            raise TraceFormatError(
                f"JSONL line {line_number} step_index values must be strictly increasing"
            )
        previous_step = event.step_index
        if event.event_id in event_ids:
            raise TraceFormatError(
                f"JSONL line {line_number} event_id must be unique within the trace"
            )
        event_ids.add(event.event_id)
        events.append(event_data)

    if not events:
        raise TraceFormatError("JSONL trace must contain at least one event")

    try:
        return trace_from_dict({**trace_data, "events": events})
    except (TraceFormatError, ValueError) as exc:
        raise TraceFormatError(f"JSONL trace is invalid: {exc}") from exc


def read_trace_jsonl_file(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_TRACE_BYTES,
) -> Trace:
    """Read a bounded UTF-8 JSONL file selected by the local user."""
    _, text = read_utf8_trace_text(path, max_bytes=max_bytes)
    return trace_from_jsonl(text)


def _decode_line(line: str, line_number: int) -> object:
    try:
        return _decode_json(line)
    except TraceFormatError as exc:
        raise TraceFormatError(f"JSONL line {line_number}: {exc}") from exc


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
