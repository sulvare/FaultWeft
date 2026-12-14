"""Deterministic, in-memory replay of recorded tool results."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
from threading import Lock
from typing import Any

from faultweft.redaction import (
    RedactionPolicy,
    _redact_payload,
    _redacted_event_identifiers,
    _resolve_policy,
)
from faultweft.models import (
    AgentEvent,
    EventKind,
    Trace,
    _PayloadValidationError,
    _copy_json_payload,
)
from faultweft.serialization import (
    TraceFormatError,
    _trace_to_dict_unredacted,
    trace_from_dict,
)


class ReplayError(ValueError):
    """Raised when a requested call cannot be matched to one recorded result."""


@dataclass(frozen=True, slots=True)
class ReplayResult:
    """A detached, redacted result returned for one matched tool call."""

    tool_name: str
    call_event_id: str
    result_event_id: str
    correlation_id: str
    result_payload: dict[str, Any]

    def __post_init__(self) -> None:
        for name in ("tool_name", "call_event_id", "result_event_id", "correlation_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.result_payload, dict):
            raise ValueError("result_payload must be an object")
        object.__setattr__(self, "result_payload", _copy_json_payload(self.result_payload))


class TraceReplay:
    """Match sequential tool requests to recorded results without running tools.

    Tool calls use the top-level payload fields ``name`` and ``arguments``.
    Results are paired only through a unique ``correlation_id`` and must occur
    after the call and before the first ``run_finished`` event. Concurrent
    invocations on one replay session are serialized to protect its cursor.
    """

    __slots__ = (
        "_trace",
        "_tool_calls",
        "_calls_by_correlation_id",
        "_results_by_correlation_id",
        "_first_finish_step",
        "_cursor",
        "_lock",
        "_policy",
        "_safe_event_ids",
        "_safe_correlation_ids",
    )

    def __init__(
        self,
        trace: Trace,
        *,
        policy: RedactionPolicy | None = None,
    ) -> None:
        if not isinstance(trace, Trace):
            raise ReplayError("trace must be a Trace instance")
        self._policy = _resolve_policy(policy)
        try:
            self._trace = trace_from_dict(_trace_to_dict_unredacted(trace))
        except TraceFormatError as exc:
            raise ReplayError("trace is not valid for replay") from exc

        (
            self._safe_event_ids,
            self._safe_correlation_ids,
        ) = _redacted_event_identifiers(
            self._trace,
            replacement=self._policy.replacement,
        )

        tool_calls = tuple(
            event for event in self._trace.events if event.kind == EventKind.TOOL_CALL
        )
        calls_by_correlation_id: dict[str, list[AgentEvent]] = {}
        results_by_correlation_id: dict[str, list[AgentEvent]] = {}
        finish_steps: list[int] = []
        for event in self._trace.events:
            if event.kind == EventKind.RUN_FINISHED:
                finish_steps.append(event.step_index)
            elif event.kind == EventKind.TOOL_CALL and event.correlation_id is not None:
                calls_by_correlation_id.setdefault(event.correlation_id, []).append(event)
            elif event.kind == EventKind.TOOL_RESULT and event.correlation_id is not None:
                results_by_correlation_id.setdefault(event.correlation_id, []).append(event)

        self._tool_calls = tool_calls
        self._calls_by_correlation_id = calls_by_correlation_id
        self._results_by_correlation_id = results_by_correlation_id
        self._first_finish_step = min(finish_steps) if finish_steps else None
        self._cursor = 0
        self._lock = Lock()

    @property
    def remaining_calls(self) -> int:
        """Return the number of recorded tool calls that have not been replayed."""
        with self._lock:
            return len(self._tool_calls) - self._cursor

    def reset(self) -> None:
        """Allow the same trace to be replayed again from its first call."""
        with self._lock:
            self._cursor = 0

    def tool_handler(
        self,
        tool_name: str,
    ) -> Callable[[Mapping[str, Any] | None], dict[str, Any]]:
        """Return a mapping-in, recorded-payload-out handler for a test tool registry.

        The handler only calls :meth:`invoke`; it never executes the real tool.
        """
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ReplayError("tool_name must be a non-empty string")

        def handler(arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
            return self.invoke(tool_name, arguments).result_payload

        return handler

    def assert_complete(self) -> None:
        """Raise when the replay session left recorded calls unused."""
        if self.remaining_calls:
            raise ReplayError("replay did not consume all recorded tool calls")

    def invoke(
        self,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
    ) -> ReplayResult:
        """Match raw arguments in memory and return the next redacted result."""
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ReplayError("tool_name must be a non-empty string")
        if arguments is not None and not isinstance(arguments, Mapping):
            raise ReplayError("arguments must be a mapping or None")
        try:
            requested_arguments = _copy_json_payload(
                dict(arguments) if arguments is not None else {}
            )
        except _PayloadValidationError as exc:
            raise ReplayError("arguments must contain JSON-compatible values") from exc

        with self._lock:
            if self._cursor >= len(self._tool_calls):
                raise ReplayError("trace has no remaining recorded tool calls")

            call = self._tool_calls[self._cursor]
            if self._first_finish_step is not None and call.step_index >= self._first_finish_step:
                raise ReplayError("recorded tool call occurs after run_finished")
            recorded_name = call.payload.get("name")
            if not isinstance(recorded_name, str) or not recorded_name.strip():
                raise ReplayError("recorded tool call has no valid name")
            recorded_arguments = call.payload.get("arguments", {})
            if not isinstance(recorded_arguments, dict):
                raise ReplayError("recorded tool call has invalid arguments")
            if recorded_name != tool_name or not _same_json_object(
                recorded_arguments,
                requested_arguments,
            ):
                raise ReplayError("tool request does not match the next recorded call")

            correlation_id = call.correlation_id
            if correlation_id is None:
                raise ReplayError("recorded tool call has no correlation ID")
            if len(self._calls_by_correlation_id.get(correlation_id, ())) != 1:
                raise ReplayError("recorded tool call correlation ID is ambiguous")

            results = tuple(
                result
                for result in self._results_by_correlation_id.get(correlation_id, ())
                if result.step_index > call.step_index
                and (self._first_finish_step is None or result.step_index < self._first_finish_step)
            )
            if not results:
                raise ReplayError("recorded tool call has no following result")
            if len(results) != 1:
                raise ReplayError("recorded tool call has multiple following results")

            result = results[0]
            replay_result = ReplayResult(
                tool_name=recorded_name,
                call_event_id=self._safe_event_ids[call.event_id],
                result_event_id=self._safe_event_ids[result.event_id],
                correlation_id=self._safe_correlation_ids[correlation_id],
                result_payload=_redact_payload(result.payload, policy=self._policy),
            )
            self._cursor += 1
            return replay_result


def _same_json_object(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Compare JSON objects canonically so booleans do not match integers."""
    try:
        left_copy = _copy_json_payload(left, freeze=False)
        right_copy = _copy_json_payload(right, freeze=False)
        left_json = json.dumps(
            left_copy,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        right_json = json.dumps(
            right_copy,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise ReplayError("tool arguments are not valid JSON objects") from exc
    return left_json == right_json
