"""Best-effort field-name and free-text redaction for external trace output."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Pattern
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
class TextSecretPattern:
    """A trusted, local regular expression for a recognizable secret shape."""

    name: str
    expression: str
    _compiled: Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise RedactionError("text pattern name must be non-empty")
        if (
            not isinstance(self.expression, str)
            or not self.expression
            or len(self.expression) > 512
        ):
            raise RedactionError("text pattern must contain 1 to 512 characters")
        try:
            compiled = re.compile(self.expression)
        except re.error:
            raise RedactionError("text pattern is not a valid regular expression") from None
        object.__setattr__(self, "_compiled", compiled)


DEFAULT_TEXT_SECRET_PATTERNS = (
    TextSecretPattern(
        "credential-assignment",
        r"(?i)\b(?:api[_ -]?key|access[_ -]?token|authorization|aws[_ -]?secret[_ -]?access[_ -]?key|"
        r"bearer[_ -]?token|client[_ -]?secret|cookie|credentials?|id[_ -]?token|"
        r"openai[_ -]?api[_ -]?key|password|passwd|private[_ -]?key|refresh[_ -]?token|"
        r"secret[_ -]?access[_ -]?key|secret|session[_ -]?token|token|x[_ -]?api[_ -]?key)\b"
        r"\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|bearer\s+[^\s,;\"']+|[^\s,;\"']+)",
    ),
    TextSecretPattern("bearer-token", r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"),
    TextSecretPattern(
        "pem-private-key",
        r"-----BEGIN (?P<label>[A-Z0-9 ]*PRIVATE KEY)-----[\s\S]*?-----END (?P=label)-----",
    ),
    TextSecretPattern("openai-style-token", r"(?i)\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b"),
    TextSecretPattern(
        "github-token", r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"
    ),
)

REDACTION_WARNING_MESSAGES = (
    "Text scanning is best-effort: unknown, encoded, split, or obfuscated secrets may remain.",
    "Patterns can redact ordinary examples or text; review output before sharing it.",
)


@dataclass(frozen=True, slots=True)
class RedactionPolicy:
    """Configurable field-name and text-pattern policy for trace output.

    Custom ``sensitive_fields`` and ``text_patterns`` replace their respective
    defaults. Include the default constants to extend either default set.
    Custom expressions are trusted local configuration, not trace input.
    """

    sensitive_fields: frozenset[str] = DEFAULT_SENSITIVE_FIELDS
    replacement: str = "[REDACTED]"
    scan_text: bool = True
    text_patterns: tuple[TextSecretPattern, ...] = DEFAULT_TEXT_SECRET_PATTERNS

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
        if not isinstance(self.scan_text, bool):
            raise RedactionError("scan_text must be a boolean")
        if isinstance(self.text_patterns, (str, bytes)):
            raise RedactionError("text_patterns must be a collection of TextSecretPattern")
        try:
            patterns = tuple(self.text_patterns)
        except TypeError as exc:
            raise RedactionError("text_patterns must be a collection of TextSecretPattern") from exc
        if any(not isinstance(pattern, TextSecretPattern) for pattern in patterns):
            raise RedactionError("text_patterns must contain only TextSecretPattern objects")
        if len({pattern.name for pattern in patterns}) != len(patterns):
            raise RedactionError("text pattern names must be unique")
        object.__setattr__(self, "sensitive_fields", fields)
        object.__setattr__(self, "text_patterns", patterns)


def redaction_warnings(policy: RedactionPolicy | None = None) -> tuple[str, ...]:
    """Return plain-language limitations that callers should show to users."""
    selected = _resolve_policy(policy)
    if not selected.scan_text:
        return ("Free-text scanning is disabled; only sensitive field names are redacted.",)
    warnings = list(REDACTION_WARNING_MESSAGES)
    if selected.text_patterns != DEFAULT_TEXT_SECRET_PATTERNS:
        warnings.append(
            "Custom regular expressions are trusted configuration and may be slow; do not load them from traces."
        )
    return tuple(warnings)


def redact_text(text: str, *, policy: RedactionPolicy | None = None) -> str:
    """Replace recognizable secret-shaped substrings in one text value.

    A pattern replaces its entire match. Empty matches are ignored so a
    zero-width custom expression cannot insert replacement text throughout an
    output. This heuristic does not validate that a match is a real secret.
    """
    if not isinstance(text, str):
        raise RedactionError("text must be a string")
    selected = _resolve_policy(policy)
    if not selected.scan_text:
        return text
    cleaned = text
    for rule in selected.text_patterns:
        chunks: list[str] = []
        offset = 0
        for match in rule._compiled.finditer(cleaned):
            if match.start() == match.end():
                continue
            chunks.extend((cleaned[offset : match.start()], selected.replacement))
            offset = match.end()
        if offset:
            chunks.append(cleaned[offset:])
            cleaned = "".join(chunks)
    return cleaned


def redact_trace(
    trace: Trace,
    *,
    policy: RedactionPolicy | None = None,
) -> Trace:
    """Return a sanitized copy without changing the source trace.

    Matching ignores letter case and separators such as underscores and hyphens.
    Trace identifiers are always pseudonymized. String values are scanned when
    ``policy.scan_text`` is enabled.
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
            policy=selected,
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
            policy=selected,
        )
        for field_name in ("source", "status"):
            field_value = event.get(field_name)
            if isinstance(field_value, str):
                event[field_name] = redact_text(field_value, policy=selected)
    data["metadata"] = _redact_value(
        data["metadata"],
        sensitive_names=sensitive_names,
        replacement=selected.replacement,
        policy=selected,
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
    policy: RedactionPolicy,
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
                    policy=policy,
                )
        return redacted
    if isinstance(value, list):
        return [
            _redact_value(
                item,
                sensitive_names=sensitive_names,
                replacement=replacement,
                policy=policy,
            )
            for item in value
        ]
    if isinstance(value, str):
        return redact_text(value, policy=policy)
    return value


def _normalize_field_name(name: str) -> str:
    return "".join(character for character in name.casefold() if character.isalnum())
