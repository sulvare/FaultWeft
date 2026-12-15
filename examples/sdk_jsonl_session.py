"""Record one synthetic run through TraceSession into a local JSONL file."""

from __future__ import annotations

import argparse
from pathlib import Path

from faultweft import EventKind, TraceSession


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new .jsonl output path")
    args = parser.parse_args()

    with TraceSession(
        "synthetic-search-run",
        args.output,
        metadata={"example": "sdk-jsonl-session"},
    ) as session:
        call = session.record(
            EventKind.TOOL_CALL,
            {"name": "search", "arguments": {"query": "FaultWeft example"}},
            correlation_id="search-call-1",
            source="synthetic-example",
        )
        session.record(
            EventKind.TOOL_RESULT,
            {"result": "synthetic result"},
            correlation_id="search-call-1",
            parent_event_id=call.event_id,
            status="ok",
        )

    print(f"Saved JSONL trace: {args.output}")


if __name__ == "__main__":
    main()
