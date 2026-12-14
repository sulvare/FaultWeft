"""Field-name-based redaction for external trace output."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from faultweft.models import Trace
from faultweft.serialization import _trace_to_dict_unredacted, trace_from_dict

DEFAULT_SENSITIVE_FIELDS = frozenset(
    {
        "access_token",
        "api_key",
        "authorization",
        "aws_secret_access_key",
        "bearer_token",
        "client_secret",
        "cookie",
        "credential",
        "credentials",
        "id_token",
        "run_id",
        "trace_id",
        "event_id",
        "correlation_id",
        "openai_api_key",
        "password",
        "private_key",
        "refresh_token",
        "secret",
        "secret_access_key",
        "session_token",
        "set_cookie",
        "token",
        "x_api_key",
    }
)


class RedactionError(ValueError):
    """Raised when a redaction policy is invalid."""


@dataclass(frozen=True, slots=True)
class RedactionPolicy:
    """Names of fields to replace in payloads and trace metadata."""

    sensitive_fields: frozenset[str] = DEFAULT_SENSITIVE_FIELDS
    replacement: str = "[REDACTED]"

    def __post_init__(self) -> None:
        if isinstance(self.sensitive_fields, str):
            raise RedactionError("sensitive_fields must be a collection of names")
        try:
            fields = frozenset(self.sensitive_fields)
        except TypeError as exc:
            raise RedactionError("sensitive_fields must be a collection of names") from exc
        if any(
            not isinstance(name, str) or not name.strip() or not _normalize_field_name(name)
            for name in fields
        ):
            raise RedactionError("sensitive field names must contain letters or digits")
        if not isinstance(self.replacement, str) or not self.replacement:
            raise RedactionError("replacement must be a non-empty string")
        object.__setattr__(self, "sensitive_fields", fields)


def redact_trace(
    trace: Trace,
    *,
    policy: RedactionPolicy | None = None,
) -> Trace:
    """Return a sanitized copy without changing the source trace.

    Matching ignores letter case and separators such as underscores and hyphens.
    Trace identifiers are always pseudonymized. Text contents are not scanned.
    """
    data = _trace_to_dict_unredacted(trace)
    return trace_from_dict(_redact_trace_data(data, policy=policy))


def _resolve_policy(policy: RedactionPolicy | None) -> RedactionPolicy:
    selected = policy if policy is not None else RedactionPolicy()
    if not isinstance(selected, RedactionPolicy):
        raise RedactionError("policy must be a RedactionPolicy")
    return selected


def _redact_payload(
    payload: dict[str, Any],
    *,
    policy: RedactionPolicy | None = None,
) -> dict[str, Any]:
    """Return a sanitized JSON object using the selected field-name policy."""
    if not isinstance(payload, dict):
        raise RedactionError("payload must be an object")
    selected = _resolve_policy(policy)
    sensitive_names = {_normalize_field_name(name) for name in selected.sensitive_fields}
    return cast(
        dict[str, Any],
        _redact_value(
            payload,
            sensitive_names=sensitive_names,
            replacement=selected.replacement,
        ),
    )


def _redact_trace_data(
    data: dict[str, Any],
    *,
    policy: RedactionPolicy | None = None,
) -> dict[str, Any]:
    """Sanitize a detached serialized trace object before it leaves the process."""
    selected = _resolve_policy(policy)
    sensitive_names = {_normalize_field_name(name) for name in selected.sensitive_fields}
    for event in data["events"]:
        event["payload"] = _redact_value(
            event["payload"],
            sensitive_names=sensitive_names,
            replacement=selected.replacement,
        )
    data["metadata"] = _redact_value(
        data["metadata"],
        sensitive_names=sensitive_names,
        replacement=selected.replacement,
    )
    _redact_structural_identifiers(data, replacement=selected.replacement)
    return data


def _redact_structural_identifiers(
    data: dict[str, Any],
    *,
    replacement: str,
) -> None:
    """Pseudonymize IDs while keeping a trace structurally valid and linked."""
    safe_run_id = f"{replacement}:run"
    data["run_id"] = safe_run_id
    safe_trace_id = f"{replacement}:trace"
    if "trace_id" in data:
        data["trace_id"] = safe_trace_id

    safe_event_ids: dict[str, str] = {}
    for event in data["events"]:
        safe_event_ids[event["event_id"]] = f"{replacement}:event:{event['step_index']}"

    correlation_ids: dict[str, str] = {}
    for event in data["events"]:
        event["run_id"] = safe_run_id
        event["trace_id"] = safe_trace_id
        original_event_id = event["event_id"]
        event["event_id"] = safe_event_ids[original_event_id]
        parent_event_id = event.get("parent_event_id")
        if parent_event_id is not None:
            event["parent_event_id"] = safe_event_ids[parent_event_id]
        correlation_id = event.get("correlation_id")
        if correlation_id is not None:
            if correlation_id not in correlation_ids:
                correlation_ids[correlation_id] = (
                    f"{replacement}:correlation:{len(correlation_ids) + 1}"
                )
            event["correlation_id"] = correlation_ids[correlation_id]


def _redacted_event_identifiers(
    trace: Trace,
    *,
    replacement: str,
) -> tuple[dict[str, str], dict[str, str]]:
    """Build stable safe ID maps for replay results and findings."""
    event_ids = {
        event.event_id: f"{replacement}:event:{event.step_index}" for event in trace.events
    }
    correlation_ids: dict[str, str] = {}
    for event in trace.events:
        correlation_id = event.correlation_id
        if correlation_id is not None and correlation_id not in correlation_ids:
            correlation_ids[correlation_id] = (
                f"{replacement}:correlation:{len(correlation_ids) + 1}"
            )
    return event_ids, correlation_ids


def _redact_value(
    value: Any,
    *,
    sensitive_names: set[str],
    replacement: str,
) -> Any:
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for name, item in value.items():
            if _normalize_field_name(name) in sensitive_names:
                redacted[name] = replacement
            else:
                redacted[name] = _redact_value(
                    item,
                    sensitive_names=sensitive_names,
                    replacement=replacement,
                )
        return redacted
    if isinstance(value, list):
        return [
            _redact_value(
                item,
                sensitive_names=sensitive_names,
                replacement=replacement,
            )
            for item in value
        ]
    return value


def _normalize_field_name(name: str) -> str:
    return "".join(character for character in name.casefold() if character.isalnum())
