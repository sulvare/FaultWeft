"""Run a synthetic trace through analysis, preview, and local replay."""

from faultweft import (
    EventKind,
    ToolSequenceInvariant,
    TraceRecorder,
    TraceReplay,
    analyze_trace,
    preview_regression_test,
)


def main() -> None:
    recorder = TraceRecorder("synthetic-end-to-end-run")
    recorder.record(
        EventKind.TOOL_CALL,
        {"name": "search", "arguments": {"query": "synthetic weather"}},
        correlation_id="search-call-1",
    )
    recorder.record(
        EventKind.TOOL_RESULT,
        {"status": "ok", "items": ["synthetic article"]},
        correlation_id="search-call-1",
    )
    recorder.record(
        EventKind.TOOL_CALL,
        {"name": "summarize", "arguments": {"items": ["synthetic article"]}},
        correlation_id="summarize-call-1",
    )
    recorder.record(
        EventKind.TOOL_RESULT,
        {"status": "ok", "summary": "Synthetic summary."},
        correlation_id="summarize-call-1",
    )
    trace = recorder.finish()

    expected_tools = ("search", "approve", "summarize")
    invariant = ToolSequenceInvariant(
        invariant_id="review-before-summary",
        expected_tools=expected_tools,
    )
    finding = next(
        (
            item
            for item in analyze_trace(trace, invariants=(invariant,))
            if item.rule_id == "declared-tool-sequence"
        ),
        None,
    )
    if finding is None:
        raise RuntimeError("the synthetic trace no longer triggers the sequence rule")

    preview = preview_regression_test(trace, finding, invariant)

    print("Recorded events:", len(trace.events))
    print("Observed tool order: search -> summarize")
    print("Expected tool order: search -> approve -> summarize")
    print(f"Finding rule: {finding.rule_id}")
    print(f"Finding: {finding.summary}")
    print("Regression template preview (not saved or executed):")
    print(preview.source)

    replay = TraceReplay(trace)
    tool_registry = {
        "search": replay.tool_handler("search"),
        "summarize": replay.tool_handler("summarize"),
    }
    search_result = tool_registry["search"]({"query": "synthetic weather"})
    summary_result = tool_registry["summarize"]({"items": ["synthetic article"]})
    replay.assert_complete()

    print("Replayed search result:", search_result)
    print("Replayed summary result:", summary_result)
    print(f"Replay complete: {replay.remaining_calls} calls remaining")


if __name__ == "__main__":
    main()
