from datetime import datetime, timezone

import pytest

from faultweft import AgentEvent, EventKind, Trace


def make_event(step: int, *, run_id: str = "run-1") -> AgentEvent:
    return AgentEvent(
        run_id=run_id,
        step_index=step,
        kind=EventKind.AGENT_MESSAGE,
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        payload={"text": "hello"},
    )


def test_valid_trace_accepts_increasing_steps() -> None:
    trace = Trace(run_id="run-1", events=(make_event(0), make_event(1)))

    assert len(trace.events) == 2


def test_event_rejects_naive_timestamp() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        AgentEvent(
            run_id="run-1",
            step_index=0,
            kind=EventKind.AGENT_MESSAGE,
            timestamp=datetime(2026, 1, 1),
        )


def test_trace_rejects_duplicate_step_indices() -> None:
    with pytest.raises(ValueError, match="strictly increasing"):
        Trace(run_id="run-1", events=(make_event(0), make_event(0)))


def test_trace_rejects_events_from_another_run() -> None:
    with pytest.raises(ValueError, match="belong to the trace"):
        Trace(run_id="run-1", events=(make_event(0), make_event(1, run_id="run-2")))
