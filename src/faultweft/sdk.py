"""Small local helpers for recording FaultWeft trace events."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType
from typing import Any, Callable, Mapping
from uuid import uuid4

from faultweft.models import (
    AgentEvent,
    EventKind,
    MAX_TRACE_EVENTS,
    MAX_TRACE_PAYLOAD_BYTES,
    Trace,
    _PayloadValidationError,
    _compact_json_payload_size,
    _copy_json_payload,
)
from faultweft.ingest.files import _JsonlTraceSessionWriter
from faultweft.redaction import RedactionPolicy
from faultweft.serialization import TraceFormatError, trace_to_dict


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TraceRecorder:
    """Record validated events in memory and return snapshots of the trace."""

    __slots__ = (
        "_run_id",
        "_trace_id",
        "_created_at",
        "_metadata",
        "_payload_bytes",
        "_clock",
        "_events",
        "_finished",
    )

    def __init__(
        self,
        run_id: str,
        *,
        trace_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id must be a non-empty string")
        if not callable(clock):
            raise ValueError("clock must be callable")
        if trace_id is not None and (not isinstance(trace_id, str) or not trace_id.strip()):
            raise ValueError("trace_id must be a non-empty string")
        if metadata is not None and not isinstance(metadata, Mapping):
            raise TypeError("metadata must be a mapping or None")
        self._run_id = run_id
        self._trace_id = trace_id or uuid4().hex
        self._created_at = _utc_now()
        try:
            self._metadata = _copy_json_payload(dict(metadata) if metadata is not None else {})
            self._payload_bytes = _compact_json_payload_size(self._metadata)
        except _PayloadValidationError as exc:
            raise TraceFormatError(f"trace.metadata {exc}") from exc
        self._clock = clock
        self._events: list[AgentEvent] = []
        self._finished = False

    def record(
        self,
        kind: EventKind,
        payload: Mapping[str, Any] | None = None,
        *,
        correlation_id: str | None = None,
        source: str | None = None,
        parent_event_id: str | None = None,
        duration_ms: int | float | None = None,
        status: str | None = None,
    ) -> AgentEvent:
        """Validate and append one event, without accepting run_finished."""
        if self._finished:
            raise RuntimeError("cannot record events after finish")
        if kind == EventKind.RUN_FINISHED:
            raise ValueError("use finish() to record run_finished")
        event = self._make_event(
            kind,
            payload,
            correlation_id=correlation_id,
            source=source,
            parent_event_id=parent_event_id,
            duration_ms=duration_ms,
            status=status,
        )
        event_size = self._check_capacity(event)
        self._validate_event(event)
        self._events.append(event)
        self._payload_bytes += event_size
        return _clone_event(event)

    def snapshot(self) -> Trace:
        """Return a detached trace containing all events recorded so far."""
        if not self._events:
            raise ValueError("cannot snapshot an empty trace")
        return self._trace(tuple(_clone_event(event) for event in self._events))

    def finish(self, payload: Mapping[str, Any] | None = None) -> Trace:
        """Append the run_finished event and return the completed trace."""
        if self._finished:
            raise RuntimeError("trace has already been finished")
        event = self._make_event(EventKind.RUN_FINISHED, payload, correlation_id=None)
        event_size = self._check_capacity(event)
        self._validate_event(event)
        self._events.append(event)
        self._payload_bytes += event_size
        self._finished = True
        return self.snapshot()

    def _make_event(
        self,
        kind: EventKind,
        payload: Mapping[str, Any] | None,
        *,
        correlation_id: str | None = None,
        source: str | None = None,
        parent_event_id: str | None = None,
        duration_ms: int | float | None = None,
        status: str | None = None,
    ) -> AgentEvent:
        if payload is None:
            copied_payload: dict[str, Any] = {}
        elif isinstance(payload, Mapping):
            copied_payload = dict(payload)
        else:
            raise TypeError("payload must be a mapping or None")
        try:
            return AgentEvent(
                run_id=self._run_id,
                step_index=len(self._events),
                kind=kind,
                timestamp=self._clock(),
                payload=copied_payload,
                correlation_id=correlation_id,
                trace_id=self._trace_id,
                source=source,
                parent_event_id=parent_event_id,
                duration_ms=duration_ms,
                status=status,
            )
        except _PayloadValidationError as exc:
            raise TraceFormatError(str(exc)) from exc

    def _validate_event(self, event: AgentEvent) -> None:
        """Use the public serializer to enforce the trace JSON contract."""
        if event.parent_event_id is not None:
            if not any(previous.event_id == event.parent_event_id for previous in self._events):
                raise TraceFormatError("event parent_event_id must reference an earlier event")
            event = AgentEvent(
                run_id=event.run_id,
                step_index=event.step_index,
                kind=event.kind,
                timestamp=event.timestamp,
                payload=event.payload,
                event_id=event.event_id,
                correlation_id=event.correlation_id,
                trace_id=event.trace_id,
                source=event.source,
                duration_ms=event.duration_ms,
                status=event.status,
            )
        trace_to_dict(self._trace((event,)))

    def _check_capacity(self, event: AgentEvent) -> int:
        if len(self._events) >= MAX_TRACE_EVENTS:
            raise TraceFormatError(f"trace exceeds the {MAX_TRACE_EVENTS}-event limit")
        event_size = _compact_json_payload_size(event.payload)
        if self._payload_bytes + event_size > MAX_TRACE_PAYLOAD_BYTES:
            raise TraceFormatError(
                f"trace payload data exceeds the {MAX_TRACE_PAYLOAD_BYTES}-byte limit"
            )
        return event_size

    def _trace(self, events: tuple[AgentEvent, ...]) -> Trace:
        return Trace(
            run_id=self._run_id,
            events=events,
            trace_id=self._trace_id,
            created_at=self._created_at,
            metadata=self._metadata,
        )


class TraceSession:
    """Record one managed run and publish a sanitized JSONL file at finish."""

    __slots__ = ("_recorder", "_writer", "_finished", "_failed")

    def __init__(
        self,
        run_id: str,
        output_path: str | Path,
        *,
        trace_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        clock: Callable[[], datetime] = _utc_now,
        policy: RedactionPolicy | None = None,
    ) -> None:
        self._recorder = TraceRecorder(
            run_id,
            trace_id=trace_id,
            metadata=metadata,
            clock=clock,
        )
        self._finished = False
        self._failed = False
        start_event = self._recorder.record(EventKind.RUN_STARTED)
        initial_trace = self._recorder.snapshot()
        self._writer = _JsonlTraceSessionWriter(
            output_path,
            initial_trace,
            policy=policy,
        )
        try:
            self._writer.append(start_event, index=0)
        except Exception:
            self._failed = True
            raise

    @property
    def finished(self) -> bool:
        """Whether finish completed without an error."""
        return self._finished

    @property
    def partial_path(self) -> Path:
        """Return the staging path, which is removed after successful finish."""
        return self._writer.partial_path

    def record(
        self,
        kind: EventKind,
        payload: Mapping[str, Any] | None = None,
        *,
        correlation_id: str | None = None,
        source: str | None = None,
        parent_event_id: str | None = None,
        duration_ms: int | float | None = None,
        status: str | None = None,
    ) -> AgentEvent:
        """Validate, retain, and write one sanitized event row to the session file."""
        self._ensure_usable()
        if kind == EventKind.RUN_STARTED:
            raise ValueError("TraceSession records run_started when the session is created")
        event = self._recorder.record(
            kind,
            payload,
            correlation_id=correlation_id,
            source=source,
            parent_event_id=parent_event_id,
            duration_ms=duration_ms,
            status=status,
        )
        try:
            self._writer.append(event, index=event.step_index)
        except Exception:
            self._failed = True
            raise
        return event

    def snapshot(self) -> Trace:
        """Return the current trace, including run_started and recorded events."""
        self._ensure_usable()
        return self._recorder.snapshot()

    def finish(self, payload: Mapping[str, Any] | None = None) -> Trace:
        """Add run_finished and atomically publish the complete JSONL file."""
        self._ensure_usable()
        if self._finished:
            raise RuntimeError("trace session has already been finished")
        trace = self._recorder.finish(payload)
        try:
            self._writer.append(trace.events[-1], index=len(trace.events) - 1)
            self._writer.finish()
        except Exception:
            self._failed = True
            raise
        self._finished = True
        return trace

    def __enter__(self) -> TraceSession:
        self._ensure_usable()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool:
        if self._finished or self._failed:
            return False
        if exc_type is None:
            self.finish()
        else:
            self.finish({"status": "failed"})
        return False

    def _ensure_usable(self) -> None:
        if self._failed:
            raise RuntimeError("trace session failed; inspect its .partial file")


def _clone_event(event: AgentEvent) -> AgentEvent:
    return AgentEvent(
        run_id=event.run_id,
        step_index=event.step_index,
        kind=event.kind,
        timestamp=event.timestamp,
        payload=event.payload,
        event_id=event.event_id,
        correlation_id=event.correlation_id,
        trace_id=event.trace_id,
        source=event.source,
        parent_event_id=event.parent_event_id,
        duration_ms=event.duration_ms,
        status=event.status,
    )
