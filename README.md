# FaultWeft

**Find the failure. Reproduce it. Keep it from coming back.**

FaultWeft is an open-source Python toolkit for debugging AI-agent tool workflows. It turns recorded agent execution traces into inspectable findings, replayable tool results, and reviewed regression-test templates—so a bug you have already fixed is less likely to return unnoticed.

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache--2.0-green.svg)](LICENSE)
[![Status: early development](https://img.shields.io/badge/status-early%20development-orange.svg)](PROGRESS.md)

> **In one sentence:** FaultWeft helps you turn an AI agent's failed or unexpected tool-call sequence into a repeatable test you can run while changing your agent.

## Why FaultWeft?

AI agents are not ordinary functions. Their behavior often depends on a sequence of decisions and tool calls: which tool was selected, what arguments were passed, what came back, and what happened next.

When that sequence breaks, a log can help you understand the incident—but it does not automatically stop the same regression from shipping again.

FaultWeft gives you a practical feedback loop:

1. **Record** an agent run as structured events.
2. **Inspect** the trace and identify structural problems in tool usage.
3. **Replay** recorded tool results locally, without calling the real tool again.
4. **Create a test preview** for a reviewed invariant.
5. **Run the regression test** in your own trusted test environment.

The goal is simple: make agent behavior easier to inspect, reproduce, and protect with tests.

## What it does

| Capability | What it helps you do |
| --- | --- |
| Trace recording | Capture tool calls, results, and run lifecycle events as structured data. |
| Trace inspection and validation | Check trace structure and inspect safe summaries. |
| Deterministic analysis | Detect declared structural problems, such as unexpected tool sequences or missing arguments. |
| Local replay | Feed recorded tool results to tests without invoking the original tool. |
| Regression-test previews | Generate reviewable pytest templates for supported invariants. |
| Trace comparison | Compare tool-call behavior between two runs and identify structural changes. |
| Optional LangChain adapter | Capture supported structured tool calls from LangChain agent runs. |

## Who it is for

FaultWeft is useful if you:

- build Python-based AI agents that call tools or APIs;
- need to understand why an agent took an unexpected tool path;
- want to reproduce a tool-workflow failure without repeatedly calling live services;
- want regression tests for important tool sequences and argument constraints;
- use LangChain and want to capture supported structured tool activity.

It is not a general-purpose observability platform, a model-quality evaluator, or a replacement for your agent's test harness.

## A quick look

A typical workflow starts by recording a tool call and its result:

```python
from faultweft import EventKind, TraceRecorder

recorder = TraceRecorder("customer-search")

recorder.record(
    EventKind.TOOL_CALL,
    {"name": "search", "arguments": {"query": "example"}},
    correlation_id="search-1",
)
recorder.record(
    EventKind.TOOL_RESULT,
    {"name": "search", "status": "ok", "items": ["result"]},
    correlation_id="search-1",
)

trace = recorder.finish()
```

You can then inspect or analyze the trace, replay its recorded tool responses in a test, compare it with another run, or preview a pytest regression test for a supported invariant.

The examples in this repository use synthetic data. They do not require a model provider, API key, or live AI service.

## Quick start

**Requirements:** Python 3.11 or newer.

Clone the repository and install the project locally:

```bash
git clone https://github.com/sulvare/FaultWeft.git
cd FaultWeft
python -m venv .venv
```

Install it into the virtual environment:

**macOS / Linux**
```bash
./.venv/bin/python -m pip install .
./.venv/bin/python examples/end_to_end_synthetic.py
```

**Windows PowerShell**
```powershell
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe examples\end_to_end_synthetic.py
```

The synthetic end-to-end example demonstrates the trace-analysis and replay workflow locally. It should report a `declared-tool-sequence` finding and finish with `Replay complete: 0 calls remaining`.

For a second recording example, run `examples/sdk_recording.py` with the same virtual-environment Python executable.

## Important boundaries

FaultWeft is deliberately narrow and transparent:

- **Local-first:** the core recorder and replay flow do not send traces to a hosted service.
- **Structural, not semantic:** analysis checks recorded events and caller-declared rules. It does not determine whether an LLM's natural-language answer is factually correct.
- **Human-reviewed:** generated regression tests are previews; review and connect them to your own test harness.
- **Not a sandbox:** the trusted-test runner does not make untrusted Python code safe. Only run tests you trust.
- **Best-effort redaction:** sensitive-data detection can miss unknown, encoded, split, or obfuscated secrets. Use synthetic or sanitized traces and review output before sharing.

See [Security and data handling](docs/SECURITY.md) for details.

## Documentation

- [User guide](docs/USER_GUIDE.md) — installation, first run, CLI, and release checks
- [MVP scope](docs/MVP.md) — what is implemented and what is not
- [Trace format](docs/TRACE_FORMAT.md) — event schema and compatibility
- [Deterministic analysis](docs/ANALYSIS.md) — supported findings and rules
- [Architecture](ARCHITECTURE.md) — internal design
- [Changelog](CHANGELOG.md) — release history
- [Progress log](PROGRESS.md) — completed work and verification notes

---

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
python -m pip install -e ".[dev,langchain]"
ruff check .
ruff format --check src tests examples
mypy src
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

## Project status

FaultWeft is in early development. Its APIs are experimental and may change; review the documented scope and limitations before adopting it in a production workflow. The current plan is in [DEVELOPMENT_ROADMAP.md](DEVELOPMENT_ROADMAP.md), and completed work is recorded in [PROGRESS.md](PROGRESS.md).

## Security

Text redaction is a best-effort heuristic, not a guarantee; it can miss secrets and can redact harmless examples. Review sanitized output before sharing it. Trace retention is never automatic: `cleanup-traces` scans one selected folder without entering subfolders and previews candidates by default; `--apply` removes the listed expired files. File removal is not secure or cryptographic erasure. Do not commit API keys, credentials, private customer data, or raw production traces. Use synthetic or sanitized traces in examples and tests. Execution of untrusted agent code is out of scope until a dedicated sandbox exists.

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
