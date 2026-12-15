"""Synthetic baseline trace for the FaultWeft regression-cycle example."""

from datetime import datetime, timezone

import pytest

from faultweft import AgentEvent, EventKind, Trace


@pytest.fixture
def trace_under_test() -> Trace:
    timestamp = datetime(2026, 12, 15, tzinfo=timezone.utc)
    return Trace(
        "synthetic-before-fix",
        (
            AgentEvent(
                "synthetic-before-fix",
                0,
                EventKind.TOOL_CALL,
                timestamp,
                {"name": "legacy_search", "arguments": {"query": "synthetic"}},
            ),
        ),
    )
