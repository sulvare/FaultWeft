"""Command-line interface for working with local traces."""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any, NoReturn

from faultweft.analysis import (
    Finding,
    KnownToolsInvariant,
    ToolArgumentsInvariant,
    ToolArgumentTypesInvariant,
    ToolArgumentRangesInvariant,
    ToolArgumentValuesInvariant,
    ToolPrecedenceInvariant,
    ToolResultBeforeToolInvariant,
    ToolResultStatusBeforeToolInvariant,
    ToolSequenceInvariant,
    TraceAnalysisError,
    TraceInvariant,
    analyze_trace,
)
from faultweft.comparison import ReplayComparison, ReplayComparisonError, compare_traces
from faultweft.ingest._file_reader import TraceFileError
from faultweft.ingest.files import read_trace_file, write_trace_file
from faultweft.models import EventKind, Trace
from faultweft.regression import RegressionPreviewError, preview_regression_test
from faultweft.redaction import RedactionPolicy, redact_trace, redaction_warnings
from faultweft.regression_files import (
    RegressionTestWriteError,
    write_regression_test_preview,
)
from faultweft.regression_runner import (
    TrustedTestPathError,
    resolve_trusted_test_target,
    run_trusted_test,
)
from faultweft.retention import RetentionError, RetentionPolicy, cleanup_expired_trace_files
from faultweft.serialization import SCHEMA_VERSION, TraceFormatError

EXIT_SUCCESS = 0
EXIT_VALIDATION_ERROR = 2
EXIT_TEST_FAILED = 1
EXIT_FILE_ERROR = 3
EXIT_UNSUPPORTED_SCHEMA = 4
EXIT_USAGE_ERROR = 64
MAX_REPORT_BYTES = 1024 * 1024
_PARSER_ERROR_FORMAT = "text"
_FINDING_CODES = {
    "explicit-error-event": "ERROR.EXPLICIT_ERROR_EVENT",
    "failed-tool-result": "TOOL.FAILED_RESULT",
    "missing-tool-result": "SEQUENCE.MISSING_TOOL_RESULT",
    "event-after-run-finished": "LIFECYCLE.EVENT_AFTER_RUN_FINISHED",
    "duplicate-run-finished": "LIFECYCLE.DUPLICATE_RUN_FINISHED",
    "tool-result-without-call": "SEQUENCE.TOOL_RESULT_WITHOUT_CALL",
    "repeated-failed-tool-call": "RETRY.REPEATED_FAILED_TOOL_CALL",
    "declared-tool-sequence": "SEQUENCE.DECLARED_TOOL_SEQUENCE",
    "declared-tool-precedence": "SEQUENCE.DECLARED_TOOL_PRECEDENCE",
    "tool-result-before-tool": "SEQUENCE.TOOL_RESULT_BEFORE_TOOL",
    "tool-result-status-before-tool": "SEQUENCE.TOOL_RESULT_STATUS_BEFORE_TOOL",
    "required-tool-arguments": "TOOL.REQUIRED_ARGUMENT_MISSING",
    "tool-argument-types": "TOOL.ARGUMENT_TYPE_MISMATCH",
    "tool-argument-values": "TOOL.ARGUMENT_VALUE_OUT_OF_ALLOWLIST",
    "tool-argument-ranges": "TOOL.ARGUMENT_OUT_OF_RANGE",
    "unknown-tool": "TOOL.UNKNOWN_NAME",
}


class _FaultWeftArgumentParser(argparse.ArgumentParser):
    """Use documented exit codes and concise, optionally structured errors."""

    def error(self, message: str) -> NoReturn:
        del message
        if _PARSER_ERROR_FORMAT == "text":
            self.print_usage(sys.stderr)
            print("error: invalid command-line arguments", file=sys.stderr)
        else:
            _emit_error(
                "Invalid command-line arguments",
                output_format="json",
                code="CLI.INVALID_ARGUMENTS",
                exit_code=EXIT_USAGE_ERROR,
            )
        raise SystemExit(EXIT_USAGE_ERROR)


def _requested_format(arguments: Sequence[str]) -> str:
    for index, argument in enumerate(arguments):
        if argument == "--format" and index + 1 < len(arguments):
            if arguments[index + 1] == "json":
                return "json"
        if argument == "--format=json":
            return "json"
    return "text"


