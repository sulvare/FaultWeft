"""Core, provider-independent data models for agent execution traces."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class EventKind(StrEnum):
    """Kinds of observable events emitted during an agent run."""

    AGENT_MESSAGE = "agent_message"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    ERROR = "error"
    RUN_FINISHED = "run_finished"


@dataclass(frozen=True, slots=True)
class AgentEvent:
    """One observable event in an agent execution trace.

    The payload is intentionally provider-neutral. Avoid putting secrets or
    personal/customer data into event payloads.
    """

    run_id: str
    step_index: int
    kind: EventKind
    timestamp: datetime
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.run_id.strip():
            raise ValueError("run_id must not be empty")
        if self.step_index < 0:
            raise ValueError("step_index must be zero or greater")
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")


@dataclass(frozen=True, slots=True)
class Trace:
    """An ordered collection of events belonging to one agent run."""

    run_id: str
    events: tuple[AgentEvent, ...]

    def __post_init__(self) -> None:
        if not self.run_id.strip():
            raise ValueError("run_id must not be empty")
        if not self.events:
            raise ValueError("trace must contain at least one event")

        previous_step = -1
        for event in self.events:
            if event.run_id != self.run_id:
                raise ValueError("all events must belong to the trace run_id")
            if event.step_index <= previous_step:
                raise ValueError("event step_index values must be strictly increasing")
            previous_step = event.step_index
