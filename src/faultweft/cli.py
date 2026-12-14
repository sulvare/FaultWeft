"""Command-line interface for working with local traces."""

from __future__ import annotations

import argparse
import math
import sys
from collections.abc import Sequence

from faultweft.analysis import (
    ToolArgumentsInvariant,
    ToolArgumentTypesInvariant,
    ToolArgumentRangesInvariant,
    ToolArgumentValuesInvariant,
    ToolPrecedenceInvariant,
    ToolResultBeforeToolInvariant,
    ToolResultStatusBeforeToolInvariant,
    ToolSequenceInvariant,
    TraceInvariant,
    analyze_trace,
)
from faultweft.ingest._file_reader import TraceFileError
from faultweft.ingest.files import read_trace_file, write_trace_file
from faultweft.regression import RegressionPreviewError, preview_regression_test
from faultweft.redaction import redact_trace
from faultweft.regression_files import (
    RegressionTestWriteError,
    write_regression_test_preview,
)
from faultweft.serialization import TraceFormatError


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="faultweft",
        description="Validate, inspect, analyze, and sanitize local AI-agent traces.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (
        ("validate", "check a .json or .jsonl trace file"),
        ("inspect", "show a trace summary without printing event payloads"),
        ("analyze", "find supported deterministic failure signals"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("trace_file", help="path to a .json or .jsonl trace")
        if name == "analyze":
            command.add_argument(
                "--expected-tools",
                nargs="*",
                metavar="TOOL",
                help="optional exact order of tool names for a completed run",
            )
            command.add_argument(
                "--require-argument",
                action="append",
                default=None,
                metavar="TOOL:ARG",
                help="require a top-level argument name for a named tool; repeat as needed",
            )
            command.add_argument(
                "--argument-type",
                action="append",
                default=None,
                metavar="TOOL:ARG:TYPE",
                help="check a top-level argument JSON type; repeat as needed",
            )
            command.add_argument(
                "--argument-value",
                action="append",
                default=None,
                metavar="TOOL:ARG:VALUE",
                help="allow an exact top-level string argument value; repeat to add alternatives",
            )
            command.add_argument(
                "--argument-range",
                action="append",
                default=None,
                metavar="TOOL:ARG:MIN:MAX",
                help="check a top-level numeric argument range; leave MIN or MAX empty for an open bound",
            )
            command.add_argument(
                "--tool-before",
                action="append",
                default=None,
                metavar="TOOL_A:TOOL_B",
                help="require every TOOL_B call to follow a TOOL_A call; repeat as needed",
            )
            command.add_argument(
                "--tool-result-before",
                action="append",
                default=None,
                metavar="TOOL_A:TOOL_B",
                help="require a TOOL_A result before each TOOL_B call; repeat per pair",
            )
            command.add_argument(
                "--tool-result-status-before",
                action="append",
                default=None,
                metavar="TOOL_A:STATUS:TOOL_B",
                help="require a correlated TOOL_A result with STATUS before each TOOL_B call",
            )

    preview = commands.add_parser(
        "preview-test",
        help="preview a detector test skeleton; optionally save after confirmation",
    )
    preview.add_argument("trace_file", help="path to a .json or .jsonl trace")
    preview.add_argument(
        "--write",
        metavar="PATH.py",
        help="prompt before saving the preview to a new .py file",
    )
    preview_options = preview.add_mutually_exclusive_group(required=True)
    preview_options.add_argument(
        "--expected-tools",
        nargs="+",
        metavar="TOOL",
        help="expected exact tool order to encode in the preview",
    )
    preview_options.add_argument(
        "--tool-before",
        metavar="TOOL_A:TOOL_B",
        help="require TOOL_A before TOOL_B in the preview",
    )
    preview_options.add_argument(
        "--tool-result-before",
        metavar="TOOL_A:TOOL_B",
        help="require a correlated TOOL_A result before TOOL_B in the preview",
    )
    preview_options.add_argument(
        "--tool-result-status-before",
        metavar="TOOL_A:STATUS:TOOL_B",
        help="require a correlated TOOL_A result with STATUS before TOOL_B in the preview",
    )
    preview_options.add_argument(
        "--require-argument",
        metavar="TOOL:ARG",
        help="require a top-level argument name on a tool call in the preview",
    )
    preview_options.add_argument(
        "--argument-type",
        metavar="TOOL:ARG:TYPE",
        help="require a top-level JSON argument type in the preview",
    )
    preview_options.add_argument(
        "--argument-value",
        action="append",
        default=None,
        metavar="TOOL:ARG:VALUE",
        help="allow an exact string argument value; repeat to add alternatives",
    )
    preview_options.add_argument(
        "--argument-range",
        action="append",
        default=None,
        metavar="TOOL:ARG:MIN:MAX",
        help="check a numeric argument range; leave MIN or MAX empty for an open bound",
    )

    sanitize = commands.add_parser(
        "sanitize",
        help="write a redacted copy of a trace to a new file",
    )
    sanitize.add_argument("trace_file", help="input .json or .jsonl trace")
    sanitize.add_argument(
        "--output",
        required=True,
        help="new .json or .jsonl output file (existing files are not overwritten)",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return its process exit code."""
    args = _build_parser().parse_args(argv)

    try:
        trace = read_trace_file(args.trace_file)
    except (TraceFileError, TraceFormatError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.command == "validate":
        count = len(trace.events)
        unit = "event" if count == 1 else "events"
        print(f"Valid trace ({count} {unit})")
        return 0

    if args.command == "sanitize":
        try:
            byte_count = write_trace_file(trace, args.output)
        except (TraceFileError, TraceFormatError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"Sanitized trace written ({byte_count} bytes).")
        return 0

    if args.command == "preview-test":
        try:
            invariant: TraceInvariant
            if args.expected_tools is not None:
                invariant = ToolSequenceInvariant(
                    invariant_id="cli-preview-sequence",
                    expected_tools=tuple(args.expected_tools),
                )
                rule_id = "declared-tool-sequence"
            elif args.tool_before is not None:
                tools = args.tool_before.split(":")
                if len(tools) != 2 or any(not tool.strip() for tool in tools):
                    raise ValueError("invalid preview configuration")
                invariant = ToolPrecedenceInvariant(
                    invariant_id="cli-preview-precedence",
                    prerequisite_tool=tools[0],
                    dependent_tool=tools[1],
                )
                rule_id = "declared-tool-precedence"
            elif args.tool_result_before is not None:
                tools = args.tool_result_before.split(":")
                if len(tools) != 2 or any(not tool.strip() for tool in tools):
                    raise ValueError("invalid preview configuration")
                invariant = ToolResultBeforeToolInvariant(
                    invariant_id="cli-preview-result-before-tool",
                    prerequisite_tool=tools[0],
                    dependent_tool=tools[1],
                )
                rule_id = "tool-result-before-tool"
            elif args.tool_result_status_before is not None:
                parts = args.tool_result_status_before.split(":")
                if len(parts) != 3 or any(not part.strip() for part in parts):
                    raise ValueError("invalid preview configuration")
                prerequisite_tool, expected_status, dependent_tool = (
                    part.strip() for part in parts
                )
                invariant = ToolResultStatusBeforeToolInvariant(
                    invariant_id="cli-preview-result-status-before-tool",
                    prerequisite_tool=prerequisite_tool,
                    dependent_tool=dependent_tool,
                    expected_status=expected_status,
                )
                rule_id = "tool-result-status-before-tool"
            elif args.require_argument is not None:
                tool_name, separator, argument_name = args.require_argument.partition(":")
                if not separator or not tool_name.strip() or not argument_name.strip():
                    raise ValueError("invalid preview configuration")
                invariant = ToolArgumentsInvariant(
                    invariant_id="cli-preview-required-argument",
                    tool_name=tool_name.strip(),
                    required_arguments=frozenset({argument_name.strip()}),
                )
                rule_id = "required-tool-arguments"
            elif args.argument_type is not None:
                parts = args.argument_type.split(":")
                if len(parts) != 3 or any(not value.strip() for value in parts):
                    raise ValueError("invalid preview configuration")
                tool_name, argument_name, value_type = (value.strip() for value in parts)
                invariant = ToolArgumentTypesInvariant(
                    invariant_id="cli-preview-argument-type",
                    tool_name=tool_name,
                    argument_types={argument_name: value_type},
                )
                rule_id = "tool-argument-types"
            elif args.argument_value is not None:
                selected_tool: str | None = None
                allowed_values: dict[str, set[str]] = {}
                for specification in args.argument_value:
                    tool_name, separator, remainder = specification.partition(":")
                    argument_name, second_separator, value = remainder.partition(":")
                    if (
                        not separator
                        or not second_separator
                        or not tool_name.strip()
                        or not argument_name.strip()
                    ):
                        raise ValueError("invalid preview configuration")
                    tool_name = tool_name.strip()
                    argument_name = argument_name.strip()
                    if selected_tool is not None and selected_tool != tool_name:
                        raise ValueError("invalid preview configuration")
                    selected_tool = tool_name
                    allowed_values.setdefault(argument_name, set()).add(value)
                if selected_tool is None:
                    raise ValueError("invalid preview configuration")
                invariant = ToolArgumentValuesInvariant(
                    invariant_id="cli-preview-argument-values",
                    tool_name=selected_tool,
                    allowed_values={
                        name: frozenset(values) for name, values in allowed_values.items()
                    },
                )
                rule_id = "tool-argument-values"
            else:
                selected_tool = None
                preview_argument_ranges: dict[
                    str, tuple[int | float | None, int | float | None]
                ] = {}
                for specification in args.argument_range:
                    parts = specification.split(":")
                    if len(parts) != 4 or not parts[0].strip() or not parts[1].strip():
                        raise ValueError("invalid preview configuration")
                    tool_name, argument_name = parts[0].strip(), parts[1].strip()
                    lower = _parse_range_bound(parts[2])
                    upper = _parse_range_bound(parts[3])
                    if lower is None and upper is None:
                        raise ValueError("invalid preview configuration")
                    if selected_tool is not None and selected_tool != tool_name:
                        raise ValueError("invalid preview configuration")
                    selected_tool = tool_name
                    selected_range = (lower, upper)
                    if (
                        argument_name in preview_argument_ranges
                        and preview_argument_ranges[argument_name] != selected_range
                    ):
                        raise ValueError("invalid preview configuration")
                    preview_argument_ranges[argument_name] = selected_range
                if selected_tool is None:
                    raise ValueError("invalid preview configuration")
                invariant = ToolArgumentRangesInvariant(
                    invariant_id="cli-preview-argument-ranges",
                    tool_name=selected_tool,
                    argument_ranges=preview_argument_ranges,
                )
                rule_id = "tool-argument-ranges"
            findings = analyze_trace(trace, invariants=(invariant,))
        except (TypeError, ValueError):
            print("error: invalid preview configuration", file=sys.stderr)
            return 1
        finding = next(
            (item for item in findings if item.rule_id == rule_id),
            None,
        )
        if finding is None:
            print("error: no matching finding is available for preview", file=sys.stderr)
            return 1
        try:
            preview = preview_regression_test(trace, finding, invariant)
        except RegressionPreviewError:
            print("error: preview could not be generated", file=sys.stderr)
            return 1
        if args.write is None:
            print("Preview only: not saved or executed; review required")
        else:
            print("Preview only: not executed; review required before saving")
        print(f"Finding: {preview.finding_id}")
        print(f"Explanation: {preview.explanation}")
        print(preview.source)
        if args.write is None:
            return 0
        if not sys.stdin.isatty():
            print(
                "error: saving a preview requires an interactive terminal",
                file=sys.stderr,
            )
            return 1
        try:
            confirmation = input("Type 'yes' to save the test template: ")
        except EOFError:
            confirmation = ""
        if confirmation.strip().casefold() != "yes":
            print("Test template not saved.")
            return 0
        try:
            byte_count = write_regression_test_preview(preview, args.write)
        except RegressionTestWriteError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"Test template saved ({byte_count} bytes).")
        return 0

    if args.command == "analyze":
        invariants: list[TraceInvariant] = []
        if args.expected_tools is not None:
            try:
                invariants.append(
                    ToolSequenceInvariant(
                        invariant_id="cli-tool-sequence",
                        expected_tools=tuple(args.expected_tools),
                    )
                )
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
        required_arguments: dict[str, set[str]] = {}
        for requirement in args.require_argument or ():
            tool_name, separator, argument_name = requirement.partition(":")
            if not separator or not tool_name.strip() or not argument_name.strip():
                print("error: --require-argument must use TOOL:ARG", file=sys.stderr)
                return 1
            tool_name = tool_name.strip()
            argument_name = argument_name.strip()
            required_arguments.setdefault(tool_name, set()).add(argument_name)
        for index, (tool_name, names) in enumerate(required_arguments.items(), start=1):
            try:
                invariants.append(
                    ToolArgumentsInvariant(
                        invariant_id=f"cli-arguments-{index}",
                        tool_name=tool_name,
                        required_arguments=frozenset(names),
                    )
                )
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
        argument_types: dict[str, dict[str, str]] = {}
        for specification in args.argument_type or ():
            tool_name, separator, remainder = specification.partition(":")
            argument_name, second_separator, value_type = remainder.partition(":")
            if (
                not separator
                or not second_separator
                or not tool_name.strip()
                or not argument_name.strip()
                or not value_type.strip()
            ):
                print("error: --argument-type must use TOOL:ARG:TYPE", file=sys.stderr)
                return 1
            tool_name = tool_name.strip()
            argument_name = argument_name.strip()
            value_type = value_type.strip()
            tool_types = argument_types.setdefault(tool_name, {})
            if argument_name in tool_types and tool_types[argument_name] != value_type:
                print("error: conflicting --argument-type values", file=sys.stderr)
                return 1
            tool_types[argument_name] = value_type
        for index, (tool_name, types) in enumerate(argument_types.items(), start=1):
            try:
                invariants.append(
                    ToolArgumentTypesInvariant(
                        invariant_id=f"cli-argument-types-{index}",
                        tool_name=tool_name,
                        argument_types=types,
                    )
                )
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
        allowed_argument_values: dict[str, dict[str, set[str]]] = {}
        for specification in args.argument_value or ():
            tool_name, separator, remainder = specification.partition(":")
            argument_name, second_separator, value = remainder.partition(":")
            if (
                not separator
                or not second_separator
                or not tool_name.strip()
                or not argument_name.strip()
            ):
                print(
                    "error: --argument-value must use TOOL:ARG:VALUE",
                    file=sys.stderr,
                )
                return 1
            tool_name = tool_name.strip()
            argument_name = argument_name.strip()
            allowed_argument_values.setdefault(tool_name, {}).setdefault(argument_name, set()).add(
                value
            )
        for index, (tool_name, values_by_argument) in enumerate(
            allowed_argument_values.items(), start=1
        ):
            try:
                invariants.append(
                    ToolArgumentValuesInvariant(
                        invariant_id=f"cli-argument-values-{index}",
                        tool_name=tool_name,
                        allowed_values={
                            name: frozenset(values) for name, values in values_by_argument.items()
                        },
                    )
                )
            except ValueError:
                print("error: invalid --argument-value configuration", file=sys.stderr)
                return 1
        argument_ranges: dict[str, dict[str, tuple[int | float | None, int | float | None]]] = {}
        for specification in args.argument_range or ():
            parts = specification.split(":")
            if len(parts) != 4 or not parts[0].strip() or not parts[1].strip():
                print(
                    "error: --argument-range must use TOOL:ARG:MIN:MAX",
                    file=sys.stderr,
                )
                return 1
            tool_name, argument_name = parts[0].strip(), parts[1].strip()
            try:
                lower = _parse_range_bound(parts[2])
                upper = _parse_range_bound(parts[3])
            except ValueError:
                print(
                    "error: --argument-range needs finite numeric bounds and at least one bound",
                    file=sys.stderr,
                )
                return 1
            if lower is None and upper is None:
                print(
                    "error: --argument-range needs finite numeric bounds and at least one bound",
                    file=sys.stderr,
                )
                return 1
            tool_ranges = argument_ranges.setdefault(tool_name, {})
            selected_range = (lower, upper)
            if argument_name in tool_ranges and tool_ranges[argument_name] != selected_range:
                print("error: conflicting --argument-range values", file=sys.stderr)
                return 1
            tool_ranges[argument_name] = selected_range
        for index, (tool_name, ranges) in enumerate(argument_ranges.items(), start=1):
            try:
                invariants.append(
                    ToolArgumentRangesInvariant(
                        invariant_id=f"cli-argument-ranges-{index}",
                        tool_name=tool_name,
                        argument_ranges=ranges,
                    )
                )
            except ValueError:
                print("error: invalid --argument-range configuration", file=sys.stderr)
                return 1
        for index, specification in enumerate(args.tool_result_before or (), start=1):
            tools = specification.split(":")
            if len(tools) != 2 or any(not tool.strip() for tool in tools):
                print(
                    "error: --tool-result-before must use TOOL_A:TOOL_B",
                    file=sys.stderr,
                )
                return 1
            try:
                invariants.append(
                    ToolResultBeforeToolInvariant(
                        invariant_id=f"cli-tool-result-before-{index}",
                        prerequisite_tool=tools[0],
                        dependent_tool=tools[1],
                    )
                )
            except ValueError:
                print(
                    "error: invalid --tool-result-before configuration",
                    file=sys.stderr,
                )
                return 1
        for index, specification in enumerate(args.tool_result_status_before or (), start=1):
            parts = specification.split(":")
            if len(parts) != 3 or any(not part.strip() for part in parts):
                print(
                    "error: --tool-result-status-before must use TOOL_A:STATUS:TOOL_B",
                    file=sys.stderr,
                )
                return 1
            prerequisite_tool, expected_status, dependent_tool = (part.strip() for part in parts)
            try:
                invariants.append(
                    ToolResultStatusBeforeToolInvariant(
                        invariant_id=f"cli-tool-result-status-before-{index}",
                        prerequisite_tool=prerequisite_tool,
                        dependent_tool=dependent_tool,
                        expected_status=expected_status,
                    )
                )
            except ValueError:
                print(
                    "error: invalid --tool-result-status-before configuration",
                    file=sys.stderr,
                )
                return 1
        for index, specification in enumerate(args.tool_before or (), start=1):
            tools = specification.split(":")
            if len(tools) != 2 or any(not tool.strip() for tool in tools):
                print("error: --tool-before must use TOOL_A:TOOL_B", file=sys.stderr)
                return 1
            try:
                invariants.append(
                    ToolPrecedenceInvariant(
                        invariant_id=f"cli-tool-precedence-{index}",
                        prerequisite_tool=tools[0],
                        dependent_tool=tools[1],
                    )
                )
            except ValueError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
        findings = analyze_trace(trace, invariants=invariants)
        print(f"Findings: {len(findings)}")
        for finding in findings:
            print(f"  [{finding.severity.value}] {finding.summary} ({finding.finding_id})")
            for evidence in finding.evidence:
                print(f"    evidence: step {evidence.step_index}, event {evidence.event_id}")
            print(f"    rule: {finding.rule_id} v{finding.rule_version}")
            print(
                f"    category: {finding.category}; "
                f"confidence: {finding.confidence}; "
                f"deterministic: {finding.deterministic}"
            )
            print(f"    limitation: {finding.limitations}")
        return 0

    sanitized_trace = redact_trace(trace)
    print(f"Run: {sanitized_trace.run_id}")
    print(f"Events: {len(sanitized_trace.events)}")
    for event in sanitized_trace.events:
        correlation = (
            f" correlation={event.correlation_id}"
            if event.correlation_id is not None
            else ""
        )
        print(
            f"  {event.step_index} event={event.event_id} {event.kind.value} "
            f"@ {event.timestamp.isoformat()}{correlation}"
        )
    return 0


def _parse_range_bound(text: str) -> int | float | None:
    """Parse an optional finite numeric bound without exposing its input."""
    normalized = text.strip()
    if not normalized:
        return None
    try:
        return int(normalized, 10)
    except ValueError:
        pass
    try:
        value = float(normalized)
    except (OverflowError, ValueError) as exc:
        raise ValueError("invalid numeric bound") from exc
    if not math.isfinite(value):
        raise ValueError("numeric bound must be finite")
    return value


if __name__ == "__main__":
    raise SystemExit(main())
