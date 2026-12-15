from datetime import datetime, timezone
import unittest

from faultweft import (
    AgentEvent,
    EventKind,
    RedactionError,
    RedactionPolicy,
    Trace,
    redact_trace,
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

    def test_text_is_not_scanned_for_secret_values(self) -> None:
        trace = make_trace({"message": "token=secret-value"})

        redacted = redact_trace(trace)

        self.assertEqual(redacted.events[0].payload["message"], "token=secret-value")

    def test_policy_rejects_invalid_names_and_replacement(self) -> None:
        with self.assertRaises(RedactionError):
            RedactionPolicy(sensitive_fields="password")  # type: ignore[arg-type]
        with self.assertRaises(RedactionError):
            RedactionPolicy(sensitive_fields=frozenset({"---"}))
        with self.assertRaises(RedactionError):
            RedactionPolicy(replacement="")


if __name__ == "__main__":
    unittest.main()
