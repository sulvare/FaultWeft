# FaultWeft

**Find. Reproduce. Prevent.**

FaultWeft is a local-first toolkit for turning AI-agent execution traces into reproducible regression tests. It is licensed under the Apache License 2.0; see [`LICENSE`](LICENSE). Copyright 2026 FaultWeft contributors.

> Status: early development. APIs are experimental and not production-ready.

## The problem

An agent can fail because it chose the wrong action, called a tool with invalid arguments, or performed steps in an unsafe order. A log may show what happened, but it does not automatically protect the project from the same failure happening again.

FaultWeft is being built around a small feedback loop:

1. Capture a run as structured events.
2. Inspect and validate the event sequence.
3. Turn a reviewed trace finding into a regression test.
4. Re-run the test after changing the agent.

## Design principles

- **Local-first:** traces stay on the developer's machine by default.
- **Inspectable:** event data and test results are plain, structured data.
- **Deterministic where possible:** test observable actions and invariants, not only exact model-generated wording.
- **Human-controlled:** generated tests and suggested fixes are reviewed by the developer.
- **Narrow before broad:** start with trace structure and tool-call behavior; do not claim to detect every agent failure.

## Current scope

The first milestone is a small Python core for recording, representing, replaying, and validating agent traces. `TraceRecorder` collects events in memory; it does not write files or make network requests. Call `snapshot()` to inspect the current non-empty trace, or `finish()` to append a `run_finished` event and get the completed trace. Public serializers, CLI output, replay results, and explicit file writes redact known sensitive field names, scan string values with configurable best-effort patterns, and replace structural IDs. Matching replay calls still uses original in-memory arguments. The core writes schema `1.0` and reads that schema plus legacy numeric versions 1, 2, and 3. JSONL file reading and writing process one event per line; a loaded `Trace` still holds its events in memory. Its CLI validates and inspects traces, sanitizes a copy, previews or explicitly removes expired local trace files, reports explicit error/status labels recorded in traces, checks explicitly declared tool and argument constraints, compares replay behavior between two traces, previews pytest skeletons for supported structural invariants, and can run one explicitly approved trusted local test.

Analysis findings describe trace events, recorded status labels, and caller-configured structural rules. FaultWeft does not judge whether natural-language answers are factually true; that requires a verifiable reference, which the current analyzer does not accept.

```python
from faultweft import EventKind, TraceRecorder, write_trace_file

recorder = TraceRecorder("demo-search")
recorder.record(
    EventKind.TOOL_CALL,
    {"name": "search", "arguments": {"query": "synthetic example"}},
    correlation_id="search-1",
)
in_progress = recorder.snapshot()  # Current trace, still in progress.
recorder.record(
    EventKind.TOOL_RESULT,
    {"name": "search", "status": "ok", "text": "Synthetic result."},
    correlation_id="search-1",
)
completed = recorder.finish()  # Adds run_finished and returns the completed trace.
write_trace_file(completed, "demo-search.json")  # Explicit, local, redacted persistence.
```

## Quick Start

You need Python 3.11 or newer. Run the commands from the project root. The virtual environment keeps FaultWeft's installation separate from other Python projects. These commands use its Python directly, so you do not need to activate it.

For a guided installation, release-wheel checksum verification, and the main CLI tasks, see the [User Guide](docs/USER_GUIDE.md). FaultWeft is not published to PyPI; repository access controls access to source and GitHub release assets. Planned release notes are in [CHANGELOG.md](CHANGELOG.md).

**Windows PowerShell:**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe examples\sdk_recording.py
.\.venv\Scripts\python.exe examples\end_to_end_synthetic.py
```

**macOS or Linux:**

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install .
./.venv/bin/python examples/sdk_recording.py
./.venv/bin/python examples/end_to_end_synthetic.py
```

