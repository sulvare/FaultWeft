"""Versioned JSON serialization for FaultWeft traces.

The serialized format is intentionally provider-neutral. It uses only the
Python standard library and rejects unknown fields so schema changes are
explicitly versioned.
"""

from __future__ import annotations

from datetime import datetime
import json
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, uuid5

if TYPE_CHECKING:
    from faultweft.redaction import RedactionPolicy

from faultweft.models import (
    AgentEvent,
    EventKind,
    Trace,
    _PayloadValidationError,
    _copy_json_payload,
)

SCHEMA_VERSION = 3
SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2, 3})

_TRACE_FIELDS_V1_V2 = {"schema_version", "run_id", "events"}
_TRACE_FIELDS_V3 = _TRACE_FIELDS_V1_V2 | {"trace_id", "created_at", "metadata"}
_EVENT_FIELDS_V1 = {"run_id", "step_index", "kind", "timestamp", "payload"}
_EVENT_FIELDS = _EVENT_FIELDS_V1 | {"event_id", "correlation_id"}


class TraceFormatError(ValueError):
    """Raised when trace data does not match a supported FaultWeft schema."""


def _trace_to_dict_unredacted(trace: Trace) -> dict[str, Any]:
    """Create the internal, unredacted representation for trusted core paths."""
    if not isinstance(trace, Trace):
        raise TraceFormatError("trace must be a Trace instance")

    events: list[dict[str, Any]] = []
    for index, event in enumerate(trace.events):
        if not isinstance(event.payload, dict):
            raise TraceFormatError(f"events[{index}].payload must be an object")
        try:
            payload = _copy_json_payload(event.payload, freeze=False)
        except _PayloadValidationError as exc:
            raise TraceFormatError(f"events[{index}].payload {exc}") from exc
        events.append(
            {
                "run_id": event.run_id,
                "step_index": event.step_index,
                "kind": event.kind.value,
                "timestamp": event.timestamp.isoformat(),
                "payload": payload,
                "event_id": event.event_id,
                "correlation_id": event.correlation_id,
            }
        )

    try:
        metadata = _copy_json_payload(trace.metadata, freeze=False)
    except _PayloadValidationError as exc:
        raise TraceFormatError(f"trace.metadata {exc}") from exc

    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": trace.run_id,
        "trace_id": trace.trace_id,
        "created_at": trace.created_at.isoformat(),
        "metadata": metadata,
        "events": events,
    }


def trace_to_dict(
    trace: Trace,
    *,
    policy: RedactionPolicy | None = None,
) -> dict[str, Any]:
    """Return a sanitized, versioned dictionary suitable for external output."""
    data = _trace_to_dict_unredacted(trace)
    from faultweft.redaction import _redact_trace_data

    return _redact_trace_data(data, policy=policy)


