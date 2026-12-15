from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, BrokenBarrierError
import unittest
from unittest.mock import patch
from typing import Any, Callable, Mapping

import faultweft.replay as replay_module
from faultweft import (
    AgentEvent,
    EventKind,
    ReplayError,
    Trace,
    TraceReplay,
)

_RUN_ID = "replay-run"
_TIME = datetime(2026, 12, 14, tzinfo=timezone.utc)


def event(
    step: int,
    kind: EventKind,
    payload: dict[str, object],
    *,
    event_id: str,
    correlation_id: str | None = None,
) -> AgentEvent:
    return AgentEvent(
        run_id=_RUN_ID,
        step_index=step,
        kind=kind,
        timestamp=_TIME,
        payload=payload,
        event_id=event_id,
        correlation_id=correlation_id,
    )


def trace_with(*events: AgentEvent) -> Trace:
    return Trace(run_id=_RUN_ID, events=events)


def tool_call(
    step: int,
    *,
    event_id: str = "call-1",
    correlation_id: str | None = "interaction-1",
    name: str = "search",
    arguments: dict[str, object] | None = None,
) -> AgentEvent:
    return event(
        step,
        EventKind.TOOL_CALL,
        {"name": name, "arguments": {} if arguments is None else arguments},
        event_id=event_id,
        correlation_id=correlation_id,
    )


def tool_result(
    step: int,
    *,
    event_id: str = "result-1",
    correlation_id: str | None = "interaction-1",
    payload: dict[str, object] | None = None,
) -> AgentEvent:
    return event(
        step,
        EventKind.TOOL_RESULT,
        {"status": "ok", "items": [{"id": 1}]} if payload is None else payload,
        event_id=event_id,
        correlation_id=correlation_id,
    )


def finished(step: int) -> AgentEvent:
    return event(
        step,
        EventKind.RUN_FINISHED,
        {},
        event_id=f"finished-{step}",
    )


