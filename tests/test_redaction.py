from datetime import datetime, timezone
import unittest

from faultweft import (
    AgentEvent,
    DEFAULT_TEXT_SECRET_PATTERNS,
    EventKind,
    RedactionError,
    RedactionPolicy,
    TextSecretPattern,
    Trace,
    redact_text,
    redact_trace,
    redaction_warnings,
)


def make_trace(payload: dict[str, object]) -> Trace:
    return Trace(
        run_id="redaction-run",
        events=(
            AgentEvent(
                run_id="redaction-run",
                step_index=0,
                kind=EventKind.TOOL_CALL,
                timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
                payload=payload,
            ),
        ),
    )


class RedactionTests(unittest.TestCase):
    def test_redacts_metadata_and_payload_without_mutating_original(self) -> None:
        source_trace = make_trace(
            {
                "token": "payload-secret",
                "OPENAI_API_KEY": "openai-payload-secret",
                "AWS_SECRET_ACCESS_KEY": "aws-payload-secret",
            }
        )
        trace = Trace(
            run_id="redaction-run",
            events=source_trace.events,
            trace_id=source_trace.trace_id,
            metadata={
                "config": {"api_key": "metadata-secret", "label": "local"},
                "OPENAI_API_KEY": "openai-metadata-secret",
                "AWS_SECRET_ACCESS_KEY": "aws-metadata-secret",
            },
        )

        redacted = redact_trace(trace)

        self.assertEqual(trace.metadata["config"]["api_key"], "metadata-secret")
        self.assertEqual(trace.metadata["OPENAI_API_KEY"], "openai-metadata-secret")
        self.assertEqual(
            redacted.metadata,
            {
                "config": {"api_key": "[REDACTED]", "label": "local"},
                "OPENAI_API_KEY": "[REDACTED]",
                "AWS_SECRET_ACCESS_KEY": "[REDACTED]",
            },
        )
        self.assertEqual(redacted.events[0].payload["token"], "[REDACTED]")
        self.assertEqual(redacted.events[0].payload["OPENAI_API_KEY"], "[REDACTED]")
        self.assertEqual(redacted.events[0].payload["AWS_SECRET_ACCESS_KEY"], "[REDACTED]")

    def test_redacts_default_names_recursively(self) -> None:
        trace = make_trace(
            {
                "apiKey": "key-value",
                "request": {
                    "Authorization": "Bearer secret-value",
                    "safe": "visible",
                },
                "items": [{"session-token": "session-value"}],
            }
        )

        redacted = redact_trace(trace)

        self.assertEqual(
            redacted.events[0].payload,
            {
                "apiKey": "[REDACTED]",
                "request": {
                    "Authorization": "[REDACTED]",
                    "safe": "visible",
                },
                "items": [{"session-token": "[REDACTED]"}],
            },
        )

    def test_custom_names_and_replacement_are_supported(self) -> None:
        trace = make_trace({"internal_code": 123, "public": "ok"})

        redacted = redact_trace(
            trace,
            policy=RedactionPolicy(
                sensitive_fields=frozenset({"internal-code"}),
                replacement="hidden",
            ),
        )

        self.assertEqual(
            redacted.events[0].payload,
            {"internal_code": "hidden", "public": "ok"},
        )

    def test_original_trace_is_not_modified(self) -> None:
        trace = make_trace({"password": "secret-value"})

        redacted = redact_trace(trace)

        self.assertEqual(trace.events[0].payload["password"], "secret-value")
        self.assertEqual(redacted.events[0].payload["password"], "[REDACTED]")

    def test_trace_identifiers_are_pseudonymized_without_breaking_links(self) -> None:
        timestamp = datetime(2026, 12, 13, tzinfo=timezone.utc)
        trace = Trace(
            run_id="customer-123",
            trace_id="private-trace",
            events=(
                AgentEvent(
                    "customer-123",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    event_id="private-call-id",
                    correlation_id="private-interaction-id",
                ),
                AgentEvent(
                    "customer-123",
                    1,
                    EventKind.TOOL_RESULT,
                    timestamp,
                    event_id="private-result-id",
                    correlation_id="private-interaction-id",
                ),
            ),
        )

        redacted = redact_trace(trace)

        self.assertEqual(redacted.run_id, "[REDACTED]:run")
        self.assertEqual(redacted.trace_id, "[REDACTED]:trace")
        self.assertEqual(
            [event.event_id for event in redacted.events],
            ["[REDACTED]:event:0", "[REDACTED]:event:1"],
        )
        self.assertEqual(
            [event.correlation_id for event in redacted.events],
            ["[REDACTED]:correlation:1", "[REDACTED]:correlation:1"],
        )
        self.assertEqual(trace.run_id, "customer-123")
        self.assertEqual(trace.events[0].correlation_id, "private-interaction-id")

    def test_text_scanning_is_best_effort_and_can_be_disabled(self) -> None:
        trace = make_trace(
            {
                "message": "token=secret-value",
                "obfuscated": "tok%65n=synthetic-obfuscated-value",
            }
        )

        redacted = redact_trace(trace)
        unscanned = redact_trace(trace, policy=RedactionPolicy(scan_text=False))

        self.assertEqual(redacted.events[0].payload["message"], "[REDACTED]")
        self.assertEqual(
            redacted.events[0].payload["obfuscated"],
            "tok%65n=synthetic-obfuscated-value",
        )
        self.assertEqual(unscanned.events[0].payload["message"], "token=secret-value")
        self.assertIn("unknown, encoded, split, or obfuscated", " ".join(redaction_warnings()))
        self.assertIn("ordinary examples", " ".join(redaction_warnings()))

    def test_builtin_rules_redact_bearer_private_key_and_false_positive_example(self) -> None:
        key_block = "-----BEGIN PRIVATE KEY-----\nsynthetic-key-material\n-----END PRIVATE KEY-----"
        trace = make_trace(
            {
                "description": "header Bearer abcdefghijklmnop",
                "nested": [{"example": "token=example"}, {"key": key_block}],
            }
        )

        redacted = redact_trace(trace)
        output = str(redacted.events[0].payload)

        self.assertNotIn("abcdefghijklmnop", output)
        self.assertNotIn("token=example", output)
        self.assertNotIn("synthetic-key-material", output)
        self.assertIn("[REDACTED]", output)

    def test_custom_text_patterns_extend_defaults_and_scan_nested_values(self) -> None:
        custom_rule = TextSecretPattern("fixture-secret", r"FIXTURE_SECRET_[A-Z0-9]+")
        policy = RedactionPolicy(
            text_patterns=DEFAULT_TEXT_SECRET_PATTERNS + (custom_rule,),
        )
        trace = make_trace(
            {
                "items": [{"message": "copied FIXTURE_SECRET_DEMO123"}],
                "normal": "a harmless phrase",
                "count": 4,
                "enabled": True,
                "missing": None,
            }
        )

        redacted = redact_trace(trace, policy=policy)

        self.assertEqual(redacted.events[0].payload["items"][0]["message"], "copied [REDACTED]")
        self.assertEqual(redacted.events[0].payload["normal"], "a harmless phrase")
        self.assertEqual(redacted.events[0].payload["count"], 4)
        self.assertIs(redacted.events[0].payload["enabled"], True)
        self.assertIsNone(redacted.events[0].payload["missing"])
        self.assertIn("Custom regular expressions", " ".join(redaction_warnings(policy)))

    def test_custom_pattern_rejects_invalid_expressions_and_empty_patterns(self) -> None:
        with self.assertRaises(RedactionError):
            TextSecretPattern("invalid", "[")
        with self.assertRaises(RedactionError):
            TextSecretPattern("empty", "")
        with self.assertRaises(RedactionError):
            RedactionPolicy(text_patterns=("token",))  # type: ignore[arg-type]

    def test_zero_width_custom_pattern_does_not_insert_replacements(self) -> None:
        policy = RedactionPolicy(
            text_patterns=(TextSecretPattern("zero-width", r"(?=secret)"),),
        )

        self.assertEqual(redact_text("secret", policy=policy), "secret")

    def test_source_status_and_metadata_text_are_scanned(self) -> None:
        event = AgentEvent(
            run_id="redaction-run",
            step_index=0,
            kind=EventKind.AGENT_MESSAGE,
            timestamp=datetime(2026, 12, 13, tzinfo=timezone.utc),
            source="token=source-secret",
            status="password:status-secret",
            payload={"message": "safe"},
        )
        trace = Trace(
            run_id="redaction-run",
            events=(event,),
            metadata={"note": "api_key=metadata-secret"},
        )

        redacted = redact_trace(trace)

        self.assertEqual(redacted.events[0].source, "[REDACTED]")
        self.assertEqual(redacted.events[0].status, "[REDACTED]")
        self.assertEqual(redacted.metadata["note"], "[REDACTED]")
        self.assertEqual(trace.events[0].source, "token=source-secret")

    def test_policy_rejects_invalid_names_and_replacement(self) -> None:
        with self.assertRaises(RedactionError):
            RedactionPolicy(sensitive_fields="password")  # type: ignore[arg-type]
        with self.assertRaises(RedactionError):
            RedactionPolicy(sensitive_fields=frozenset({"---"}))
        with self.assertRaises(RedactionError):
            RedactionPolicy(replacement="")


if __name__ == "__main__":
    unittest.main()