def trace_to_json(
    trace: Trace,
    *,
    indent: int | None = 2,
    policy: RedactionPolicy | None = None,
) -> str:
    """Serialize a sanitized Trace to deterministic UTF-8-compatible JSON text."""
    data = trace_to_dict(trace, policy=policy)
    try:
        return json.dumps(
            data,
            ensure_ascii=False,
            allow_nan=False,
            indent=indent,
            sort_keys=True,
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise TraceFormatError(f"trace cannot be encoded as JSON: {exc}") from exc


def trace_from_dict(data: object) -> Trace:
    """Validate a decoded object and convert it to a Trace."""
    if not isinstance(data, dict):
        raise TraceFormatError("trace must be an object")

    version = data.get("schema_version")
    if type(version) is not int:
        raise TraceFormatError("schema_version must be an integer")
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise TraceFormatError(
            f"unsupported schema_version {version}; supported versions are "
            f"{_supported_schema_versions_text()}"
        )

    fields = _TRACE_FIELDS_V3 if version == 3 else _TRACE_FIELDS_V1_V2
    data = _expect_fields(data, fields, "trace")

    run_id = data["run_id"]
    if not isinstance(run_id, str) or not run_id.strip():
        raise TraceFormatError("run_id must be a non-empty string")

    raw_events = data["events"]
    if not isinstance(raw_events, list):
        raise TraceFormatError("events must be an array")
    if not raw_events:
        raise TraceFormatError("events must contain at least one event")

    events: list[AgentEvent] = []
    previous_step = -1
    event_ids: set[str] = set()
    event_fields = _EVENT_FIELDS_V1 if version == 1 else _EVENT_FIELDS
    for index, raw_event in enumerate(raw_events):
        path = f"events[{index}]"
        raw_event = _expect_fields(raw_event, event_fields, path)

        event_run_id = raw_event["run_id"]
        if not isinstance(event_run_id, str) or not event_run_id.strip():
            raise TraceFormatError(f"{path}.run_id must be a non-empty string")
        if event_run_id != run_id:
            raise TraceFormatError(f"{path}.run_id must match trace.run_id")

        step_index = raw_event["step_index"]
        if type(step_index) is not int or step_index < 0:
            raise TraceFormatError(f"{path}.step_index must be a non-negative integer")
        if step_index <= previous_step:
            raise TraceFormatError(f"{path}.step_index values must be strictly increasing")
        previous_step = step_index

        raw_kind = raw_event["kind"]
        if not isinstance(raw_kind, str):
            raise TraceFormatError(f"{path}.kind must be a string")
        try:
            kind = EventKind(raw_kind)
        except ValueError as exc:
            raise TraceFormatError(f"{path}.kind has an unknown value") from exc

        raw_timestamp = raw_event["timestamp"]
        if not isinstance(raw_timestamp, str):
            raise TraceFormatError(f"{path}.timestamp must be an ISO 8601 string")
        timestamp_text = (
            raw_timestamp[:-1] + "+00:00" if raw_timestamp.endswith("Z") else raw_timestamp
        )
        try:
            timestamp = datetime.fromisoformat(timestamp_text)
        except ValueError as exc:
            raise TraceFormatError(f"{path}.timestamp is not a valid ISO 8601 timestamp") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise TraceFormatError(f"{path}.timestamp must include a timezone")

        payload = raw_event["payload"]
        if not isinstance(payload, dict):
            raise TraceFormatError(f"{path}.payload must be an object")

        event_id: str
        correlation_id: str | None = None
        if version >= 2:
            raw_event_id = raw_event["event_id"]
            if not isinstance(raw_event_id, str) or not raw_event_id.strip():
                raise TraceFormatError(f"{path}.event_id must be a non-empty string")
            raw_correlation_id = raw_event["correlation_id"]
            if raw_correlation_id is not None and (
                not isinstance(raw_correlation_id, str) or not raw_correlation_id.strip()
            ):
                raise TraceFormatError(f"{path}.correlation_id must be a non-empty string or null")
            event_id = raw_event_id
            correlation_id = raw_correlation_id
        else:
            event_id = uuid5(
                NAMESPACE_URL,
                f"faultweft:trace-v1:{run_id}:{step_index}",
            ).hex

        try:
            event = AgentEvent(
                run_id=event_run_id,
                step_index=step_index,
                kind=kind,
                timestamp=timestamp,
                payload=payload,
                event_id=event_id,
                correlation_id=correlation_id,
            )
        except _PayloadValidationError as exc:
            raise TraceFormatError(f"{path}.payload {exc}") from exc
        if event.event_id in event_ids:
            raise TraceFormatError(f"{path}.event_id must be unique within the trace")
        event_ids.add(event.event_id)
        events.append(event)

    if version == 3:
        trace_id = data["trace_id"]
        if not isinstance(trace_id, str) or not trace_id.strip():
            raise TraceFormatError("trace.trace_id must be a non-empty string")
        created_at = _parse_timestamp(data["created_at"], "trace.created_at")
        metadata = data["metadata"]
        if not isinstance(metadata, dict):
            raise TraceFormatError("trace.metadata must be an object")
    else:
        # Legacy formats did not carry a trace identity or creation time. Use
        # repeatable content-derived values so distinct old traces do not share
        # an ID merely because their producer reused run_id.
        trace_id = _legacy_trace_id(run_id, events)
        created_at = events[0].timestamp
        metadata = {}

    try:
        return Trace(
            run_id=run_id,
            events=tuple(events),
            trace_id=trace_id,
            created_at=created_at,
            metadata=metadata,
        )
    except _PayloadValidationError as exc:
        raise TraceFormatError(f"trace.metadata {exc}") from exc
    except ValueError as exc:
        raise TraceFormatError(f"trace is invalid: {exc}") from exc


def trace_from_json(text: str) -> Trace:
    """Parse and validate JSON text without evaluating code or extensions."""
    if not isinstance(text, str):
        raise TraceFormatError("JSON input must be a string")

    return trace_from_dict(_decode_json(text))


def _decode_json(text: str) -> object:
    """Decode strict JSON while rejecting duplicate keys and extensions."""
    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_nonstandard_constant,
        )
    except json.JSONDecodeError as exc:
        raise TraceFormatError(
            f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
        ) from exc
    except RecursionError as exc:
        raise TraceFormatError("JSON input is nested too deeply") from exc


def _expect_fields(value: object, expected: set[str], path: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TraceFormatError(f"{path} must be an object")

    actual = set(value)
    unknown = actual - expected
    missing = expected - actual
    if unknown:
        raise TraceFormatError(f"{path} has an unknown field")
    if missing:
        field = sorted(missing)[0]
        raise TraceFormatError(f"{path} is missing required field {field!r}")
    return value


def _supported_schema_versions_text() -> str:
    """Return the explicitly supported schema versions for error messages."""
    return ", ".join(str(version) for version in sorted(SUPPORTED_SCHEMA_VERSIONS))


def _parse_timestamp(value: object, path: str) -> datetime:
    if not isinstance(value, str):
        raise TraceFormatError(f"{path} must be an ISO 8601 string")
    timestamp_text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        timestamp = datetime.fromisoformat(timestamp_text)
    except ValueError as exc:
        raise TraceFormatError(f"{path} is not a valid ISO 8601 timestamp") from exc
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise TraceFormatError(f"{path} must include a timezone")
    return timestamp


def _legacy_trace_id(run_id: str, events: list[AgentEvent]) -> str:
    """Derive a stable trace ID from legacy event content and its run ID."""
    fingerprint_data = [
        {
            "run_id": event.run_id,
            "step_index": event.step_index,
            "kind": event.kind.value,
            "timestamp": event.timestamp.isoformat(),
            "payload": _copy_json_payload(event.payload, freeze=False),
            "event_id": event.event_id,
            "correlation_id": event.correlation_id,
        }
        for event in events
    ]
    canonical_events = json.dumps(
        fingerprint_data,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return uuid5(NAMESPACE_URL, f"faultweft:trace:{run_id}:{canonical_events}").hex


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise TraceFormatError("JSON object contains a duplicate key")
        result[key] = value
    return result


def _reject_nonstandard_constant(value: str) -> None:
    raise TraceFormatError(f"JSON contains non-standard number {value}")
