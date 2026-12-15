"""Synthetic corrected trace for the FaultWeft regression-cycle example."""

from datetime import datetime, timezone

import pytest

from faultweft import AgentEvent, EventKind, Trace


@pytest.fixture
def trace_under_test() -> Trace:
    timestamp = datetime(2026, 12, 15, tzinfo=timezone.utc)
    return Trace(
        "synthetic-after-fix",
        (
            AgentEvent(
                "synthetic-after-fix",
                0,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "search", "arguments": {"query": "synthetic"}},
            ),
        ),
    )
