"""FaultWeft: local-first tooling for AI-agent trace debugging."""

from faultweft.models import (
    MAX_EVENT_PAYLOAD_BYTES,
    MAX_EVENT_PAYLOAD_DEPTH,
    MAX_TRACE_EVENTS,
    MAX_TRACE_PAYLOAD_BYTES,
    AgentEvent,
    EventKind,
    Trace,
)
from faultweft.sdk import TraceRecorder, TraceSession
from faultweft.replay import ReplayError, ReplayResult, TraceReplay
from faultweft.comparison import (
    ComparisonIssue,
    ComparisonStatus,
    DifferenceKind,
    ReplayComparison,
    ReplayComparisonError,
    ReplayDifference,
    compare_traces,
)
from faultweft.regression import (
    RegressionPreviewError,
    RegressionTestPreview,
    preview_regression_test,
)
from faultweft.regression_files import (
    RegressionTestWriteError,
    write_regression_test_preview,
)
from faultweft.regression_runner import TrustedTestResult, run_trusted_test
from faultweft.sandbox import UntrustedTestResult, run_untrusted_test
from faultweft.sandbox_provenance import SandboxImageProvenance
from faultweft.analysis import (
    EventEvidence,
    Finding,
    FindingSeverity,
    ToolArgumentsInvariant,
    KnownToolsInvariant,
    ToolArgumentTypesInvariant,
    ToolArgumentValuesInvariant,
    ToolArgumentRangesInvariant,
    ToolResultBeforeToolInvariant,
    ToolResultStatusBeforeToolInvariant,
    ToolPrecedenceInvariant,
    TraceAnalysisError,
    ToolSequenceInvariant,
    analyze_trace,
)
from faultweft.ingest.files import read_trace_file, write_trace_file
from faultweft.ingest._file_reader import TraceFileError
from faultweft.ingest.jsonl import (
    DEFAULT_MAX_TRACE_BYTES,
    TraceJsonlError,
    iter_trace_jsonl_lines,
    read_trace_jsonl_file,
    trace_from_jsonl,
    trace_from_jsonl_lines,
    trace_to_jsonl,
    write_trace_jsonl,
)
from faultweft.serialization import (
    SCHEMA_VERSION,
    TraceFormatError,
    trace_from_dict,
    trace_from_json,
    trace_to_dict,
    trace_to_json,
)
from faultweft.redaction import (
    DEFAULT_SENSITIVE_FIELDS,
    RedactionError,
    RedactionPolicy,
    redact_trace,
)

__all__ = [
    "AgentEvent",
    "DEFAULT_MAX_TRACE_BYTES",
    "DEFAULT_SENSITIVE_FIELDS",
    "EventKind",
    "ComparisonIssue",
    "ComparisonStatus",
    "DifferenceKind",
    "EventEvidence",
    "Finding",
    "FindingSeverity",
    "MAX_EVENT_PAYLOAD_BYTES",
    "MAX_EVENT_PAYLOAD_DEPTH",
    "MAX_TRACE_EVENTS",
    "MAX_TRACE_PAYLOAD_BYTES",
    "ToolArgumentsInvariant",
    "KnownToolsInvariant",
    "ToolArgumentTypesInvariant",
    "ToolArgumentValuesInvariant",
    "ToolArgumentRangesInvariant",
    "ToolResultBeforeToolInvariant",
    "ToolResultStatusBeforeToolInvariant",
    "ToolPrecedenceInvariant",
    "SCHEMA_VERSION",
    "Trace",
    "TraceFormatError",
    "TraceFileError",
    "TraceJsonlError",
    "TraceAnalysisError",
    "ToolSequenceInvariant",
    "TraceRecorder",
    "TraceSession",
    "TraceReplay",
    "SandboxImageProvenance",
    "ReplayError",
    "ReplayResult",
    "ReplayComparison",
    "ReplayComparisonError",
    "ReplayDifference",
    "compare_traces",
    "RegressionTestPreview",
    "RegressionPreviewError",
    "RegressionTestWriteError",
    "TrustedTestResult",
    "UntrustedTestResult",
    "preview_regression_test",
    "run_trusted_test",
    "run_untrusted_test",
    "write_regression_test_preview",
    "RedactionError",
    "RedactionPolicy",
    "trace_from_dict",
    "trace_from_json",
    "trace_from_jsonl",
    "trace_from_jsonl_lines",
    "trace_to_dict",
    "trace_to_json",
    "trace_to_jsonl",
    "iter_trace_jsonl_lines",
    "write_trace_jsonl",
    "read_trace_jsonl_file",
    "read_trace_file",
    "redact_trace",
    "analyze_trace",
    "write_trace_file",
]
__version__ = "0.1.0"
