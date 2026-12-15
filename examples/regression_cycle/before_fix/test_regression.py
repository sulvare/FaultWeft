"""The test fails because the synthetic trace uses a tool outside the allowlist."""

from faultweft import KnownToolsInvariant, analyze_trace


def test_tool_calls_stay_within_the_approved_allowlist(trace_under_test):
    invariant = KnownToolsInvariant(
        invariant_id="demo-known-tools",
        known_tools=frozenset({"search"}),
    )
    findings = analyze_trace(trace_under_test, invariants=(invariant,))

    assert not any(item.rule_id == "unknown-tool" for item in findings)
