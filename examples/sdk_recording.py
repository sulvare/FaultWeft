"""Record a synthetic agent run with the local FaultWeft SDK."""

from faultweft import EventKind, TraceRecorder, trace_to_json


def main() -> None:
    recorder = TraceRecorder("synthetic-search-run")
    correlation_id = "search-call-1"

    recorder.record(
        EventKind.AGENT_MESSAGE,
        {"text": "Searching synthetic example data."},
    )
    recorder.record(
        EventKind.TOOL_CALL,
        {"name": "search", "arguments": {"query": "FaultWeft demo"}},
        correlation_id=correlation_id,
    )

    partial_trace = recorder.snapshot()
    print(f"Partial trace: {len(partial_trace.events)} events")

    recorder.record(
        EventKind.TOOL_RESULT,
        {"name": "search", "status": "ok", "text": "Synthetic result."},
        correlation_id=correlation_id,
    )
    completed_trace = recorder.finish()
    print(f"Completed trace: {len(completed_trace.events)} events")
    print(trace_to_json(completed_trace))


if __name__ == "__main__":
    main()
