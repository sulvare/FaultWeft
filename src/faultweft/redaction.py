"""Opt-in, field-name-based redaction for trace payloads and metadata."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from faultweft.models import Trace
from faultweft.serialization import trace_from_dict, trace_to_dict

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
    """Return a copy with configured fields replaced in payloads and metadata.

    Matching ignores letter case and separators such as underscores and hyphens.
    Text contents are not scanned, and the original trace is not modified.
    """
    selected_policy = policy if policy is not None else RedactionPolicy()
    if not isinstance(selected_policy, RedactionPolicy):
        raise RedactionError("policy must be a RedactionPolicy")

    data = trace_to_dict(trace)
    sensitive_names = {_normalize_field_name(name) for name in selected_policy.sensitive_fields}
    for event in data["events"]:
        event["payload"] = _redact_value(
            event["payload"],
            sensitive_names=sensitive_names,
            replacement=selected_policy.replacement,
        )
    data["metadata"] = _redact_value(
        data["metadata"],
        sensitive_names=sensitive_names,
        replacement=selected_policy.replacement,
    )

    return trace_from_dict(data)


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
