"""Read-only previews for converting confirmed findings into test skeletons."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from faultweft.analysis import (
    EventEvidence,
    Finding,
    KnownToolsInvariant,
    ToolArgumentRangesInvariant,
    ToolArgumentTypesInvariant,
    ToolArgumentValuesInvariant,
    ToolArgumentsInvariant,
    ToolPrecedenceInvariant,
    ToolResultBeforeToolInvariant,
    ToolResultStatusBeforeToolInvariant,
    ToolSequenceInvariant,
    TraceAnalysisError,
    TraceInvariant,
    analyze_trace,
)
from faultweft.models import Trace
from faultweft.redaction import RedactionPolicy, redact_text, redact_trace


class RegressionPreviewError(ValueError):
    """Raised when a finding cannot safely be represented by a test preview."""


@dataclass(frozen=True, slots=True)
class RegressionTestPreview:
    """Human-reviewable generated test source; it does not write or run tests."""

    test_name: str
    finding_id: str
    rule_id: str
    explanation: str
    source: str
    requires_review: bool = True


_SUPPORTED_RULES: dict[type[TraceInvariant], tuple[str, str]] = {
    KnownToolsInvariant: (
        "unknown-tool",
        "Rejects tool calls whose exact names are outside the configured allowlist.",
    ),
    ToolSequenceInvariant: (
        "declared-tool-sequence",
        "Preserves the explicitly configured order of tool calls.",
    ),
    ToolPrecedenceInvariant: (
        "declared-tool-precedence",
        "Prevents dependent tool calls without an earlier prerequisite call.",
    ),
    ToolResultBeforeToolInvariant: (
        "tool-result-before-tool",
        "Requires a correlated prerequisite result before each dependent tool call, "
        "but does not verify that the result indicates success.",
    ),
    ToolResultStatusBeforeToolInvariant: (
        "tool-result-status-before-tool",
        "Requires a correlated prerequisite result with the explicitly configured "
        "top-level status before each dependent tool call; the status marker alone "
        "does not prove success.",
    ),
    ToolArgumentsInvariant: (
        "required-tool-arguments",
        "Requires the configured top-level argument names for a tool call.",
    ),
    ToolArgumentTypesInvariant: (
        "tool-argument-types",
        "Requires the configured JSON types for top-level tool arguments.",
    ),
    ToolArgumentValuesInvariant: (
        "tool-argument-values",
        "Requires configured exact string values for top-level tool arguments.",
    ),
    ToolArgumentRangesInvariant: (
        "tool-argument-ranges",
        "Requires configured inclusive numeric bounds for top-level tool arguments.",
    ),
}


def preview_regression_test(
    trace: Trace,
    finding: Finding,
    invariant: TraceInvariant,
    *,
    policy: RedactionPolicy | None = None,
) -> RegressionTestPreview:
    """Build a local pytest skeleton for one verified structural invariant.

    Only the explicitly supported structural invariant settings are rendered.
    Trace events and payload values are never included in the generated source.
    """
    if not isinstance(trace, Trace) or not isinstance(finding, Finding):
        raise RegressionPreviewError("a trace and a finding are required")
    invariant_type = type(invariant)
    rule_details = _SUPPORTED_RULES.get(invariant_type)
    if rule_details is None:
        raise RegressionPreviewError(
            "this finding cannot be represented as a supported structural test preview"
        )

    rule_id, explanation = rule_details
    if not isinstance(finding.finding_id, str) or not finding.finding_id:
        raise RegressionPreviewError("the finding could not be verified against this trace")
    sanitized_trace = redact_trace(trace, policy=policy)
    if finding.rule_id != rule_id or finding.run_id != sanitized_trace.run_id:
        raise RegressionPreviewError("the finding could not be verified against this trace")

    trace_evidence = {(event.event_id, event.step_index) for event in sanitized_trace.events}
    if (
        not isinstance(finding.evidence, tuple)
        or not finding.evidence
        or any(not isinstance(item, EventEvidence) for item in finding.evidence)
        or any((item.event_id, item.step_index) not in trace_evidence for item in finding.evidence)
    ):
        raise RegressionPreviewError("the finding could not be verified against this trace")

    try:
        current_findings = analyze_trace(trace, invariants=(invariant,))
    except (TraceAnalysisError, TypeError, ValueError):
        raise RegressionPreviewError(
            "the finding could not be verified against this trace"
        ) from None

    matching_findings = tuple(
        item
        for item in current_findings
        if item.finding_id == finding.finding_id and item.rule_id == rule_id
    )
    if len(matching_findings) != 1 or matching_findings[0] != finding:
        raise RegressionPreviewError("the finding could not be verified against this trace")

    digest = sha256(finding.finding_id.encode("utf-8")).hexdigest()[:16]
    test_name = f"test_regression_{digest}"
    generated_invariant_id = f"preview-{digest}"
    source = _render_test_source(
        invariant=invariant,
        invariant_id=generated_invariant_id,
        test_name=test_name,
        rule_id=rule_id,
    )
    return RegressionTestPreview(
        test_name=test_name,
        finding_id=finding.finding_id,
        rule_id=rule_id,
        explanation=(
            f"{explanation} Configured invariant settings may appear in source; "
            "trace payload values are excluded."
        ),
        source=redact_text(source, policy=policy),
    )


def _render_test_source(
    *,
    invariant: TraceInvariant,
    invariant_id: str,
    test_name: str,
    rule_id: str,
) -> str:
    invariant_type = type(invariant)
    class_name = invariant_type.__name__
    lines = [
        '"""Generated detector/trace regression test preview.',
        "The fixture supplies a FaultWeft Trace already produced by an agent/run; this test only analyzes that trace.",
        "Connect the fixture before use; this preview is not runnable until connected. Generated; review before use.",
        "Configured invariant settings may appear below; trace payload values are excluded.",
        '"""',
        f"from faultweft import {class_name}, analyze_trace",
        "",
        f"def {test_name}(trace_under_test):",
        f"    invariant = {class_name}(",
        f"        invariant_id={_string_literal(invariant_id)},",
    ]

    if isinstance(invariant, KnownToolsInvariant):
        known_tools = "{" + ", ".join(
            _string_literal(tool) for tool in sorted(invariant.known_tools)
        )
        known_tools += "}"
        lines.extend(
            [
                f"        known_tools=frozenset({known_tools}),",
                "    )",
            ]
        )
    elif isinstance(invariant, ToolSequenceInvariant):
        expected_tools = "(" + ", ".join(_string_literal(tool) for tool in invariant.expected_tools)
        if len(invariant.expected_tools) == 1:
            expected_tools += ","
        expected_tools += ")"
        lines.extend(
            [
                f"        expected_tools={expected_tools},",
                "    )",
            ]
        )
    elif isinstance(invariant, ToolPrecedenceInvariant):
        lines.extend(
            [
                f"        prerequisite_tool={_string_literal(invariant.prerequisite_tool)},",
                f"        dependent_tool={_string_literal(invariant.dependent_tool)},",
                "    )",
            ]
        )
    elif isinstance(invariant, ToolResultBeforeToolInvariant):
        lines.extend(
            [
                f"        prerequisite_tool={_string_literal(invariant.prerequisite_tool)},",
                f"        dependent_tool={_string_literal(invariant.dependent_tool)},",
                "    )",
            ]
        )
    elif isinstance(invariant, ToolResultStatusBeforeToolInvariant):
        lines.extend(
            [
                f"        prerequisite_tool={_string_literal(invariant.prerequisite_tool)},",
                f"        dependent_tool={_string_literal(invariant.dependent_tool)},",
                f"        expected_status={_string_literal(invariant.expected_status)},",
                "    )",
            ]
        )
    elif isinstance(invariant, ToolArgumentsInvariant):
        required_arguments = "{" + ", ".join(
            _string_literal(name) for name in sorted(invariant.required_arguments)
        )
        required_arguments += "}"
        lines.extend(
            [
                f"        tool_name={_string_literal(invariant.tool_name)},",
                f"        required_arguments=frozenset({required_arguments}),",
                "    )",
            ]
        )
    elif isinstance(invariant, ToolArgumentTypesInvariant):
        argument_types = "{" + ", ".join(
            f"{_string_literal(name)}: {_string_literal(value_type)}"
            for name, value_type in sorted(invariant.argument_types.items())
        )
        argument_types += "}"
        lines.extend(
            [
                f"        tool_name={_string_literal(invariant.tool_name)},",
                f"        argument_types={argument_types},",
                "    )",
            ]
        )
    elif isinstance(invariant, ToolArgumentValuesInvariant):
        allowed_values = "{" + ", ".join(
            f"{_string_literal(name)}: frozenset({{{', '.join(sorted(_string_literal(value) for value in values))}}})"
            for name, values in sorted(invariant.allowed_values.items())
        )
        allowed_values += "}"
        lines.extend(
            [
                f"        tool_name={_string_literal(invariant.tool_name)},",
                f"        allowed_values={allowed_values},",
                "    )",
            ]
        )
    elif isinstance(invariant, ToolArgumentRangesInvariant):
        argument_ranges = "{" + ", ".join(
            f"{_string_literal(name)}: ({_number_literal(lower)}, {_number_literal(upper)})"
            for name, (lower, upper) in sorted(invariant.argument_ranges.items())
        )
        argument_ranges += "}"
        lines.extend(
            [
                f"        tool_name={_string_literal(invariant.tool_name)},",
                f"        argument_ranges={argument_ranges},",
                "    )",
            ]
        )
    else:  # The supported-type check in the public function makes this unreachable.
        raise RegressionPreviewError(
            "this finding cannot be represented as a supported structural test preview"
        )

    lines.extend(
        [
            "    findings = analyze_trace(trace_under_test, invariants=(invariant,))",
            f"    assert all(item.rule_id != {_string_literal(rule_id)} for item in findings)",
            "",
        ]
    )
    return "\n".join(lines)


def _string_literal(value: str) -> str:
    """Quote string content without invoking subclass string hooks."""
    return repr(str.__str__(value))


def _number_literal(value: int | float | None) -> str:
    """Render a validated numeric bound or an open-bound marker as source."""
    return repr(value)