class TraceReplayTests(unittest.TestCase):
    def test_concurrent_handlers_cannot_consume_the_same_call(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_call(0, arguments={"query": "weather"}),
                tool_result(1),
                finished(2),
            )
        )
        handlers: tuple[Callable[[Mapping[str, Any] | None], dict[str, Any]], ...] = (
            replay.tool_handler("search"),
            replay.tool_handler("search"),
        )
        comparison_barrier = Barrier(2, timeout=0.05)
        compare = replay_module._same_json_object

        def meet_at_comparison(left: dict[str, Any], right: dict[str, Any]) -> bool:
            try:
                comparison_barrier.wait()
            except BrokenBarrierError:
                pass
            return compare(left, right)

        def invoke(handler: Callable[[Mapping[str, Any] | None], dict[str, Any]]) -> object:
            try:
                return handler({"query": "weather"})
            except ReplayError as error:
                return error

        with patch("faultweft.replay._same_json_object", meet_at_comparison):
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(invoke, handlers))

        self.assertEqual(sum(isinstance(outcome, ReplayError) for outcome in outcomes), 1)
        self.assertEqual(sum(isinstance(outcome, dict) for outcome in outcomes), 1)
        self.assertEqual(replay.remaining_calls, 0)

    def test_replays_a_unique_correlated_result_without_running_a_tool(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_call(0, arguments={"query": "weather"}),
                tool_result(1),
                finished(2),
            )
        )

        result = replay.invoke("search", {"query": "weather"})

        self.assertEqual(result.tool_name, "search")
        self.assertEqual(result.call_event_id, "[REDACTED]:event:0")
        self.assertEqual(result.result_event_id, "[REDACTED]:event:1")
        self.assertEqual(result.correlation_id, "[REDACTED]:correlation:1")
        self.assertEqual(result.result_payload["status"], "ok")
        self.assertEqual(replay.remaining_calls, 0)
        with self.assertRaisesRegex(TypeError, "read-only"):
            result.result_payload["status"] = "changed"

    def test_tool_handler_adapts_replay_to_a_test_tool_registry(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_call(0, arguments={"query": "weather"}),
                tool_result(1, payload={"status": "ok", "items": ["sunny"]}),
                finished(2),
            )
        )
        search_tool = replay.tool_handler("search")

        result_payload = search_tool({"query": "weather"})

        self.assertEqual(result_payload["status"], "ok")
        self.assertEqual(result_payload["items"], ["sunny"])
        self.assertEqual(replay.remaining_calls, 0)
        replay.assert_complete()
        with self.assertRaisesRegex(TypeError, "read-only"):
            result_payload["status"] = "changed"

    def test_tool_handler_rejects_empty_name_without_advancing_replay(self) -> None:
        replay = TraceReplay(trace_with(tool_call(0), tool_result(1)))

        with self.assertRaisesRegex(ReplayError, "tool_name must be a non-empty string"):
            replay.tool_handler(" ")

        self.assertEqual(replay.remaining_calls, 1)

    def test_replay_redacts_result_values_but_matches_original_arguments(self) -> None:
        trace = trace_with(
            tool_call(0, arguments={"api_key": "input-secret"}),
            tool_result(
                1,
                payload={
                    "status": "ok",
                    "nested": {"access_token": "output-secret", "safe": "visible"},
                },
            ),
        )
        replay = TraceReplay(trace)

        result = replay.invoke("search", {"api_key": "input-secret"})

        self.assertEqual(
            result.result_payload,
            {
                "status": "ok",
                "nested": {"access_token": "[REDACTED]", "safe": "visible"},
            },
        )
        self.assertEqual(trace.events[1].payload["nested"]["access_token"], "output-secret")
        self.assertNotIn("input-secret", repr(result))
        self.assertNotIn("output-secret", repr(result))

    def test_argument_object_key_order_does_not_change_match(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_call(
                    0,
                    arguments={"query": "weather", "page": 1},
                ),
                tool_result(1),
            )
        )

        result = replay.invoke("search", {"page": 1, "query": "weather"})

        self.assertEqual(result.result_event_id, "[REDACTED]:event:1")

    def test_failed_match_does_not_advance_and_does_not_echo_arguments(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_call(0, arguments={"token": "recorded-secret"}),
                tool_result(1),
            )
        )

        with self.assertRaises(ReplayError) as context:
            replay.invoke("search", {"token": "requested-secret"})
        self.assertNotIn("recorded-secret", str(context.exception))
        self.assertNotIn("requested-secret", str(context.exception))
        self.assertEqual(replay.remaining_calls, 1)

        result = replay.invoke("search", {"token": "recorded-secret"})
        self.assertEqual(result.result_event_id, "[REDACTED]:event:1")

    def test_json_booleans_do_not_match_integer_arguments(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_call(0, arguments={"page": 1}),
                tool_result(1),
            )
        )

        with self.assertRaisesRegex(ReplayError, "does not match"):
            replay.invoke("search", {"page": True})
        self.assertEqual(replay.remaining_calls, 1)

    def test_calls_are_replayed_in_recorded_order_and_can_be_reset(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_call(0, event_id="call-search", correlation_id="search-1"),
                tool_call(
                    1,
                    event_id="call-fetch",
                    correlation_id="fetch-1",
                    name="fetch",
                    arguments={"url": "https://example.invalid"},
                ),
                tool_result(2, event_id="result-search", correlation_id="search-1"),
                tool_result(3, event_id="result-fetch", correlation_id="fetch-1"),
            )
        )

        with self.assertRaisesRegex(ReplayError, "does not match"):
            replay.invoke("fetch", {"url": "https://example.invalid"})
        self.assertEqual(replay.remaining_calls, 2)
        with self.assertRaisesRegex(ReplayError, "did not consume all"):
            replay.assert_complete()
        self.assertEqual(replay.invoke("search").result_event_id, "[REDACTED]:event:2")
        self.assertEqual(
            replay.invoke("fetch", {"url": "https://example.invalid"}).result_event_id,
            "[REDACTED]:event:3",
        )
        replay.assert_complete()
        with self.assertRaisesRegex(ReplayError, "no remaining"):
            replay.invoke("search")

        replay.reset()
        self.assertEqual(replay.remaining_calls, 2)
        self.assertEqual(replay.invoke("search").result_event_id, "[REDACTED]:event:2")

    def test_missing_correlation_id_or_result_is_rejected(self) -> None:
        missing_correlation = TraceReplay(
            trace_with(
                tool_call(0, correlation_id=None),
                tool_result(1, correlation_id=None),
            )
        )
        with self.assertRaisesRegex(ReplayError, "no correlation ID"):
            missing_correlation.invoke("search")

        missing_result = TraceReplay(trace_with(tool_call(0), finished(1)))
        with self.assertRaisesRegex(ReplayError, "no following result"):
            missing_result.invoke("search")

    def test_result_before_call_is_not_replayed(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_result(0),
                tool_call(1),
            )
        )

        with self.assertRaisesRegex(ReplayError, "no following result"):
            replay.invoke("search")

    def test_duplicate_call_correlation_is_rejected(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_call(0, event_id="call-a"),
                tool_call(1, event_id="call-b"),
                tool_result(2),
            )
        )

        with self.assertRaisesRegex(ReplayError, "correlation ID is ambiguous"):
            replay.invoke("search")

    def test_multiple_results_for_one_call_are_rejected(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_call(0),
                tool_result(1, event_id="result-a"),
                tool_result(2, event_id="result-b"),
            )
        )

        with self.assertRaisesRegex(ReplayError, "multiple following results"):
            replay.invoke("search")

    def test_results_after_run_finished_are_not_replayed(self) -> None:
        replay = TraceReplay(
            trace_with(
                tool_call(0),
                finished(1),
                tool_result(2),
            )
        )

        with self.assertRaisesRegex(ReplayError, "no following result"):
            replay.invoke("search")

    def test_call_after_run_finished_is_rejected(self) -> None:
        replay = TraceReplay(
            trace_with(
                finished(0),
                tool_call(1),
                tool_result(2),
            )
        )

        with self.assertRaisesRegex(ReplayError, "occurs after run_finished"):
            replay.invoke("search")

    def test_invalid_arguments_and_non_trace_input_are_rejected(self) -> None:
        replay = TraceReplay(trace_with(tool_call(0), tool_result(1)))
        with self.assertRaisesRegex(ReplayError, "arguments must be a mapping"):
            replay.invoke("search", ["not", "a", "mapping"])  # type: ignore[arg-type]
        with self.assertRaisesRegex(ReplayError, "JSON-compatible"):
            replay.invoke("search", {"value": object()})
        with self.assertRaisesRegex(ReplayError, "Trace instance"):
            TraceReplay("not a trace")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
