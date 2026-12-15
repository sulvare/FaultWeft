"""Small deterministic analysis rules for validated traces."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from hashlib import sha256
import json
import math
from types import MappingProxyType
from typing import Mapping, cast

from faultweft.models import AgentEvent, EventKind, Trace
from faultweft.redaction import redact_trace
from faultweft.serialization import TraceFormatError, trace_to_dict

ERROR_EVENT_RULE_ID = "explicit-error-event"
ERROR_EVENT_RULE_VERSION = 1
FAILED_TOOL_RESULT_RULE_ID = "failed-tool-result"
FAILED_TOOL_RESULT_RULE_VERSION = 1
MISSING_TOOL_RESULT_RULE_ID = "missing-tool-result"
MISSING_TOOL_RESULT_RULE_VERSION = 1
EVENT_AFTER_RUN_FINISHED_RULE_ID = "event-after-run-finished"
EVENT_AFTER_RUN_FINISHED_RULE_VERSION = 1
DUPLICATE_RUN_FINISHED_RULE_ID = "duplicate-run-finished"
DUPLICATE_RUN_FINISHED_RULE_VERSION = 1
TOOL_RESULT_WITHOUT_CALL_RULE_ID = "tool-result-without-call"
TOOL_RESULT_WITHOUT_CALL_RULE_VERSION = 1
REPEATED_FAILED_TOOL_CALL_RULE_ID = "repeated-failed-tool-call"
REPEATED_FAILED_TOOL_CALL_RULE_VERSION = 1
DECLARED_TOOL_SEQUENCE_RULE_ID = "declared-tool-sequence"
DECLARED_TOOL_SEQUENCE_RULE_VERSION = 1
UNKNOWN_TOOL_RULE_ID = "unknown-tool"
UNKNOWN_TOOL_RULE_VERSION = 1
REQUIRED_TOOL_ARGUMENTS_RULE_ID = "required-tool-arguments"
REQUIRED_TOOL_ARGUMENTS_RULE_VERSION = 1
TOOL_ARGUMENT_TYPES_RULE_ID = "tool-argument-types"
TOOL_ARGUMENT_TYPES_RULE_VERSION = 1
TOOL_ARGUMENT_VALUES_RULE_ID = "tool-argument-values"
TOOL_ARGUMENT_VALUES_RULE_VERSION = 1
TOOL_ARGUMENT_RANGES_RULE_ID = "tool-argument-ranges"
TOOL_ARGUMENT_RANGES_RULE_VERSION = 1


def _has_unique_call_correlation(
    event: AgentEvent,
    calls_by_correlation_id: Mapping[str, list[AgentEvent]],
) -> bool:
    correlation_id = event.correlation_id
    return correlation_id is not None and len(calls_by_correlation_id.get(correlation_id, ())) == 1


TOOL_RESULT_BEFORE_TOOL_RULE_ID = "tool-result-before-tool"
TOOL_RESULT_BEFORE_TOOL_RULE_VERSION = 1
TOOL_RESULT_STATUS_BEFORE_TOOL_RULE_ID = "tool-result-status-before-tool"
TOOL_RESULT_STATUS_BEFORE_TOOL_RULE_VERSION = 1
TOOL_PRECEDENCE_RULE_ID = "declared-tool-precedence"
TOOL_PRECEDENCE_RULE_VERSION = 1
_FAILED_STATUSES = frozenset({"error", "failed", "failure"})
_JSON_ARGUMENT_TYPES = frozenset(
    {"array", "boolean", "integer", "null", "number", "object", "string"}
)


class TraceAnalysisError(ValueError):
    """Raised when analysis input is not a valid FaultWeft Trace."""


class FindingSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class EventEvidence:
    """A reference to the event that caused a deterministic finding."""

    event_id: str
    step_index: int


@dataclass(frozen=True, slots=True)
class ToolSequenceInvariant:
    """An explicitly configured exact order of tool names for a completed run."""

    invariant_id: str
    expected_tools: tuple[str, ...]

    def __post_init__(self) -> None:
        _validate_invariant_id(self.invariant_id)
        if isinstance(self.expected_tools, str):
            raise ValueError("expected_tools must be a sequence of tool names")
        try:
            tools = tuple(self.expected_tools)
        except TypeError as exc:
            raise ValueError("expected_tools must be a sequence of tool names") from exc
        if any(not isinstance(tool, str) or not tool.strip() for tool in tools):
            raise ValueError("expected tool names must be non-empty strings")
        object.__setattr__(self, "expected_tools", tools)


@dataclass(frozen=True, slots=True)
class KnownToolsInvariant:
    """Flag tool calls whose exact names are not in an explicit allowlist."""

    invariant_id: str
    known_tools: frozenset[str]

    def __post_init__(self) -> None:
        _validate_invariant_id(self.invariant_id)
        if isinstance(self.known_tools, str):
            raise ValueError("known_tools must be a collection of tool names")
        try:
            tools = frozenset(self.known_tools)
        except TypeError as exc:
            raise ValueError("known_tools must be a collection of tool names") from exc
        if not tools or any(not isinstance(tool, str) or not tool.strip() for tool in tools):
            raise ValueError("known_tools must contain non-empty tool names")
        object.__setattr__(self, "known_tools", frozenset(tool.strip() for tool in tools))


@dataclass(frozen=True, slots=True)
class ToolArgumentsInvariant:
    """Top-level argument names required for calls to one named tool."""

    invariant_id: str
    tool_name: str
    required_arguments: frozenset[str]

    def __post_init__(self) -> None:
        _validate_invariant_id(self.invariant_id)
        if not isinstance(self.tool_name, str) or not self.tool_name.strip():
            raise ValueError("tool_name must be a non-empty string")
        if isinstance(self.required_arguments, str):
            raise ValueError("required_arguments must be a collection of names")
        try:
            names = frozenset(self.required_arguments)
        except TypeError as exc:
            raise ValueError("required_arguments must be a collection of names") from exc
        if not names or any(not isinstance(name, str) or not name.strip() for name in names):
            raise ValueError("required_arguments must contain non-empty names")
        object.__setattr__(self, "required_arguments", names)


@dataclass(frozen=True, slots=True)
class ToolArgumentTypesInvariant:
    """Expected JSON value types for top-level arguments of one named tool."""

    invariant_id: str
    tool_name: str
    argument_types: Mapping[str, str]

    def __post_init__(self) -> None:
        _validate_invariant_id(self.invariant_id)
        if not isinstance(self.tool_name, str) or not self.tool_name.strip():
            raise ValueError("tool_name must be a non-empty string")
        if not isinstance(self.argument_types, Mapping) or not self.argument_types:
            raise ValueError("argument_types must be a non-empty mapping")
        types = dict(self.argument_types)
        if any(
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(value_type, str)
            or value_type not in _JSON_ARGUMENT_TYPES
            for name, value_type in types.items()
        ):
            raise ValueError("argument_types must map non-empty names to JSON types")
        object.__setattr__(self, "argument_types", MappingProxyType(types))


@dataclass(frozen=True, slots=True)
class ToolPrecedenceInvariant:
    """Require every dependent tool call to have a prior prerequisite call."""

    invariant_id: str
    prerequisite_tool: str
    dependent_tool: str

    def __post_init__(self) -> None:
        _validate_invariant_id(self.invariant_id)
        if not isinstance(self.prerequisite_tool, str) or not self.prerequisite_tool.strip():
            raise ValueError("prerequisite_tool must be a non-empty string")
        if not isinstance(self.dependent_tool, str) or not self.dependent_tool.strip():
            raise ValueError("dependent_tool must be a non-empty string")
        prerequisite = self.prerequisite_tool.strip()
        dependent = self.dependent_tool.strip()
        if prerequisite == dependent:
            raise ValueError("prerequisite_tool and dependent_tool must differ")
        object.__setattr__(self, "prerequisite_tool", prerequisite)
        object.__setattr__(self, "dependent_tool", dependent)


@dataclass(frozen=True, slots=True)
class ToolArgumentValuesInvariant:
    """Allowed exact string values for configured top-level tool arguments."""

    invariant_id: str
    tool_name: str
    allowed_values: Mapping[str, frozenset[str]]

    def __post_init__(self) -> None:
        _validate_invariant_id(self.invariant_id)
        if not isinstance(self.tool_name, str) or not self.tool_name.strip():
            raise ValueError("tool_name must be a non-empty string")
        if not isinstance(self.allowed_values, Mapping) or not self.allowed_values:
            raise ValueError("allowed_values must be a non-empty mapping")

        tool_name = self.tool_name.strip()
        frozen_values: dict[str, frozenset[str]] = {}
        for name, raw_values in self.allowed_values.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("allowed_values must use non-empty argument names")
            normalized_name = name.strip()
            if normalized_name in frozen_values:
                raise ValueError("allowed_values argument names must be unique after trimming")
            if isinstance(raw_values, str):
                raise ValueError("each allowed value set must be a collection of strings")
            try:
                values = frozenset(raw_values)
            except TypeError as exc:
                raise ValueError("each allowed value set must be a collection of strings") from exc
            if not values or any(not isinstance(value, str) for value in values):
                raise ValueError("each allowed value set must contain strings")
            frozen_values[normalized_name] = values

        object.__setattr__(self, "tool_name", tool_name)
        object.__setattr__(self, "allowed_values", MappingProxyType(frozen_values))


@dataclass(frozen=True, slots=True)
class ToolArgumentRangesInvariant:
    """Inclusive numeric ranges for configured top-level tool arguments."""

    invariant_id: str
    tool_name: str
    argument_ranges: Mapping[str, tuple[int | float | None, int | float | None]]

    def __post_init__(self) -> None:
        _validate_invariant_id(self.invariant_id)
        if not isinstance(self.tool_name, str) or not self.tool_name.strip():
            raise ValueError("tool_name must be a non-empty string")
        if not isinstance(self.argument_ranges, Mapping) or not self.argument_ranges:
            raise ValueError("argument_ranges must be a non-empty mapping")

        tool_name = self.tool_name.strip()
        frozen_ranges: dict[str, tuple[int | float | None, int | float | None]] = {}
        for name, raw_bounds in self.argument_ranges.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("argument_ranges must use non-empty argument names")
            normalized_name = name.strip()
            if normalized_name in frozen_ranges:
                raise ValueError("argument_ranges names must be unique after trimming")
            if not isinstance(raw_bounds, tuple) or len(raw_bounds) != 2:
                raise ValueError("each argument range must be a (lower, upper) pair")
            lower, upper = raw_bounds
            for bound in (lower, upper):
                if bound is not None and (
                    type(bound) not in (int, float)
                    or (type(bound) is float and not math.isfinite(bound))
                ):
                    raise ValueError("range bounds must be finite numbers or None")
            if lower is None and upper is None:
                raise ValueError("each argument range must have at least one bound")
            if lower is not None and upper is not None and lower > upper:
                raise ValueError("range lower bound must not exceed upper bound")
            frozen_ranges[normalized_name] = (lower, upper)

        object.__setattr__(self, "tool_name", tool_name)
        object.__setattr__(self, "argument_ranges", MappingProxyType(frozen_ranges))


@dataclass(frozen=True, slots=True)
class ToolResultBeforeToolInvariant:
    """Require a correlated prerequisite result before a dependent tool call."""

    invariant_id: str
    prerequisite_tool: str
    dependent_tool: str

    def __post_init__(self) -> None:
        _validate_invariant_id(self.invariant_id)
        if not isinstance(self.prerequisite_tool, str) or not self.prerequisite_tool.strip():
            raise ValueError("prerequisite_tool must be a non-empty string")
        if not isinstance(self.dependent_tool, str) or not self.dependent_tool.strip():
            raise ValueError("dependent_tool must be a non-empty string")
        prerequisite = self.prerequisite_tool.strip()
        dependent = self.dependent_tool.strip()
        if prerequisite == dependent:
            raise ValueError("prerequisite_tool and dependent_tool must differ")
        object.__setattr__(self, "prerequisite_tool", prerequisite)
        object.__setattr__(self, "dependent_tool", dependent)


@dataclass(frozen=True, slots=True)
class ToolResultStatusBeforeToolInvariant:
    """Require a correlated prerequisite result with a configured status."""

    invariant_id: str
    prerequisite_tool: str
    dependent_tool: str
    expected_status: str

    def __post_init__(self) -> None:
        _validate_invariant_id(self.invariant_id)
        if not isinstance(self.prerequisite_tool, str) or not self.prerequisite_tool.strip():
            raise ValueError("prerequisite_tool must be a non-empty string")
        if not isinstance(self.dependent_tool, str) or not self.dependent_tool.strip():
            raise ValueError("dependent_tool must be a non-empty string")
        if not isinstance(self.expected_status, str) or not self.expected_status.strip():
            raise ValueError("expected_status must be a non-empty string")
        prerequisite = self.prerequisite_tool.strip()
        dependent = self.dependent_tool.strip()
        if prerequisite == dependent:
            raise ValueError("prerequisite_tool and dependent_tool must differ")
        object.__setattr__(self, "prerequisite_tool", prerequisite)
        object.__setattr__(self, "dependent_tool", dependent)
        object.__setattr__(self, "expected_status", self.expected_status.strip())


TraceInvariant = (
    ToolSequenceInvariant
    | KnownToolsInvariant
    | ToolArgumentsInvariant
    | ToolArgumentTypesInvariant
    | ToolPrecedenceInvariant
    | ToolArgumentValuesInvariant
    | ToolArgumentRangesInvariant
    | ToolResultBeforeToolInvariant
    | ToolResultStatusBeforeToolInvariant
)


@dataclass(frozen=True, slots=True)
class Finding:
    """A reviewable analysis result with references to its source events."""

    finding_id: str
    run_id: str
    rule_id: str
    rule_version: int
    category: str
    severity: FindingSeverity
    summary: str
    evidence: tuple[EventEvidence, ...]
    confidence: str
    deterministic: bool
    limitations: str


def analyze_trace(
    trace: Trace,
    *,
    invariants: Iterable[TraceInvariant] = (),
) -> tuple[Finding, ...]:
    """Report explicit error markers without exposing trace payloads."""
    if not isinstance(trace, Trace):
        raise TraceAnalysisError("trace must be a Trace instance")
    try:
        selected_invariants = tuple(invariants)
    except TypeError as exc:
        raise TraceAnalysisError("invariants must be a collection") from exc
    if any(
        not isinstance(
            item,
            (
                ToolSequenceInvariant,
                KnownToolsInvariant,
                ToolArgumentsInvariant,
                ToolArgumentTypesInvariant,
                ToolPrecedenceInvariant,
                ToolArgumentValuesInvariant,
                ToolArgumentRangesInvariant,
                ToolResultBeforeToolInvariant,
                ToolResultStatusBeforeToolInvariant,
            ),
        )
        for item in selected_invariants
    ):
        raise TraceAnalysisError("each invariant must be a supported trace invariant")
    invariant_ids = [item.invariant_id for item in selected_invariants]
    if len(set(invariant_ids)) != len(invariant_ids):
        raise TraceAnalysisError("invariant IDs must be unique")
    try:
        trace_to_dict(trace)
    except TraceFormatError as exc:
        raise TraceAnalysisError("trace payload is not valid JSON data") from exc

    findings: list[Finding] = []
    run_finished = next(
        (event for event in reversed(trace.events) if event.kind == EventKind.RUN_FINISHED),
        None,
    )
    call_counts_by_correlation_id: dict[str, int] = {}
    calls_by_correlation_id: dict[str, list[AgentEvent]] = {}
    result_steps_by_correlation_id: dict[str, list[int]] = {}
    for event in trace.events:
        if event.correlation_id is None:
            continue
        if event.kind == EventKind.TOOL_CALL:
            call_counts_by_correlation_id[event.correlation_id] = (
                call_counts_by_correlation_id.get(event.correlation_id, 0) + 1
            )
            calls_by_correlation_id.setdefault(event.correlation_id, []).append(event)
        elif event.kind == EventKind.TOOL_RESULT:
            result_steps_by_correlation_id.setdefault(event.correlation_id, []).append(
                event.step_index
            )

    for event in trace.events:
        if event.kind == EventKind.ERROR:
            findings.append(
                _make_finding(
                    run_id=trace.run_id,
                    event=event,
                    rule_id=ERROR_EVENT_RULE_ID,
                    rule_version=ERROR_EVENT_RULE_VERSION,
                    category="explicit_error",
                    summary="The trace contains an explicit error event.",
                    limitations=(
                        "The rule confirms that an error marker was recorded; it does not "
                        "identify the root cause or prove that the task failed."
                    ),
                )
            )
        elif event.kind == EventKind.TOOL_RESULT and _has_failed_status(event):
            findings.append(
                _make_finding(
                    run_id=trace.run_id,
                    event=event,
                    rule_id=FAILED_TOOL_RESULT_RULE_ID,
                    rule_version=FAILED_TOOL_RESULT_RULE_VERSION,
                    category="tool_error",
                    summary="A tool result reports a failure.",
                    limitations=(
                        "The rule trusts the top-level status marker; it does not "
                        "inspect tool output or determine the root cause."
                    ),
                )
            )
        elif (
            event.kind == EventKind.TOOL_CALL
            and event.correlation_id is not None
            and call_counts_by_correlation_id.get(event.correlation_id) == 1
            and run_finished is not None
            and event.step_index < run_finished.step_index
        ):
            result_steps = result_steps_by_correlation_id.get(event.correlation_id, ())
            has_correlated_result = any(
                event.step_index < result_step < run_finished.step_index
                for result_step in result_steps
            )
            if not has_correlated_result:
                findings.append(
                    _make_finding(
                        run_id=trace.run_id,
                        event=event,
                        related_events=(run_finished,),
                        rule_id=MISSING_TOOL_RESULT_RULE_ID,
                        rule_version=MISSING_TOOL_RESULT_RULE_VERSION,
                        category="missing_tool_result",
                        severity=FindingSeverity.WARNING,
                        confidence="medium",
                        summary="A completed run has a tool call without a correlated result.",
                        limitations=(
                            "This rule checks only tool calls with a unique correlation_id "
                            "in a trace with a run_finished event. A tool_result must use "
                            "the same correlation_id and occur after the call."
                        ),
                    )
                )
    findings.extend(_repeated_failed_tool_findings(trace))
    findings.extend(_tool_sequence_findings(trace, selected_invariants))
    findings.extend(_unknown_tool_findings(trace, selected_invariants))
    findings.extend(_tool_precedence_findings(trace, selected_invariants))
    findings.extend(_tool_argument_findings(trace, selected_invariants))
    findings.extend(_tool_argument_type_findings(trace, selected_invariants))
    findings.extend(_tool_argument_value_findings(trace, selected_invariants))
    findings.extend(_tool_argument_range_findings(trace, selected_invariants))
    findings.extend(_tool_result_before_tool_findings(trace, selected_invariants))
    findings.extend(_tool_result_status_before_tool_findings(trace, selected_invariants))
    findings.extend(_trace_lifecycle_findings(trace))
    findings.extend(_tool_result_without_call_findings(trace, calls_by_correlation_id))

    sanitized_trace = redact_trace(trace)
    safe_event_ids = {
        original.event_id: safe.event_id
        for original, safe in zip(trace.events, sanitized_trace.events, strict=True)
    }
    safe_findings: list[Finding] = []
    for index, finding in enumerate(findings, start=1):
        safe_evidence = tuple(
            replace(item, event_id=safe_event_ids[item.event_id]) for item in finding.evidence
        )
        identity = "\0".join(
            (
                sanitized_trace.run_id,
                finding.rule_id,
                str(finding.rule_version),
                str(index),
                *(str(item.step_index) for item in safe_evidence),
            )
        )
        safe_findings.append(
            replace(
                finding,
                finding_id="fw-" + sha256(identity.encode("utf-8")).hexdigest()[:16],
                run_id=sanitized_trace.run_id,
                evidence=safe_evidence,
            )
        )
    return tuple(safe_findings)


def _trace_lifecycle_findings(trace: Trace) -> list[Finding]:
    findings: list[Finding] = []
    first_run_finished: AgentEvent | None = None
    for event in trace.events:
        if event.kind == EventKind.RUN_FINISHED:
            if first_run_finished is None:
                first_run_finished = event
                continue
            rule_id = DUPLICATE_RUN_FINISHED_RULE_ID
            rule_version = DUPLICATE_RUN_FINISHED_RULE_VERSION
            summary = "The trace contains more than one run_finished event."
        elif first_run_finished is not None:
            rule_id = EVENT_AFTER_RUN_FINISHED_RULE_ID
            rule_version = EVENT_AFTER_RUN_FINISHED_RULE_VERSION
            summary = "The trace contains an event after run_finished."
        else:
            continue

        findings.append(
            _make_finding(
                run_id=trace.run_id,
                event=event,
                related_events=(first_run_finished,),
                rule_id=rule_id,
                rule_version=rule_version,
                category="invalid_trace_lifecycle",
                severity=FindingSeverity.ERROR,
                confidence="high",
                summary=summary,
                limitations=(
                    "This rule checks event ordering only; it does not infer whether the run "
                    "actually started or whether every tool call completed."
                ),
            )
        )
    return findings


def _tool_result_without_call_findings(
    trace: Trace,
    calls_by_correlation_id: Mapping[str, list[AgentEvent]],
) -> list[Finding]:
    findings: list[Finding] = []
    for event in trace.events:
        if event.kind != EventKind.TOOL_RESULT:
            continue

        matching_calls = (
            calls_by_correlation_id.get(event.correlation_id, ())
            if event.correlation_id is not None
            else ()
        )
        if len(matching_calls) == 1 and matching_calls[0].step_index < event.step_index:
            continue

        if not matching_calls:
            summary = "A tool result has no matching correlated tool call."
        elif len(matching_calls) > 1:
            summary = "A tool result matches more than one tool call."
        else:
            summary = "A tool result appears before its correlated tool call."

        findings.append(
            _make_finding(
                run_id=trace.run_id,
                event=event,
                related_events=tuple(matching_calls[:2]),
                rule_id=TOOL_RESULT_WITHOUT_CALL_RULE_ID,
                rule_version=TOOL_RESULT_WITHOUT_CALL_RULE_VERSION,
                category="orphan_tool_result",
                severity=FindingSeverity.WARNING,
                confidence="medium",
                summary=summary,
                limitations=(
                    "The rule matches only correlation IDs and event order; it does not compare "
                    "tool names or determine whether a result is valid."
                ),
            )
        )
    return findings


def _has_failed_status(event: AgentEvent) -> bool:
    if not isinstance(event.payload, dict):
        return False
    status = event.payload.get("status")
    return isinstance(status, str) and status.strip().casefold() in _FAILED_STATUSES


def _repeated_failed_tool_findings(trace: Trace) -> list[Finding]:
    calls_by_correlation_id: dict[str, list[AgentEvent]] = {}
    results_by_correlation_id: dict[str, list[AgentEvent]] = {}
    for event in trace.events:
        if event.correlation_id is None:
            continue
        if event.kind == EventKind.TOOL_CALL:
            calls_by_correlation_id.setdefault(event.correlation_id, []).append(event)
        elif event.kind == EventKind.TOOL_RESULT:
            results_by_correlation_id.setdefault(event.correlation_id, []).append(event)

    attempts_by_signature: dict[str, list[tuple[AgentEvent, AgentEvent]]] = {}
    for correlation_id, calls in calls_by_correlation_id.items():
        if len(calls) != 1:
            continue
        call = calls[0]
        signature = _tool_call_signature(call)
        if signature is None:
            continue
        failed_result = next(
            (
                result
                for result in results_by_correlation_id.get(correlation_id, ())
                if call.step_index < result.step_index and _has_failed_status(result)
            ),
            None,
        )
        if failed_result is not None:
            attempts_by_signature.setdefault(signature, []).append((call, failed_result))

    findings: list[Finding] = []
    for attempts in attempts_by_signature.values():
        if len(attempts) < 2:
            continue
        first_call, first_result = attempts[0]
        second_call, second_result = attempts[1]
        findings.append(
            _make_finding(
                run_id=trace.run_id,
                event=first_call,
                related_events=(first_result, second_call, second_result),
                rule_id=REPEATED_FAILED_TOOL_CALL_RULE_ID,
                rule_version=REPEATED_FAILED_TOOL_CALL_RULE_VERSION,
                category="repeated_tool_failure",
                severity=FindingSeverity.WARNING,
                confidence="medium",
                summary="The same tool name and arguments failed at least twice.",
                limitations=(
                    "The rule compares exact top-level name and arguments values and "
                    "requires two explicitly failed, correlated results. Repeated failures "
                    "do not prove an infinite retry loop or identify the root cause."
                ),
            )
        )
    return findings


def _tool_call_signature(event: AgentEvent) -> str | None:
    payload = event.payload
    if not isinstance(payload, dict):
        return None
    name = payload.get("name")
    arguments = payload.get("arguments")
    if not isinstance(name, str) or not name.strip() or not isinstance(arguments, dict):
        return None
    try:
        canonical_arguments = json.dumps(
            {"name": name, "arguments": arguments},
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError, RecursionError):
        return None
    return sha256(canonical_arguments.encode("utf-8")).hexdigest()


def _tool_sequence_findings(
    trace: Trace,
    invariants: tuple[TraceInvariant, ...],
) -> list[Finding]:
    sequence_invariants = tuple(
        item for item in invariants if isinstance(item, ToolSequenceInvariant)
    )
    if not sequence_invariants:
        return []
    run_finished = next(
        (event for event in reversed(trace.events) if event.kind == EventKind.RUN_FINISHED),
        None,
    )
    if run_finished is None:
        return []

    call_events = [event for event in trace.events if event.kind == EventKind.TOOL_CALL]
    observed_tools = [
        event.payload.get("name")
        if isinstance(event.payload, dict) and isinstance(event.payload.get("name"), str)
        else None
        for event in call_events
    ]
    findings: list[Finding] = []
    for invariant in sequence_invariants:
        expected_tools = invariant.expected_tools
        mismatch = next(
            (
                index
                for index in range(min(len(observed_tools), len(expected_tools)))
                if observed_tools[index] != expected_tools[index]
            ),
            min(len(observed_tools), len(expected_tools)),
        )
        if len(observed_tools) == len(expected_tools) and mismatch == len(expected_tools):
            continue

        evidence_event = call_events[mismatch] if mismatch < len(call_events) else run_finished
        findings.append(
            _make_finding(
                run_id=trace.run_id,
                event=evidence_event,
                rule_id=DECLARED_TOOL_SEQUENCE_RULE_ID,
                rule_version=DECLARED_TOOL_SEQUENCE_RULE_VERSION,
                identity_key=invariant.invariant_id,
                category="workflow_violation",
                severity=FindingSeverity.WARNING,
                confidence="high",
                summary=(
                    f"Tool sequence invariant '{invariant.invariant_id}' did not match "
                    f"the run at position {mismatch + 1}."
                ),
                limitations=(
                    "The rule compares only the ordered top-level payload.name values "
                    "in a completed run. It does not evaluate arguments or judge whether "
                    "the declared workflow is appropriate."
                ),
            )
        )
    return findings


def _unknown_tool_findings(
    trace: Trace,
    invariants: tuple[TraceInvariant, ...],
) -> list[Finding]:
    known_tools_invariants = tuple(
        item for item in invariants if isinstance(item, KnownToolsInvariant)
    )
    findings: list[Finding] = []
    for invariant in known_tools_invariants:
        for event in trace.events:
            if event.kind != EventKind.TOOL_CALL or not isinstance(event.payload, dict):
                continue
            tool_name = event.payload.get("name")
            if not isinstance(tool_name, str) or not tool_name.strip():
                continue
            if tool_name in invariant.known_tools:
                continue
            findings.append(
                _make_finding(
                    run_id=trace.run_id,
                    event=event,
                    rule_id=UNKNOWN_TOOL_RULE_ID,
                    rule_version=UNKNOWN_TOOL_RULE_VERSION,
                    identity_key=invariant.invariant_id,
                    category="tool_policy_violation",
                    severity=FindingSeverity.WARNING,
                    summary=(
                        f"Tool call is outside known-tools invariant '{invariant.invariant_id}'."
                    ),
                    limitations=(
                        "The rule compares exact top-level tool names only with the explicitly "
                        "configured allowlist. It does not verify a framework registry or infer "
                        "whether an unlisted tool is unsafe."
                    ),
                )
            )
    return findings


def _tool_precedence_findings(
    trace: Trace,
    invariants: tuple[TraceInvariant, ...],
) -> list[Finding]:
    precedence_invariants = tuple(
        item for item in invariants if isinstance(item, ToolPrecedenceInvariant)
    )
    if not precedence_invariants:
        return []
    run_finished = next(
        (event for event in reversed(trace.events) if event.kind == EventKind.RUN_FINISHED),
        None,
    )
    if run_finished is None:
        return []

    tool_calls = tuple(
        event
        for event in trace.events
        if event.kind == EventKind.TOOL_CALL and isinstance(event.payload, dict)
    )
    findings: list[Finding] = []
    for invariant in precedence_invariants:
        prerequisite_steps = tuple(
            event.step_index
            for event in tool_calls
            if event.payload.get("name") == invariant.prerequisite_tool
        )
        for event in tool_calls:
            if event.payload.get("name") != invariant.dependent_tool:
                continue
            if any(step < event.step_index for step in prerequisite_steps):
                continue
            findings.append(
                _make_finding(
                    run_id=trace.run_id,
                    event=event,
                    rule_id=TOOL_PRECEDENCE_RULE_ID,
                    rule_version=TOOL_PRECEDENCE_RULE_VERSION,
                    identity_key=invariant.invariant_id,
                    category="workflow_violation",
                    severity=FindingSeverity.WARNING,
                    confidence="high",
                    summary=(
                        f"Tool precedence invariant '{invariant.invariant_id}' was not met "
                        f"at step {event.step_index}."
                    ),
                    limitations=(
                        "The rule checks only whether each dependent tool call has a prior "
                        "prerequisite call in a completed run. It does not inspect tool results."
                    ),
                )
            )
    return findings


def _tool_result_before_tool_findings(
    trace: Trace,
    invariants: tuple[TraceInvariant, ...],
) -> list[Finding]:
    result_order_invariants = tuple(
        item for item in invariants if isinstance(item, ToolResultBeforeToolInvariant)
    )
    if not result_order_invariants:
        return []
    if not any(event.kind == EventKind.RUN_FINISHED for event in trace.events):
        return []

    tool_calls = tuple(
        event
        for event in trace.events
        if event.kind == EventKind.TOOL_CALL and isinstance(event.payload, dict)
    )
    calls_by_correlation_id: dict[str, list[AgentEvent]] = {}
    results_by_correlation_id: dict[str, list[int]] = {}
    for event in trace.events:
        correlation_id = event.correlation_id
        if not isinstance(correlation_id, str) or not correlation_id.strip():
            continue
        if event.kind == EventKind.TOOL_CALL:
            calls_by_correlation_id.setdefault(correlation_id, []).append(event)
        elif event.kind == EventKind.TOOL_RESULT:
            results_by_correlation_id.setdefault(correlation_id, []).append(event.step_index)

    findings: list[Finding] = []
    for invariant in result_order_invariants:
        prerequisite_calls = tuple(
            event
            for event in tool_calls
            if event.payload.get("name") == invariant.prerequisite_tool
            and _has_unique_call_correlation(event, calls_by_correlation_id)
        )
        for dependent_call in tool_calls:
            if dependent_call.payload.get("name") != invariant.dependent_tool:
                continue
            has_completed_prerequisite = any(
                prerequisite.step_index < dependent_call.step_index
                and any(
                    prerequisite.step_index < result_step < dependent_call.step_index
                    for result_step in results_by_correlation_id.get(
                        cast(str, prerequisite.correlation_id),
                        (),
                    )
                )
                for prerequisite in prerequisite_calls
            )
            if has_completed_prerequisite:
                continue
            findings.append(
                _make_finding(
                    run_id=trace.run_id,
                    event=dependent_call,
                    rule_id=TOOL_RESULT_BEFORE_TOOL_RULE_ID,
                    rule_version=TOOL_RESULT_BEFORE_TOOL_RULE_VERSION,
                    identity_key=invariant.invariant_id,
                    category="workflow_violation",
                    severity=FindingSeverity.WARNING,
                    confidence="high",
                    summary=(
                        f"Tool result order invariant '{invariant.invariant_id}' was not met "
                        f"at step {dependent_call.step_index}."
                    ),
                    limitations=(
                        "The rule requires a unique correlated prerequisite call and a result "
                        "before each dependent call. It does not evaluate result success."
                    ),
                )
            )
    return findings


def _tool_result_status_before_tool_findings(
    trace: Trace,
    invariants: tuple[TraceInvariant, ...],
) -> list[Finding]:
    status_invariants = tuple(
        item for item in invariants if isinstance(item, ToolResultStatusBeforeToolInvariant)
    )
    if not status_invariants:
        return []
    if not any(event.kind == EventKind.RUN_FINISHED for event in trace.events):
        return []

    tool_calls = tuple(
        event
        for event in trace.events
        if event.kind == EventKind.TOOL_CALL and isinstance(event.payload, dict)
    )
    calls_by_correlation_id: dict[str, list[AgentEvent]] = {}
    results_by_correlation_id: dict[str, list[AgentEvent]] = {}
    for event in trace.events:
        correlation_id = event.correlation_id
        if not isinstance(correlation_id, str) or not correlation_id.strip():
            continue
        if event.kind == EventKind.TOOL_CALL:
            calls_by_correlation_id.setdefault(correlation_id, []).append(event)
        elif event.kind == EventKind.TOOL_RESULT:
            results_by_correlation_id.setdefault(correlation_id, []).append(event)

    findings: list[Finding] = []
    for invariant in status_invariants:
        prerequisite_calls = tuple(
            event
            for event in tool_calls
            if event.payload.get("name") == invariant.prerequisite_tool
            and _has_unique_call_correlation(event, calls_by_correlation_id)
        )
        for dependent_call in tool_calls:
            if dependent_call.payload.get("name") != invariant.dependent_tool:
                continue
            has_expected_result = any(
                prerequisite.step_index < dependent_call.step_index
                and any(
                    prerequisite.step_index < result.step_index < dependent_call.step_index
                    and _matches_expected_status(result, invariant.expected_status)
                    for result in results_by_correlation_id.get(
                        cast(str, prerequisite.correlation_id),
                        (),
                    )
                )
                for prerequisite in prerequisite_calls
            )
            if has_expected_result:
                continue
            findings.append(
                _make_finding(
                    run_id=trace.run_id,
                    event=dependent_call,
                    rule_id=TOOL_RESULT_STATUS_BEFORE_TOOL_RULE_ID,
                    rule_version=TOOL_RESULT_STATUS_BEFORE_TOOL_RULE_VERSION,
                    identity_key=invariant.invariant_id,
                    category="workflow_violation",
                    severity=FindingSeverity.WARNING,
                    confidence="high",
                    summary=(
                        f"Tool result status invariant '{invariant.invariant_id}' was not "
                        f"met at step {dependent_call.step_index}."
                    ),
                    limitations=(
                        "The rule trusts the configured, case-insensitive top-level status "
                        "marker. It does not inspect result contents or determine whether "
                        "the configured status truly means success."
                    ),
                )
            )
    return findings


def _matches_expected_status(event: AgentEvent, expected_status: str) -> bool:
    if not isinstance(event.payload, dict):
        return False
    status = event.payload.get("status")
    return isinstance(status, str) and status.strip().casefold() == expected_status.casefold()


def _tool_argument_findings(
    trace: Trace,
    invariants: tuple[TraceInvariant, ...],
) -> list[Finding]:
    argument_invariants = tuple(
        item for item in invariants if isinstance(item, ToolArgumentsInvariant)
    )
    findings: list[Finding] = []
    for invariant in argument_invariants:
        for event in trace.events:
            if event.kind != EventKind.TOOL_CALL or not isinstance(event.payload, dict):
                continue
            if event.payload.get("name") != invariant.tool_name:
                continue
            arguments = event.payload.get("arguments")
            actual_names = set(arguments) if isinstance(arguments, dict) else set()
            if invariant.required_arguments.issubset(actual_names):
                continue
            findings.append(
                _make_finding(
                    run_id=trace.run_id,
                    event=event,
                    rule_id=REQUIRED_TOOL_ARGUMENTS_RULE_ID,
                    rule_version=REQUIRED_TOOL_ARGUMENTS_RULE_VERSION,
                    identity_key=invariant.invariant_id,
                    category="tool_argument_violation",
                    severity=FindingSeverity.ERROR,
                    confidence="high",
                    summary=(
                        f"Tool argument invariant '{invariant.invariant_id}' was not met "
                        f"at step {event.step_index}."
                    ),
                    limitations=(
                        "The rule checks only for required top-level argument names. "
                        "It does not validate argument values, nested fields, or types."
                    ),
                )
            )
    return findings


def _tool_argument_type_findings(
    trace: Trace,
    invariants: tuple[TraceInvariant, ...],
) -> list[Finding]:
    type_invariants = tuple(
        item for item in invariants if isinstance(item, ToolArgumentTypesInvariant)
    )
    findings: list[Finding] = []
    for invariant in type_invariants:
        for event in trace.events:
            if event.kind != EventKind.TOOL_CALL or not isinstance(event.payload, dict):
                continue
            if event.payload.get("name") != invariant.tool_name:
                continue
            raw_arguments = event.payload.get("arguments")
            arguments = raw_arguments if isinstance(raw_arguments, dict) else {}
            if all(
                name in arguments and _matches_json_type(arguments[name], value_type)
                for name, value_type in invariant.argument_types.items()
            ):
                continue
            findings.append(
                _make_finding(
                    run_id=trace.run_id,
                    event=event,
                    rule_id=TOOL_ARGUMENT_TYPES_RULE_ID,
                    rule_version=TOOL_ARGUMENT_TYPES_RULE_VERSION,
                    identity_key=invariant.invariant_id,
                    category="tool_argument_violation",
                    severity=FindingSeverity.ERROR,
                    confidence="high",
                    summary=(
                        f"Tool argument type invariant '{invariant.invariant_id}' was not met "
                        f"at step {event.step_index}."
                    ),
                    limitations=(
                        "The rule checks only configured top-level JSON types. It does not "
                        "validate value ranges, nested fields, or application meaning."
                    ),
                )
            )
    return findings


def _tool_argument_value_findings(
    trace: Trace,
    invariants: tuple[TraceInvariant, ...],
) -> list[Finding]:
    value_invariants = tuple(
        item for item in invariants if isinstance(item, ToolArgumentValuesInvariant)
    )
    findings: list[Finding] = []
    for invariant in value_invariants:
        for event in trace.events:
            if event.kind != EventKind.TOOL_CALL or not isinstance(event.payload, dict):
                continue
            if event.payload.get("name") != invariant.tool_name:
                continue
            raw_arguments = event.payload.get("arguments")
            arguments = raw_arguments if isinstance(raw_arguments, dict) else {}
            if all(
                isinstance(arguments.get(name), str) and arguments[name] in allowed
                for name, allowed in invariant.allowed_values.items()
            ):
                continue
            findings.append(
                _make_finding(
                    run_id=trace.run_id,
                    event=event,
                    rule_id=TOOL_ARGUMENT_VALUES_RULE_ID,
                    rule_version=TOOL_ARGUMENT_VALUES_RULE_VERSION,
                    identity_key=invariant.invariant_id,
                    category="tool_argument_violation",
                    severity=FindingSeverity.ERROR,
                    confidence="high",
                    summary=(
                        f"Tool argument value invariant '{invariant.invariant_id}' was not met "
                        f"at step {event.step_index}."
                    ),
                    limitations=(
                        "The rule checks exact string membership for configured top-level "
                        "arguments only. It does not inspect nested fields or meaning."
                    ),
                )
            )
    return findings


def _tool_argument_range_findings(
    trace: Trace,
    invariants: tuple[TraceInvariant, ...],
) -> list[Finding]:
    range_invariants = tuple(
        item for item in invariants if isinstance(item, ToolArgumentRangesInvariant)
    )
    findings: list[Finding] = []
    for invariant in range_invariants:
        for event in trace.events:
            if event.kind != EventKind.TOOL_CALL or not isinstance(event.payload, dict):
                continue
            if event.payload.get("name") != invariant.tool_name:
                continue
            raw_arguments = event.payload.get("arguments")
            arguments = raw_arguments if isinstance(raw_arguments, dict) else {}
            valid = True
            for name, (lower, upper) in invariant.argument_ranges.items():
                value = arguments.get(name)
                if type(value) not in (int, float):
                    valid = False
                    break
                numeric_value = cast(int | float, value)
                if lower is not None and numeric_value < lower:
                    valid = False
                    break
                if upper is not None and numeric_value > upper:
                    valid = False
                    break
            if valid:
                continue
            findings.append(
                _make_finding(
                    run_id=trace.run_id,
                    event=event,
                    rule_id=TOOL_ARGUMENT_RANGES_RULE_ID,
                    rule_version=TOOL_ARGUMENT_RANGES_RULE_VERSION,
                    identity_key=invariant.invariant_id,
                    category="tool_argument_violation",
                    severity=FindingSeverity.ERROR,
                    confidence="high",
                    summary=(
                        f"Tool argument range invariant '{invariant.invariant_id}' was not met "
                        f"at step {event.step_index}."
                    ),
                    limitations=(
                        "The rule checks inclusive numeric bounds for configured top-level "
                        "arguments only. It does not validate application meaning."
                    ),
                )
            )
    return findings


def _matches_json_type(value: object, value_type: str) -> bool:
    if value_type == "null":
        return value is None
    if value_type == "boolean":
        return isinstance(value, bool)
    if value_type == "integer":
        return type(value) is int
    if value_type == "number":
        return type(value) in (int, float)
    if value_type == "string":
        return isinstance(value, str)
    if value_type == "array":
        return isinstance(value, list)
    if value_type == "object":
        return isinstance(value, dict)
    return False


def _validate_invariant_id(invariant_id: str) -> None:
    if (
        not isinstance(invariant_id, str)
        or not invariant_id
        or not invariant_id[0].isalnum()
        or any(not character.isalnum() and character not in "._-" for character in invariant_id)
    ):
        raise ValueError("invariant_id must use letters, digits, dot, underscore, or hyphen")


def _make_finding(
    *,
    run_id: str,
    event: AgentEvent,
    related_events: tuple[AgentEvent, ...] = (),
    rule_id: str,
    rule_version: int,
    identity_key: str | None = None,
    category: str,
    summary: str,
    limitations: str,
    severity: FindingSeverity = FindingSeverity.ERROR,
    confidence: str = "high",
) -> Finding:
    identity_parts = [run_id, event.event_id, rule_id, str(rule_version)]
    if identity_key is not None:
        identity_parts.append(identity_key)
    identity = "\0".join(identity_parts)
    finding_id = "fw-" + sha256(identity.encode("utf-8")).hexdigest()[:16]
    return Finding(
        finding_id=finding_id,
        run_id=run_id,
        rule_id=rule_id,
        rule_version=rule_version,
        category=category,
        severity=severity,
        summary=summary,
        evidence=tuple(
            EventEvidence(event_id=item.event_id, step_index=item.step_index)
            for item in (event, *related_events)
        ),
        confidence=confidence,
        deterministic=True,
        limitations=limitations,
    )