def _emit_error(
    message: str,
    *,
    output_format: str,
    code: str,
    exit_code: int,
    path: str | None = None,
    line: int | None = None,
) -> int:
    if output_format == "json":
        print(
            json.dumps(
                {
                    "code": code,
                    "path": path,
                    "line": line,
                    "severity": "error",
                    "message": message,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            file=sys.stderr,
        )
    else:
        print(f"error: {message}", file=sys.stderr)
    return exit_code


def _emit_trace_error(exc: TraceFileError | TraceFormatError, output_format: str) -> int:
    if isinstance(exc, TraceFileError):
        code = exc.machine_code
        exit_code = EXIT_FILE_ERROR
        message = "Trace file could not be read or written"
        path = None
        line = None
    else:
        code = exc.machine_code
        unsupported_schema = code in {
            "SCHEMA.UNSUPPORTED",
            "JSONL.UNSUPPORTED_SCHEMA_VERSION",
        }
        exit_code = EXIT_UNSUPPORTED_SCHEMA if unsupported_schema else EXIT_VALIDATION_ERROR
        if unsupported_schema:
            message = "Unsupported trace schema version"
        elif code.startswith("JSONL."):
            message = "Invalid JSONL trace"
        elif code.startswith("JSON."):
            message = "Invalid JSON trace"
        else:
            message = "Trace validation failed"
        path = exc.path
        line = exc.line

    if output_format == "text":
        if isinstance(exc, TraceFileError):
            message = str(exc)
        else:
            location = exc.path
            if exc.line is not None:
                location += f" line {exc.line}"
            message = f"{code} at {location}"
    return _emit_error(
        message,
        output_format=output_format,
        code=code,
        exit_code=exit_code,
        path=path,
        line=line,
    )


def _emit_argument_error(message: str, output_format: str = "text") -> int:
    return _emit_error(
        message.removeprefix("error: ")
        if output_format == "text"
        else "Invalid command-line arguments",
        output_format=output_format,
        code="CLI.INVALID_ARGUMENTS",
        exit_code=EXIT_USAGE_ERROR,
    )


def _trace_summary(trace: Trace, *, include_events: bool = True) -> dict[str, Any]:
    safe_trace = redact_trace(trace)
    event_kinds = Counter(event.kind.value for event in safe_trace.events)
    timestamps = [event.timestamp for event in safe_trace.events]
    summary: dict[str, Any] = {
        "trace_id": safe_trace.trace_id,
        "run_id": safe_trace.run_id,
        "schema_version": SCHEMA_VERSION,
        "event_count": len(safe_trace.events),
        "time_range": {
            "start": min(timestamps).isoformat(),
            "end": max(timestamps).isoformat(),
        },
        "event_kind_counts": dict(sorted(event_kinds.items())),
        "tool_call_count": sum(event.kind is EventKind.TOOL_CALL for event in safe_trace.events),
        "tool_result_count": sum(
            event.kind is EventKind.TOOL_RESULT for event in safe_trace.events
        ),
        "validation_summary": {
            "status": "valid",
            "message": "Schema, event fields, identifiers, and ordering are valid.",
        },
    }
    if include_events:
        summary["events"] = [
            {
                "event_index": index,
                "step_index": event.step_index,
                "event_id": event.event_id,
                "kind": event.kind.value,
                "timestamp": event.timestamp.isoformat(),
                "correlation_id": event.correlation_id,
                "parent_event_id": event.parent_event_id,
                "duration_ms": event.duration_ms,
            }
            for index, event in enumerate(safe_trace.events)
        ]
    return summary


def _source_event_lines(trace_file: str, trace: Trace) -> dict[int, int]:
    """Map JSONL event steps to physical lines when source layout is known."""
    if Path(trace_file).suffix.lower() != ".jsonl":
        return {}
    try:
        with Path(trace_file).expanduser().open("rb") as stream:
            first_line = stream.readline()
        first_record = json.loads(first_line.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    legacy_header = isinstance(first_record, dict) and first_record.get("record_type") == "trace"
    first_event_line = 2 if legacy_header else 1
    return {event.step_index: first_event_line + index for index, event in enumerate(trace.events)}


def _known_tools_invariant(
    tool_names: Sequence[str] | None,
    *,
    invariant_id: str = "cli-known-tools",
) -> KnownToolsInvariant | None:
    if tool_names is None:
        return None
    return KnownToolsInvariant(invariant_id, frozenset(tool_names))


def _finding_data(
    finding: Finding,
    trace: Trace,
    source_lines: dict[int, int] | None = None,
) -> dict[str, Any]:
    event_indexes = {event.step_index: index for index, event in enumerate(trace.events)}
    selected_lines = source_lines or {}
    evidence = [
        {
            "event_id": item.event_id,
            "step_index": item.step_index,
            "path": f"$.events[{event_indexes[item.step_index]}]"
            if item.step_index in event_indexes
            else "$.events",
            "line": selected_lines.get(item.step_index),
        }
        for item in finding.evidence
    ]
    return {
        "finding_id": finding.finding_id,
        "code": _FINDING_CODES.get(
            finding.rule_id,
            f"ANALYSIS.{finding.rule_id.replace('-', '_').upper()}",
        ),
        "path": evidence[0]["path"] if evidence else "$.events",
        "line": evidence[0]["line"] if evidence else None,
        "severity": finding.severity.value,
        "message": finding.summary,
        "category": finding.category,
        "rule_id": finding.rule_id,
        "detector_version": finding.rule_version,
        "confidence": finding.confidence,
        "deterministic": finding.deterministic,
        "evidence": evidence,
        "limitations": finding.limitations,
        "suggested_reproduction": (
            "Recreate the trace with a synthetic or trusted test run, then rerun this "
            "detector. This command does not execute the agent or its tools."
        ),
    }


def _json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"


def _inspect_text(summary: dict[str, Any]) -> str:
    time_range = summary["time_range"]
    lines = [
        f"Trace ID: {summary['trace_id']}",
        f"Run: {summary['run_id']}",
        f"Schema version: {summary['schema_version']}",
        f"Events: {summary['event_count']}",
        f"Time range: {time_range['start']} - {time_range['end']}",
        "Event kinds:",
    ]
    lines.extend(f"  {kind}: {count}" for kind, count in summary["event_kind_counts"].items())
    lines.extend(
        (
            f"Tool calls: {summary['tool_call_count']}",
            f"Tool results: {summary['tool_result_count']}",
            f"Validation: {summary['validation_summary']['status']} - "
            f"{summary['validation_summary']['message']}",
            "Events:",
        )
    )
    for event in summary["events"]:
        correlation = (
            f" correlation={event['correlation_id']}" if event["correlation_id"] is not None else ""
        )
        parent = (
            f" parent={event['parent_event_id']}" if event["parent_event_id"] is not None else ""
        )
        duration = (
            f" duration_ms={event['duration_ms']}" if event["duration_ms"] is not None else ""
        )
        lines.append(
            f"  {event['event_index']} step={event['step_index']} "
            f"event={event['event_id']} {event['kind']} @ {event['timestamp']}"
            f"{correlation}{parent}{duration}"
        )
    return "\n".join(lines) + "\n"


def _report_text_header(report: dict[str, Any]) -> str:
    trace = report["trace"]
    lines = [
        f"Trace report ({report['report_version']})",
        f"Trace ID: {trace['trace_id']}",
        f"Run ID: {trace['run_id']}",
        f"Schema version: {trace['schema_version']}",
        f"Events: {trace['event_count']}",
        f"Findings: {report['finding_count']}",
    ]
    if report["truncated"]:
        lines.append(f"Output truncated at {MAX_REPORT_BYTES} bytes.")
    return "\n".join(lines)


def _report_finding_text(finding: dict[str, Any]) -> str:
    evidence_paths = (
        ", ".join(
            f"{item['path']} (line {item['line']})" if item["line"] is not None else item["path"]
            for item in finding["evidence"]
        )
        or "none"
    )
    return (
        f"\n\n[{finding['severity']}] {finding['message']} ({finding['finding_id']})"
        f"\n  category: {finding['category']}"
        f"\n  detector: {finding['rule_id']} v{finding['detector_version']}"
        f"\n  evidence: {evidence_paths}"
        f"\n  limitations: {finding['limitations']}"
        f"\n  suggested reproduction: {finding['suggested_reproduction']}"
    )


def _report_text(report: dict[str, Any]) -> str:
    finding_blocks = "".join(_report_finding_text(item) for item in report["findings"])
    return f"{_report_text_header(report)}{finding_blocks}\n"


def _bounded_report(
    trace: Trace,
    findings: Sequence[Finding],
    output_format: str,
    source_lines: dict[int, int] | None = None,
) -> tuple[dict[str, Any], str]:
    report: dict[str, Any] = {
        "report_version": "1.0",
        "trace": _trace_summary(trace, include_events=False),
        "finding_count": len(findings),
        "truncated": True,
        "findings": [],
        "max_output_bytes": MAX_REPORT_BYTES,
    }
    if output_format == "json":
        base_size = len(_json_text(report).encode("utf-8"))
        selected_size = 0
        for finding in findings:
            item = _finding_data(finding, trace, source_lines)
            item_size = len(_json_text(item).encode("utf-8")) - 1
            delta = item_size + (1 if report["findings"] else 0)
            if base_size + selected_size + delta > MAX_REPORT_BYTES:
                report["truncated"] = True
                break
            report["findings"].append(item)
            selected_size += delta
        else:
            report["truncated"] = False
        output = _json_text(report)
    else:
        report["truncated"] = True
        base_size = len(_report_text_header(report).encode("utf-8")) + 1
        selected_size = 0
        for finding in findings:
            item = _finding_data(finding, trace, source_lines)
            item_size = len(_report_finding_text(item).encode("utf-8"))
            if base_size + selected_size + item_size > MAX_REPORT_BYTES:
                break
            report["findings"].append(item)
            selected_size += item_size
        else:
            report["truncated"] = False
        output = _report_text(report)
    if len(output.encode("utf-8")) > MAX_REPORT_BYTES:
        raise ValueError("report summary exceeds the configured output limit")
    return report, output


def _bounded_comparison(comparison: ReplayComparison, output_format: str) -> str:
    """Format a privacy-safe comparison report within the CLI output limit."""
    data = comparison.to_dict()
    if output_format == "json":
        report = {
            **data,
            "differences": [],
            "issues": [],
            "truncated": False,
            "max_output_bytes": MAX_REPORT_BYTES,
        }
        selected_size = len(_json_text(report).encode("utf-8"))
        stopped = False
        for key in ("differences", "issues"):
            for item in data[key]:
                item_size = len(
                    json.dumps(item, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                )
                delta = item_size + (1 if report[key] else 0)
                if selected_size + delta > MAX_REPORT_BYTES:
                    stopped = True
                    break
                report[key].append(item)
                selected_size += delta
            if stopped:
                break
        report["truncated"] = stopped
        return _json_text(report)

    lines = [
        f"Replay comparison: {data['status']}",
        f"Differences: {data['difference_count']}",
        f"Incomplete trace conditions: {data['issue_count']}",
    ]
    detail_lines = [
        f"  {item['category']} (baseline step {item['baseline_step_index']}, "
        f"candidate step {item['candidate_step_index']})"
        for item in data["differences"]
    ]
    detail_lines.extend(
        f"  incomplete {item['side']}: {item['code']} (step {item['step_index']})"
        for item in data["issues"]
    )
    output = "\n".join(lines) + "\n"
    selected_size = len(output.encode("utf-8"))
    for detail in detail_lines:
        block = detail + "\n"
        block_size = len(block.encode("utf-8"))
        if selected_size + block_size > MAX_REPORT_BYTES:
            output += f"Output truncated at {MAX_REPORT_BYTES} bytes.\n"
            break
        output += block
        selected_size += block_size
    if len(output.encode("utf-8")) > MAX_REPORT_BYTES:
        return (
            f"Replay comparison: {data['status']}\nOutput truncated at {MAX_REPORT_BYTES} bytes.\n"
        )
    return output


def _build_parser() -> argparse.ArgumentParser:
    parser = _FaultWeftArgumentParser(
        prog="faultweft",
        description="Validate, inspect, analyze, compare, and sanitize local AI-agent traces.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (
        ("validate", "check a .json or .jsonl trace file"),
        ("inspect", "show a complete safe trace summary without payloads"),
        ("analyze", "find supported deterministic failure signals"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("trace_file", help="path to a .json or .jsonl trace")
        command.add_argument(
            "--format",
            choices=("text", "json"),
            default="text",
            dest="output_format",
            help="choose human-readable text or machine-readable JSON",
        )
        if name == "analyze":
            command.add_argument(
                "--known-tools",
                nargs="+",
                metavar="TOOL",
                help="detect tool calls outside this explicit allowlist",
            )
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

    compare = commands.add_parser(
        "compare",
        help="compare replay behavior in two local traces",
    )
    compare.add_argument("baseline_file", help="baseline .json or .jsonl trace")
    compare.add_argument("candidate_file", help="candidate .json or .jsonl trace")
    compare.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        dest="output_format",
        help="choose human-readable text or machine-readable JSON",
    )

    report = commands.add_parser("report", help="create a bounded trace and findings report")
    report.add_argument("trace_file", help="path to a .json or .jsonl trace")
    report.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        dest="output_format",
        help="choose human-readable text or machine-readable JSON",
    )
    report.add_argument(
        "--known-tools",
        nargs="+",
        metavar="TOOL",
        help="check tool calls against this explicit allowlist",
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
    preview.add_argument(
        "--test-root",
        default="tests",
        help="allowed directory for --write (default: tests)",
    )
    preview_options = preview.add_mutually_exclusive_group(required=True)
    preview_options.add_argument(
        "--known-tools",
        nargs="+",
        metavar="TOOL",
        help="allow only these exact tool names in the previewed test",
    )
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

    run_test = commands.add_parser(
        "run-test",
        help="run one explicitly approved trusted local pytest file",
    )
    run_test.add_argument("test_file", help="one .py test file inside --trusted-root")
    run_test.add_argument(
        "--trusted-root",
        required=True,
        help="directory containing test code you trust",
    )
    run_test.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="maximum run time in seconds (1-300; default: 30)",
    )
    run_test.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        dest="output_format",
        help="choose human-readable text or machine-readable JSON",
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
    sanitize.add_argument(
        "--no-scan-text",
        action="store_true",
        help="disable best-effort scanning of free-text values",
    )

    cleanup = commands.add_parser(
        "cleanup-traces",
        help="preview or delete expired trace files in one local directory",
    )
    cleanup.add_argument("directory", help="one existing folder; nested folders are not scanned")
    cleanup.add_argument(
        "--older-than-days",
        type=int,
        required=True,
        help="retention period in days (1-36500), based on last modification time",
    )
    cleanup.add_argument(
        "--apply",
        action="store_true",
        help="delete the listed files; without this flag the command only previews",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return its process exit code."""
    global _PARSER_ERROR_FORMAT
    arguments = list(argv) if argv is not None else sys.argv[1:]
    _PARSER_ERROR_FORMAT = _requested_format(arguments)
    args = _build_parser().parse_args(arguments)

    if args.command == "cleanup-traces":
        if not 1 <= args.older_than_days <= 36500:
            return _emit_argument_error("--older-than-days must be between 1 and 36500")
        retention_policy = RetentionPolicy(max_age=timedelta(days=args.older_than_days))
        try:
            cleanup_result = cleanup_expired_trace_files(
                args.directory,
                policy=retention_policy,
                dry_run=not args.apply,
            )
        except RetentionError:
            return _emit_error(
                "Trace cleanup could not access the selected folder",
                output_format="text",
                code="RETENTION.DIRECTORY_INVALID",
                exit_code=EXIT_FILE_ERROR,
            )
        if cleanup_result.dry_run:
            print(
                f"Dry run: {len(cleanup_result.candidates)} expired trace files would be removed. "
                "Pass --apply to delete them."
            )
        else:
            print(
                f"Cleanup finished: {len(cleanup_result.deleted)} deleted, "
                f"{len(cleanup_result.failed)} failed."
            )
        for name in cleanup_result.candidates:
            print(f"  {name}")
        if cleanup_result.skipped_links:
            print(f"Skipped links: {cleanup_result.skipped_links}.")
        if cleanup_result.skipped_changed:
            print(f"Skipped changed files: {cleanup_result.skipped_changed}.")
        if cleanup_result.failed:
            print(f"Could not inspect or remove {len(cleanup_result.failed)} files.")
            for name in cleanup_result.failed:
                print(f"  Failed: {name}")
        return EXIT_FILE_ERROR if cleanup_result.failed else EXIT_SUCCESS

    if args.command == "compare":
        traces: list[Trace] = []
        for path in (args.baseline_file, args.candidate_file):
            try:
                traces.append(read_trace_file(path))
            except (TraceFileError, TraceFormatError) as exc:
                return _emit_trace_error(exc, args.output_format)
        try:
            comparison = compare_traces(traces[0], traces[1])
        except ReplayComparisonError:
            return _emit_error(
                "Trace comparison could not be completed",
                output_format=args.output_format,
                code="COMPARE.INVALID_TRACE",
                exit_code=EXIT_VALIDATION_ERROR,
            )
        print(_bounded_comparison(comparison, args.output_format), end="")
        return EXIT_SUCCESS

    if args.command == "run-test":
        if not 1 <= args.timeout <= 300:
            return _emit_argument_error("--timeout must be between 1 and 300", args.output_format)
        try:
            target = resolve_trusted_test_target(
                args.test_file,
                trusted_root=args.trusted_root,
            )
        except TrustedTestPathError:
            return _emit_error(
                "test file must be inside the selected trusted root",
                output_format=args.output_format,
                code="TEST.PATH_INVALID",
                exit_code=EXIT_FILE_ERROR,
            )
        if not sys.stdin.isatty():
            return _emit_error(
                "running tests requires an interactive terminal",
                output_format=args.output_format,
                code="TEST.APPROVAL_REQUIRED",
                exit_code=EXIT_USAGE_ERROR,
            )
        print(
            "WARNING: this runs trusted local Python code with access to local files "
            "and the network; "
            "it is not a sandbox. The child process receives a reduced environment.",
            file=sys.stderr,
        )
        print(f"Trusted root: {target.root}", file=sys.stderr)
        print(f"Test file: {target.path}", file=sys.stderr)
        try:
            print("Type 'run' to execute this exact test: ", file=sys.stderr, end="", flush=True)
            confirmation = input()
        except EOFError:
            confirmation = ""
        if confirmation.strip().casefold() != "run":
            if args.output_format == "json":
                print(_json_text({"status": "not_run", "exit_code": None}), end="")
            else:
                print("Test not run.")
            return EXIT_SUCCESS

        test_result = run_trusted_test(
            target.path,
            trusted_root=target.root,
            approved=True,
            timeout_seconds=args.timeout,
        )
        if args.output_format == "json":
            print(
                _json_text(
                    {
                        "status": test_result.status,
                        "exit_code": test_result.exit_code,
                        "duration_seconds": test_result.duration_seconds,
                        "stdout": test_result.stdout,
                        "stderr": test_result.stderr,
                    }
                ),
                end="",
            )
        else:
            print(f"Regression test: {test_result.status}")
            if test_result.exit_code is not None:
                print(f"Exit code: {test_result.exit_code}")
            print(f"Duration: {test_result.duration_seconds:.3f}s")
            if test_result.stdout:
                print(test_result.stdout, end="" if test_result.stdout.endswith("\n") else "\n")
            if test_result.stderr:
                print(
                    test_result.stderr,
                    file=sys.stderr,
                    end="" if test_result.stderr.endswith("\n") else "\n",
                )

        if test_result.status == "passed":
            return EXIT_SUCCESS
        if test_result.status in {"failed", "timed_out"}:
            return EXIT_TEST_FAILED
        codes = {
            "runner_unavailable": "TEST.RUNNER_UNAVAILABLE",
            "runner_error": "TEST.RUNNER_ERROR",
            "approval_required": "TEST.APPROVAL_REQUIRED",
            "invalid_path": "TEST.PATH_INVALID",
            "invalid_timeout": "TEST.TIMEOUT_INVALID",
        }
        if test_result.status in {"runner_unavailable", "runner_error", "invalid_path"}:
            return EXIT_FILE_ERROR
        return _emit_error(
            "Test could not be run",
            output_format=args.output_format,
            code=codes.get(test_result.status, "TEST.RUNNER_ERROR"),
            exit_code=EXIT_FILE_ERROR,
        )

    try:
        trace = read_trace_file(args.trace_file)
    except (TraceFileError, TraceFormatError) as exc:
        return _emit_trace_error(exc, getattr(args, "output_format", "text"))

    if args.command == "validate":
        count = len(trace.events)
        unit = "event" if count == 1 else "events"
        if args.output_format == "json":
            print(
                _json_text({"valid": True, "schema_version": SCHEMA_VERSION, "event_count": count}),
                end="",
            )
        else:
            print(f"Valid trace ({count} {unit})")
        return EXIT_SUCCESS

    if args.command == "inspect":
        try:
            summary = _trace_summary(trace)
            if args.output_format == "json":
                print(_json_text(summary), end="")
            else:
                print(_inspect_text(summary), end="")
        except TraceFormatError as exc:
            return _emit_trace_error(exc, args.output_format)
        return EXIT_SUCCESS

    if args.command == "report":
        try:
            known_tools = _known_tools_invariant(args.known_tools)
        except ValueError:
            return _emit_argument_error("invalid --known-tools configuration", args.output_format)
        report_invariants = (known_tools,) if known_tools is not None else ()
        try:
            findings = analyze_trace(trace, invariants=report_invariants)
            source_lines = _source_event_lines(args.trace_file, trace)
            _, output = _bounded_report(
                trace,
                findings,
                args.output_format,
                source_lines,
            )
        except (TraceAnalysisError, TraceFormatError, ValueError):
            return _emit_error(
                "Report could not be generated",
                output_format=args.output_format,
                code="REPORT.INVALID_TRACE",
                exit_code=EXIT_VALIDATION_ERROR,
            )
        print(output, end="")
        return EXIT_SUCCESS

    if args.command == "sanitize":
        redaction_policy = RedactionPolicy(scan_text=not args.no_scan_text)
        try:
            byte_count = write_trace_file(trace, args.output, policy=redaction_policy)
        except (TraceFileError, TraceFormatError) as exc:
            return _emit_trace_error(exc, "text")
        print(f"Sanitized trace written ({byte_count} bytes).")
        for warning in redaction_warnings(redaction_policy):
            print(f"Warning: {warning}")
        return EXIT_SUCCESS

    if args.command == "preview-test":
        try:
            invariant: TraceInvariant
            if args.known_tools is not None:
                known_tools = _known_tools_invariant(
                    args.known_tools,
                    invariant_id="cli-preview-known-tools",
                )
                if known_tools is None:
                    raise ValueError("invalid preview configuration")
                invariant = known_tools
                rule_id = "unknown-tool"
            elif args.expected_tools is not None:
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
            return _emit_argument_error("invalid preview configuration")
        finding = next(
            (item for item in findings if item.rule_id == rule_id),
            None,
        )
        if finding is None:
            return _emit_error(
                "no matching finding is available for preview",
                output_format="text",
                code="ANALYSIS.NO_MATCHING_FINDING",
                exit_code=EXIT_VALIDATION_ERROR,
            )
        try:
            preview = preview_regression_test(trace, finding, invariant)
        except RegressionPreviewError:
            return _emit_error(
                "Preview could not be generated",
                output_format="text",
                code="PREVIEW.UNAVAILABLE",
                exit_code=EXIT_VALIDATION_ERROR,
            )
        if args.write is None:
            print("Preview only: not saved or executed; review required")
        else:
            print("Preview only: not executed; review required before saving")
        for warning in redaction_warnings():
            print(f"Privacy warning: {warning}")
        print(f"Finding: {preview.finding_id}")
        print(f"Explanation: {preview.explanation}")
        print(preview.source)
        if args.write is None:
            return EXIT_SUCCESS
        if not sys.stdin.isatty():
            return _emit_argument_error("saving a preview requires an interactive terminal")
        try:
            confirmation = input("Type 'yes' to save the test template: ")
        except EOFError:
            confirmation = ""
        if confirmation.strip().casefold() != "yes":
            print("Test template not saved.")
            return EXIT_SUCCESS
        try:
            byte_count = write_regression_test_preview(
                preview,
                args.write,
                allowed_root=args.test_root,
            )
        except RegressionTestWriteError:
            return _emit_error(
                "Cannot write preview file",
                output_format="text",
                code="FILE.IO",
                exit_code=EXIT_FILE_ERROR,
            )
        print(f"Test template saved ({byte_count} bytes).")
        return EXIT_SUCCESS

    if args.command == "analyze":
        invariants: list[TraceInvariant] = []
        try:
            known_tools = _known_tools_invariant(args.known_tools)
        except ValueError:
            return _emit_argument_error("invalid --known-tools configuration", args.output_format)
        if known_tools is not None:
            invariants.append(known_tools)
        if args.expected_tools is not None:
            try:
                invariants.append(
                    ToolSequenceInvariant(
                        invariant_id="cli-tool-sequence",
                        expected_tools=tuple(args.expected_tools),
                    )
                )
            except ValueError as exc:
                return _emit_argument_error(str(exc), args.output_format)
        required_arguments: dict[str, set[str]] = {}
        for requirement in args.require_argument or ():
            tool_name, separator, argument_name = requirement.partition(":")
            if not separator or not tool_name.strip() or not argument_name.strip():
                return _emit_argument_error(
                    "--require-argument must use TOOL:ARG", args.output_format
                )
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
                return _emit_argument_error(str(exc), args.output_format)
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
                return _emit_argument_error(
                    "--argument-type must use TOOL:ARG:TYPE", args.output_format
                )
            tool_name = tool_name.strip()
            argument_name = argument_name.strip()
            value_type = value_type.strip()
            tool_types = argument_types.setdefault(tool_name, {})
            if argument_name in tool_types and tool_types[argument_name] != value_type:
                return _emit_argument_error(
                    "conflicting --argument-type values", args.output_format
                )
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
                return _emit_argument_error(str(exc), args.output_format)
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
                return _emit_argument_error(
                    "--argument-value must use TOOL:ARG:VALUE", args.output_format
                )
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
                return _emit_argument_error(
                    "invalid --argument-value configuration", args.output_format
                )
        argument_ranges: dict[str, dict[str, tuple[int | float | None, int | float | None]]] = {}
        for specification in args.argument_range or ():
            parts = specification.split(":")
            if len(parts) != 4 or not parts[0].strip() or not parts[1].strip():
                return _emit_argument_error(
                    "--argument-range must use TOOL:ARG:MIN:MAX", args.output_format
                )
            tool_name, argument_name = parts[0].strip(), parts[1].strip()
            try:
                lower = _parse_range_bound(parts[2])
                upper = _parse_range_bound(parts[3])
            except ValueError:
                return _emit_argument_error(
                    "--argument-range needs finite numeric bounds and at least one bound",
                    args.output_format,
                )
            if lower is None and upper is None:
                return _emit_argument_error(
                    "--argument-range needs finite numeric bounds and at least one bound",
                    args.output_format,
                )
            tool_ranges = argument_ranges.setdefault(tool_name, {})
            selected_range = (lower, upper)
            if argument_name in tool_ranges and tool_ranges[argument_name] != selected_range:
                return _emit_argument_error(
                    "conflicting --argument-range values", args.output_format
                )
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
                return _emit_argument_error(
                    "invalid --argument-range configuration", args.output_format
                )
        for index, specification in enumerate(args.tool_result_before or (), start=1):
            tools = specification.split(":")
            if len(tools) != 2 or any(not tool.strip() for tool in tools):
                return _emit_argument_error(
                    "--tool-result-before must use TOOL_A:TOOL_B", args.output_format
                )
            try:
                invariants.append(
                    ToolResultBeforeToolInvariant(
                        invariant_id=f"cli-tool-result-before-{index}",
                        prerequisite_tool=tools[0],
                        dependent_tool=tools[1],
                    )
                )
            except ValueError:
                return _emit_argument_error(
                    "invalid --tool-result-before configuration", args.output_format
                )
        for index, specification in enumerate(args.tool_result_status_before or (), start=1):
            parts = specification.split(":")
            if len(parts) != 3 or any(not part.strip() for part in parts):
                return _emit_argument_error(
                    "--tool-result-status-before must use TOOL_A:STATUS:TOOL_B",
                    args.output_format,
                )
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
                return _emit_argument_error(
                    "invalid --tool-result-status-before configuration", args.output_format
                )
        for index, specification in enumerate(args.tool_before or (), start=1):
            tools = specification.split(":")
            if len(tools) != 2 or any(not tool.strip() for tool in tools):
                return _emit_argument_error(
                    "--tool-before must use TOOL_A:TOOL_B", args.output_format
                )
            try:
                invariants.append(
                    ToolPrecedenceInvariant(
                        invariant_id=f"cli-tool-precedence-{index}",
                        prerequisite_tool=tools[0],
                        dependent_tool=tools[1],
                    )
                )
            except ValueError as exc:
                return _emit_argument_error(str(exc), args.output_format)
        try:
            findings = analyze_trace(trace, invariants=invariants)
        except (TraceAnalysisError, TraceFormatError) as exc:
            if isinstance(exc, TraceFormatError):
                return _emit_trace_error(exc, args.output_format)
            return _emit_error(
                "Trace analysis failed",
                output_format=args.output_format,
                code="ANALYSIS.INVALID_TRACE",
                exit_code=EXIT_VALIDATION_ERROR,
            )
        if args.output_format == "json":
            source_lines = _source_event_lines(args.trace_file, trace)
            print(
                _json_text(
                    {
                        "finding_count": len(findings),
                        "findings": [
                            _finding_data(finding, trace, source_lines) for finding in findings
                        ],
                    }
                ),
                end="",
            )
        else:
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
        return EXIT_SUCCESS

    return EXIT_SUCCESS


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
