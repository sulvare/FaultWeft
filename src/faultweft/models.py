"""Core, provider-independent data models for agent execution traces."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import StrEnum
from itertools import islice
import json
from math import isfinite
from typing import TYPE_CHECKING, Any, NoReturn, SupportsIndex, cast, overload
from uuid import uuid4

if TYPE_CHECKING:
    from faultweft.redaction import RedactionPolicy

MAX_EVENT_PAYLOAD_BYTES = 1024 * 1024
MAX_EVENT_PAYLOAD_DEPTH = 64
MAX_TRACE_EVENTS = 10_000
MAX_TRACE_PAYLOAD_BYTES = 10 * 1024 * 1024
TRACE_SCHEMA_VERSION = "1.0"
_AUTO_TRACE_ID = object()


def _auto_trace_id() -> str:
    return cast(str, _AUTO_TRACE_ID)


class EventKind(StrEnum):
    """Kinds of observable events emitted during an agent run."""

    RUN_STARTED = "run_started"
    MODEL_REQUEST = "model_request"
    MODEL_RESPONSE = "model_response"
    AGENT_MESSAGE = "agent_message"
    STATE_TRANSITION = "state_transition"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    ERROR = "error"
    EXCEPTION = "exception"
    TIMEOUT = "timeout"
    RETRY = "retry"
    HUMAN_APPROVAL = "human_approval"
    HUMAN_REJECTION = "human_rejection"
    SIDE_EFFECT_INTENT = "side_effect_intent"
    SIDE_EFFECT_OUTCOME = "side_effect_outcome"
    RUN_FINISHED = "run_finished"


class _PayloadValidationError(ValueError):
    """Raised when an event payload cannot be represented as JSON data."""


class _FrozenDict(dict[str, Any]):
    """A dict-compatible payload container that blocks normal mutation."""

    @staticmethod
    def _deny_mutation(*args: Any, **kwargs: Any) -> NoReturn:
        raise TypeError("event payload containers are read-only")

    def __setitem__(self, key: str, value: Any) -> None:
        self._deny_mutation()

    def __delitem__(self, key: str) -> None:
        self._deny_mutation()

    def clear(self) -> None:
        self._deny_mutation()

    def pop(self, key: str, default: Any = None) -> Any:
        self._deny_mutation()

    def popitem(self) -> tuple[str, Any]:
        self._deny_mutation()

    def setdefault(self, key: str, default: Any = None) -> Any:
        self._deny_mutation()

    def update(self, *args: Any, **kwargs: Any) -> None:
        self._deny_mutation()

    def __ior__(self, other: Any) -> _FrozenDict:  # type: ignore[override, misc]
        self._deny_mutation()


class _FrozenList(list[Any]):
    """A list-compatible payload container that blocks normal mutation."""

    @staticmethod
    def _deny_mutation(*args: Any, **kwargs: Any) -> NoReturn:
        raise TypeError("event payload containers are read-only")

    @overload
    def __setitem__(self, index: SupportsIndex, value: Any) -> None: ...

    @overload
    def __setitem__(
        self,
        index: slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None],
        value: Iterable[Any],
    ) -> None: ...

    def __setitem__(
        self,
        index: SupportsIndex
        | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None],
        value: Any,
    ) -> None:
        self._deny_mutation()

    def __delitem__(
        self,
        index: SupportsIndex
        | slice[SupportsIndex | None, SupportsIndex | None, SupportsIndex | None],
    ) -> None:
        self._deny_mutation()

    def append(self, value: Any) -> None:
        self._deny_mutation()

    def clear(self) -> None:
        self._deny_mutation()

    def extend(self, values: Iterable[Any]) -> None:
        self._deny_mutation()

    def insert(self, index: SupportsIndex, value: Any) -> None:
        self._deny_mutation()

    def pop(self, index: SupportsIndex = -1) -> Any:
        self._deny_mutation()

    def remove(self, value: Any) -> None:
        self._deny_mutation()

    def reverse(self) -> None:
        self._deny_mutation()

    def sort(self, *, key: Any = None, reverse: bool = False) -> None:
        self._deny_mutation()

    def __iadd__(self, values: Iterable[Any]) -> _FrozenList:  # type: ignore[misc]
        self._deny_mutation()

    def __imul__(self, count: SupportsIndex) -> _FrozenList:
        self._deny_mutation()


def _copy_json_payload(payload: dict[str, Any], *, freeze: bool = True) -> dict[str, Any]:
    """Copy JSON containers without invoking copy hooks on arbitrary objects."""
    copied: dict[str, Any] = _FrozenDict() if freeze else {}
    active_containers = {id(payload)}
    stack: list[tuple[object, dict[str, Any] | list[Any], Iterator[Any], bool, int, int]] = [
        (payload, copied, iter(dict.items(payload)), True, 1, 0)
    ]
    serialized_size = 2  # The root payload is a JSON object: {}.

    while stack:
        source, target, items, is_mapping, depth, child_count = stack[-1]
        try:
            if is_mapping:
                key, value = next(items)
                if type(key) is not str:
                    raise _PayloadValidationError("payload object keys must be strings")
                added_size = (1 if child_count else 0) + _json_scalar_size(key) + 1
            else:
                key = None
                value = next(items)
                added_size = 1 if child_count else 0
        except StopIteration:
            active_containers.remove(id(source))
            stack.pop()
            continue

        serialized_size += added_size
        _check_payload_size(serialized_size)
        stack[-1] = (source, target, items, is_mapping, depth, child_count + 1)

        child_iterator: Iterator[Any] | None = None
        child_is_mapping = False
        child_source: object | None = None
        if value is None or type(value) in (bool, int, str):
            child_copy = value
            serialized_size += _json_scalar_size(value)
        elif type(value) is float:
            child_copy = value
            serialized_size += _json_scalar_size(value)
        elif isinstance(value, dict):
            if depth >= MAX_EVENT_PAYLOAD_DEPTH:
                raise _PayloadValidationError(
                    f"payload exceeds the {MAX_EVENT_PAYLOAD_DEPTH}-level nesting limit"
                )
            child_source = value
            if id(child_source) in active_containers:
                raise _PayloadValidationError("payload must not contain recursive containers")
            child_copy = _FrozenDict() if freeze else {}
            child_iterator = iter(dict.items(value))
            child_is_mapping = True
            serialized_size += 2
        elif isinstance(value, list):
            if depth >= MAX_EVENT_PAYLOAD_DEPTH:
                raise _PayloadValidationError(
                    f"payload exceeds the {MAX_EVENT_PAYLOAD_DEPTH}-level nesting limit"
                )
            child_source = value
            if id(child_source) in active_containers:
                raise _PayloadValidationError("payload must not contain recursive containers")
            child_copy = _FrozenList() if freeze else []
            child_iterator = iter(list.__iter__(value))
            serialized_size += 2
        else:
            raise _PayloadValidationError("payload values must be JSON-compatible")
        _check_payload_size(serialized_size)

        if isinstance(target, dict):
            if key is None:
                raise _PayloadValidationError("payload object keys must be strings")
            dict.__setitem__(target, key, child_copy)
        else:
            if key is not None:
                raise _PayloadValidationError("payload object keys must be strings")
            list.append(target, child_copy)

        if child_source is not None:
            child_id = id(child_source)
            if child_id in active_containers:
                raise _PayloadValidationError("payload must not contain recursive containers")
            active_containers.add(child_id)
            assert child_iterator is not None
            stack.append(
                (
                    child_source,
                    child_copy,
                    child_iterator,
                    child_is_mapping,
                    depth + 1,
                    0,
                )
            )

    return copied


def _json_scalar_size(value: object) -> int:
    if value is None:
        return 4
    if type(value) is bool:
        return 4 if value else 5
    if type(value) is int:
        try:
            return len(str(value))
        except ValueError as exc:
            raise _PayloadValidationError("payload integer is too large") from exc
    if type(value) is float:
        if not isfinite(value):
            raise _PayloadValidationError("payload numbers must be finite")
        return len(json.dumps(value, allow_nan=False).encode("ascii"))
    if type(value) is str:
        if len(value) > MAX_EVENT_PAYLOAD_BYTES:
            raise _PayloadValidationError(
                f"payload exceeds the {MAX_EVENT_PAYLOAD_BYTES}-byte limit"
            )
        try:
            return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise _PayloadValidationError("payload strings must be valid UTF-8") from exc
    raise _PayloadValidationError("payload values must be JSON-compatible")


def _check_payload_size(serialized_size: int) -> None:
    if serialized_size > MAX_EVENT_PAYLOAD_BYTES:
        raise _PayloadValidationError(f"payload exceeds the {MAX_EVENT_PAYLOAD_BYTES}-byte limit")


def _compact_json_payload_size(payload: dict[str, Any]) -> int:
    """Return the validated compact UTF-8 JSON size of one payload object."""
    copied = _copy_json_payload(payload, freeze=False)
    try:
        return len(
            json.dumps(
                copied,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise _PayloadValidationError("payload values must be JSON-compatible") from exc


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """One observable event in an agent execution trace.

    The payload is intentionally provider-neutral. Avoid putting secrets or
    personal/customer data into event payloads.
    """

    run_id: str
    step_index: int
    kind: EventKind
    timestamp: datetime
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: str = field(default_factory=lambda: uuid4().hex)
    correlation_id: str | None = None
    trace_id: str | None = None
    source: str | None = None
    parent_event_id: str | None = None
    duration_ms: int | float | None = None
    status: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ValueError("run_id must be a non-empty string")
        if type(self.step_index) is not int or self.step_index < 0:
            raise ValueError("step_index must be a non-negative integer")
        if not isinstance(self.kind, EventKind):
            raise ValueError("kind must be an EventKind")
        if not isinstance(self.timestamp, datetime):
            raise ValueError("timestamp must be a datetime")
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        if not isinstance(self.payload, dict):
            raise ValueError("payload must be an object")
        object.__setattr__(self, "payload", _copy_json_payload(self.payload))
        if not isinstance(self.event_id, str) or not self.event_id.strip():
            raise ValueError("event_id must be a non-empty string")
        if self.correlation_id is not None and (
            not isinstance(self.correlation_id, str) or not self.correlation_id.strip()
        ):
            raise ValueError("correlation_id must be a non-empty string when provided")
        if self.trace_id is not None and (
            not isinstance(self.trace_id, str) or not self.trace_id.strip()
        ):
            raise ValueError("trace_id must be a non-empty string when provided")
        if self.source is not None and (
            not isinstance(self.source, str) or not self.source.strip()
        ):
            raise ValueError("source must be a non-empty string when provided")
        if self.parent_event_id is not None and (
            not isinstance(self.parent_event_id, str) or not self.parent_event_id.strip()
        ):
            raise ValueError("parent_event_id must be a non-empty string when provided")
        if self.duration_ms is not None and (
            type(self.duration_ms) not in (int, float)
            or not isfinite(self.duration_ms)
            or self.duration_ms < 0
        ):
            raise ValueError("duration_ms must be a finite non-negative number when provided")
        if self.status is not None and (
            not isinstance(self.status, str) or not self.status.strip()
        ):
            raise ValueError("status must be a non-empty string when provided")


@dataclass(frozen=True, slots=True)
class Trace:
    """An ordered collection of events belonging to one agent run."""

    run_id: str
    events: tuple[AgentEvent, ...]
    trace_id: str = field(default_factory=_auto_trace_id)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    metadata: dict[str, Any] = field(default_factory=dict)
    schema_version: str = TRACE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ValueError("run_id must be a non-empty string")
        automatic_trace_id = self.trace_id is _AUTO_TRACE_ID
        if not automatic_trace_id and (
            not isinstance(self.trace_id, str) or not self.trace_id.strip()
        ):
            raise ValueError("trace_id must be a non-empty string")
        if self.schema_version != TRACE_SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {TRACE_SCHEMA_VERSION!r}")
        if not isinstance(self.created_at, datetime):
            raise ValueError("created_at must be a datetime")
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware")
        if not isinstance(self.metadata, dict):
            raise ValueError("metadata must be an object")
        object.__setattr__(self, "metadata", _copy_json_payload(self.metadata))
        total_payload_bytes = _compact_json_payload_size(self.metadata)
        if isinstance(self.events, (str, bytes)):
            raise ValueError("events must be a collection of AgentEvent values")
        try:
            events = tuple(islice(iter(self.events), MAX_TRACE_EVENTS + 1))
        except TypeError as exc:
            raise ValueError("events must be a collection of AgentEvent values") from exc
        if not events:
            raise ValueError("trace must contain at least one event")
        if len(events) > MAX_TRACE_EVENTS:
            raise ValueError(f"trace exceeds the {MAX_TRACE_EVENTS}-event limit")
        if any(not isinstance(event, AgentEvent) for event in events):
            raise ValueError("events must contain only AgentEvent values")
        if automatic_trace_id:
            inherited_ids = {event.trace_id for event in events if event.trace_id is not None}
            if len(inherited_ids) > 1:
                raise ValueError("all events must belong to the same trace trace_id")
            inherited_trace_id = next(iter(inherited_ids), uuid4().hex)
            object.__setattr__(self, "trace_id", inherited_trace_id)
        normalized_events: list[AgentEvent] = []
        for event in events:
            if event.trace_id is None:
                event = replace(event, trace_id=self.trace_id)
            elif event.trace_id != self.trace_id:
                raise ValueError("all events must belong to the trace trace_id")
            normalized_events.append(event)
        events = tuple(normalized_events)
        object.__setattr__(self, "events", events)

        previous_step = -1
        event_ids: set[str] = set()
        for event in events:
            if event.run_id != self.run_id:
                raise ValueError("all events must belong to the trace run_id")
            if event.step_index <= previous_step:
                raise ValueError("event step_index values must be strictly increasing")
            if event.event_id in event_ids:
                raise ValueError("event_id values must be unique within a trace")
            if event.parent_event_id is not None and event.parent_event_id not in event_ids:
                raise ValueError("parent_event_id must reference an earlier event in the trace")
            total_payload_bytes += _compact_json_payload_size(event.payload)
            if total_payload_bytes > MAX_TRACE_PAYLOAD_BYTES:
                raise ValueError(
                    f"trace payload data exceeds the {MAX_TRACE_PAYLOAD_BYTES}-byte limit"
                )
            previous_step = event.step_index
            event_ids.add(event.event_id)

    def to_dict(self, *, policy: RedactionPolicy | None = None) -> dict[str, Any]:
        """Return the versioned, redacted wire representation of this trace."""
        from faultweft.serialization import trace_to_dict

        return trace_to_dict(self, policy=policy)

    @classmethod
    def from_dict(cls, data: object) -> Trace:
        """Validate and migrate a supported wire representation to the current model."""
        from faultweft.serialization import trace_from_dict

        return trace_from_dict(data)