The second example should include `Finding rule: declared-tool-sequence` and end with `Replay complete: 0 calls remaining`. The test name in the printed template may vary. Examples use synthetic data and do not save or execute the generated test. For development setup, see [Development](#development).

## Regression test cycle

After reviewing generated test code, FaultWeft can run one `.py` file under an explicitly selected trusted directory. Before asking, the command validates and displays the canonical test path and trust root; it then requires an interactive confirmation (`run`). It uses pytest with a 1–300 second timeout and returns status, exit code, duration, and bounded, best-effort-redacted output. It does not run a shell command, forward arbitrary pytest arguments, or pass the parent process's full environment. **This is not a sandbox:** the test can still read local files and use the network. Run only tests you trust.

The synthetic example shows the intended result. Run each command from the project root and type `run` at the prompt. The first test is expected to fail because it contains the regression; the corrected trace passes:

```text
faultweft run-test examples/regression_cycle/before_fix/test_regression.py --trusted-root examples/regression_cycle/before_fix
faultweft run-test examples/regression_cycle/after_fix/test_regression.py --trusted-root examples/regression_cycle/after_fix
```

Both examples use synthetic traces and require pytest to be installed. `preview-test --write` also restricts the new test file to `--test-root` (default `tests`); it never overwrites an existing file.

Each event payload is limited to 1 MiB of compact UTF-8 JSON and 64 nested object/array levels. A trace is limited to 10,000 events and 10 MiB total compact JSON across event payloads and trace metadata. If you stop recording without calling `finish()`, the trace remains partial and has no `run_finished` event. A snapshot is in memory only; it does not save a file. The recorder and core operate locally and do not make network requests.

## Local tool-result replay

`TraceReplay` can provide recorded responses to a test adapter without invoking the real tool. Calls must arrive in recorded order and match the recorded name and JSON arguments; each call must have one unique correlation ID and exactly one following result before `run_finished`. `tool_handler(name)` creates a callback that accepts one argument mapping and returns the recorded result payload, so a trusted test can put it in its own tool registry.

```python
from faultweft import EventKind, TraceRecorder, TraceReplay

recorder = TraceRecorder("demo-replay")
recorder.record(
    EventKind.TOOL_CALL,
    {"name": "search", "arguments": {"query": "synthetic"}},
    correlation_id="search-1",
)
recorder.record(
    EventKind.TOOL_RESULT,
    {"status": "ok", "items": ["example"]},
    correlation_id="search-1",
)

replay = TraceReplay(recorder.finish())
search_tool = replay.tool_handler("search")
result_payload = search_tool({"query": "synthetic"})
print(result_payload)
replay.assert_complete()  # Fails if the test skipped a recorded tool call.
```

Replay is synchronous and stays in memory. A shared replay session serializes calls so concurrent handlers cannot consume the same recorded call twice. The callback does not run code or make network calls, and its result mapping is read-only. It matches against the original recorded request and returns a copy with known sensitive fields and recognizable secret-shaped text redacted, and IDs replaced. Text scanning is best-effort: unknown, encoded, split, or obfuscated secrets may remain, and ordinary examples may be redacted. Review output before sharing it. `RedactionPolicy` lets callers configure trusted patterns; raw values remain in the original in-memory trace. Timestamps and structural key names are not scanned.

## Compare replay behavior

Compare the ordered tool calls and their correlated results, plus the `run_finished` status and JSON payload:

```bash
python -m faultweft compare baseline.json candidate.json
python -m faultweft compare baseline.json candidate.json --format json
```

The command reports `unchanged`, `changed`, or `incomplete`. It compares argument and result values exactly in memory, but the report contains only change categories and step indexes; it never includes payload values, IDs, or argument paths. Volatile IDs, timestamps, durations, source labels, metadata, and standalone agent messages are ignored. A missing finish event or an invalid/ambiguous tool-result link makes the comparison incomplete, so incomplete traces are never labeled unchanged. This is structural comparison, not semantic evaluation of model text.

## Optional LangChain agent adapter

FaultWeft includes an optional adapter for LangChain agent runs and structured tool calls. The `langchain` extra includes the MIT-licensed `langchain` and `langchain-core` packages; neither is installed by the base package. Install the adapter and run its synthetic tool example with:

```bash
python -m pip install -e ".[langchain]"
python examples/langchain_integration.py
```

The example records a local tool call and replays its saved response without calling the original function a second time. It uses no model, API key, or network service. For agent runs, attach `LangChainTraceHandler(recorder)` as a callback; it discovers supported structured tool calls as they arrive. Passing a list of `StructuredTool` objects restricts capture to those tools. Check `handler.capture_warnings` after a run; those warnings indicate missing or incomplete capture.

The callback captures structured JSON-compatible tool inputs and results, but not prompts, model messages, chain inputs/outputs, metadata, or tags. Root lifecycle events include only safe markers; exception text is omitted. Inputs are recorded before LangChain validation, so defaults or validated values may be absent. Non-JSON results receive a not-replayable marker. Replay advertises the same public JSON argument schema and returns a saved response only for an exact recorded input; it does not call the original tool or run Pydantic validators. If LangChain converts a handled tool exception into plain text without an error-status `ToolMessage`, the adapter cannot distinguish that text from a normal result. The adapter itself makes no network requests, but your LangChain model and tool functions may.

CI exercises a real `create_agent` tool loop using a deterministic local model stub. No provider, API key, or live smoke test is used.

The adapter keeps callback arguments and results in memory without redaction. Public serialization and replay output run field-name and best-effort text redaction, but unknown, encoded, split, or obfuscated secrets can remain and ordinary examples can be redacted. Use synthetic or sanitized input, review output, and avoid logging or printing raw in-memory traces.

## Regression test preview

`preview_regression_test(trace, finding, invariant)` returns a Python/pytest template in memory. It supports `ToolSequenceInvariant`, `ToolPrecedenceInvariant`, `ToolResultBeforeToolInvariant`, `ToolResultStatusBeforeToolInvariant`, `ToolArgumentsInvariant`, `ToolArgumentTypesInvariant`, `ToolArgumentValuesInvariant`, and `ToolArgumentRangesInvariant`. Built-in detector findings are not supported. Configured allowed strings and numeric bounds may appear in source; values observed in the trace payload are excluded. Do not put secrets in invariant settings.

```python
from faultweft import ToolSequenceInvariant, preview_regression_test

invariant = ToolSequenceInvariant("search-flow", ("search", "summarize"))
preview = preview_regression_test(trace, finding, invariant)

print(preview.source)  # Template only; the API neither writes nor runs it.
assert preview.requires_review is True
```

After reviewing the source, you can save it explicitly with the public writer API:

```python
from faultweft import write_regression_test_preview

byte_count = write_regression_test_preview(preview, "tests/test_search_flow.py")
```

The writer accepts only a preview marked for review, creates a new `.py` file atomically, refuses to overwrite an existing file, and never executes the template. Calling this function is the explicit save action; the API does not prompt for confirmation.

The template uses a pytest fixture named `trace_under_test`, which must supply a `Trace` produced or captured by an execution of your agent. The generated test only calls `analyze_trace` on that trace; it does not launch or run the agent. Configured tool and argument names and an explicitly configured expected status may appear in the template; trace payloads, actual argument values, and observed result statuses are not embedded. Review and adapt the template, and connect it to your existing agent test harness before use. By default, the preview is only returned in memory or printed to stdout; it is never executed.

The CLI can preview a test skeleton based on a matching finding:

```bash
faultweft preview-test examples/sample_trace.jsonl --expected-tools search summarize
```

To save the reviewed template as a new Python file, add `--write PATH.py`:

```bash
faultweft preview-test examples/sample_trace.jsonl --expected-tools search summarize --write tests/test_search_flow.py
```

The CLI prints the complete template first, then asks you to type `yes` before writing. Any other response or EOF leaves the file unsaved. Saving requires an interactive terminal; non-TTY use returns an error without saving. The writer creates a new `.py` file atomically, refuses to overwrite, and does not run it.

It also supports prerequisite-order, correlated-result, required-argument, and argument-type previews:

```bash
faultweft preview-test examples/sample_trace.jsonl --tool-before fetch:search
faultweft preview-test examples/sample_trace.jsonl --tool-result-before fetch:search
faultweft preview-test TRACE --tool-result-status-before fetch:ok:search
faultweft preview-test examples/missing_argument_trace.json --require-argument search:query
faultweft preview-test examples/missing_argument_trace.json --argument-type search:page:string
faultweft preview-test TRACE --argument-value search:mode:compact --argument-value search:mode:extended
faultweft preview-test TRACE --argument-range search:page:1:5
```

Choose exactly one invariant selector: `--expected-tools TOOL...`, `--tool-before TOOL_A:TOOL_B`, `--tool-result-before TOOL_A:TOOL_B`, `--tool-result-status-before TOOL_A:STATUS:TOOL_B`, `--require-argument TOOL:ARG`, `--argument-type TOOL:ARG:TYPE`, `--argument-value TOOL:ARG:VALUE`, or `--argument-range TOOL:ARG:MIN:MAX`. Repeat `--argument-value` to add alternatives or argument names; repeat `--argument-range` to add argument names. Repeated value or range settings in one preview must refer to the same tool. For value selectors, the first two colons separate tool and argument; the rest belongs to the value. For ranges, use exactly four parts and leave one bound empty for an open end. Add optional `--write PATH.py` only when you want to save the preview. The sequence, precedence, result-before, and result-status-before options require a matching finding in a trace containing `run_finished`. `--tool-result-status-before` requires a unique correlated `tool_call` for `TOOL_A` and a matching `tool_result` between it and each `TOOL_B` call. It compares only the top-level string `payload.status`, trimming whitespace and ignoring letter case; it does not establish whether that status means success. The selector has exactly three colon-separated parts, so names and statuses containing `:` are unsupported. `--require-argument` detects a missing top-level argument name on a call to the named tool; it can report a matching call without `run_finished`. `--argument-type` checks only the declared top-level JSON type for that argument; a missing argument or wrong type produces a finding. `--argument-value` checks exact top-level strings and `--argument-range` checks inclusive numeric bounds; these findings do not require `run_finished`. Configured allowed strings and range bounds can appear in the preview source; trace payload values are excluded. The precedence check only requires an earlier call to `TOOL_A`; it does not require a result or verify that `TOOL_A` succeeded. The result-before check requires a uniquely correlated `tool_call` for `TOOL_A` and at least one matching `tool_result` after that call and strictly before a `TOOL_B` call. An ambiguous call ID is not evidence. Even `status=failed` counts only as a recorded result, not as proof of success. The CLI prints the template to stdout, never executes it, and writes it only after interactive `yes` confirmation when `--write` is supplied. Its `trace_under_test` fixture still needs to be connected to a trace from a real run of your agent.

For `--require-argument`, the first colon separates `TOOL` from `ARG`; any later colons are part of the argument name, so a tool name containing `:` cannot be represented in this syntax.

For `--argument-type`, provide exactly three colon-separated parts. Tool names, argument names, and type names containing `:` are not supported by this syntax.

## Development

Read the [current MVP scope](docs/MVP.md) and [trace schema](docs/TRACE_SCHEMA.md) before relying on unimplemented roadmap items.

Requires Python 3.11 or newer.

```bash
python -m venv .venv
```

Activate the environment in the shell you use.

**Windows PowerShell:**

```powershell
.\.venv\Scripts\Activate.ps1
```

**macOS or Linux:**

```bash
source .venv/bin/activate
```

Then install development tools and the optional LangChain adapter used by its tests:

```bash
python -m pip install -e ".[dev,langchain,sandbox]"
ruff check .
ruff format --check src tests examples scripts sandbox/runner.py
mypy src
mypy --platform linux sandbox/runner.py
python -m pytest
```

Try the CLI with the synthetic example:

```bash
python -m faultweft validate examples/sample_trace.jsonl
python -m faultweft inspect examples/sample_trace.jsonl
python -m faultweft inspect examples/sample_trace.jsonl --format json
python -m faultweft report examples/error_trace.jsonl
python -m faultweft report examples/error_trace.jsonl --format json
python -m faultweft compare examples/sample_trace.jsonl examples/sample_trace.jsonl --format json
python -m faultweft sanitize examples/sample_trace.jsonl --output sample_trace.clean.jsonl
python -m faultweft cleanup-traces ./traces --older-than-days 30
# Add --apply only after reviewing the preview to delete the listed files.
python -m faultweft analyze examples/error_trace.jsonl
python -m faultweft analyze examples/tool_failure_trace.json
python -m faultweft analyze examples/missing_tool_result_trace.json
python -m faultweft analyze examples/retry_loop_trace.json
python -m faultweft analyze examples/sample_trace.jsonl --expected-tools search
python -m faultweft analyze examples/sample_trace.jsonl --tool-before fetch:search
python -m faultweft analyze examples/sample_trace.jsonl --tool-result-before fetch:search
python -m faultweft analyze examples/sample_trace.jsonl --argument-value "search:query:FaultWeft demo" --argument-value search:query:FaultWeft-demo
python -m faultweft analyze examples/missing_argument_trace.json --argument-range search:page:1:5
python -m faultweft analyze examples/missing_argument_trace.json --require-argument search:query
python -m faultweft analyze examples/missing_argument_trace.json --argument-type search:query:string
```

`inspect` shows the schema version, event/time summary, tool-call counts, validation status, and safe event metadata without payloads. `report` combines a trace summary with findings and reproduction guidance; it supports text and JSON and stops at 1 MiB, marking shortened JSON with `"truncated": true`. `compare` also supports text and JSON and caps its output at 1 MiB. Add `--format json` to `validate`, `inspect`, or `analyze` for machine-readable output. Structured errors use `code`, `path`, `line`, `severity`, and `message` fields and omit raw exception details and file paths.

Exit codes are stable: `0` success, `2` invalid trace, `3` file or I/O error, `4` unsupported schema, and `64` invalid CLI arguments. Findings and comparison statuses do not turn a successfully completed command into an error exit.

## Roadmap

The current plan and task status are maintained in [DEVELOPMENT_ROADMAP.md](DEVELOPMENT_ROADMAP.md). Completed work and the latest verification results are in [PROGRESS.md](PROGRESS.md). This README intentionally does not keep a second checklist.

## Security

Text redaction is a best-effort heuristic, not a guarantee; it can miss secrets and can redact harmless examples. Review sanitized output before sharing it. Trace retention is never automatic: `cleanup-traces` scans one selected folder without entering subfolders and previews candidates by default; `--apply` removes the listed expired files. File removal is not secure or cryptographic erasure. Do not commit API keys, credentials, private customer data, or raw production traces. Use synthetic or sanitized traces in examples and tests. An experimental Linux/Podman sandbox backend is present but disabled; untrusted execution remains out of scope until its attack CI and separate security review pass.

## License

Copyright 2026 FaultWeft contributors. Unless a file or component states otherwise, FaultWeft is distributed under the [Apache License 2.0](LICENSE) (SPDX: `Apache-2.0`).

## Project documentation

- [User guide: installation, first run, CLI and release checks](docs/USER_GUIDE.md)
- [Changelog](CHANGELOG.md)
- [Full product and engineering specification](docs/PROJECT_SPECIFICATION.md)
- [Codex master implementation prompt](docs/CODEX_MASTER_PROMPT.md)
- [Current architecture](ARCHITECTURE.md)
- [Development roadmap](DEVELOPMENT_ROADMAP.md)
- [Progress log](PROGRESS.md)
- [Security and data handling](docs/SECURITY.md)
- [Development instructions](docs/DEVELOPMENT.md)
- [Open-source component research and GitHub links](docs/OPEN_SOURCE_AUDIT.md)
- [Code source map](docs/CODEX_SOURCE_MAP.md)
- [Trace format (schema 1.0; reads legacy versions 1–3)](docs/TRACE_FORMAT.md)
- [Deterministic analysis](docs/ANALYSIS.md)
- [Third-party code and license provenance ledger](docs/THIRD_PARTY_COMPONENTS.md)
