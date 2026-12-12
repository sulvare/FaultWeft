# FaultWeft

**Find. Reproduce. Prevent.**

FaultWeft is an open-source, local-first toolkit for turning AI-agent execution traces into reproducible regression tests.

> Status: early development. APIs are experimental and not production-ready.

## The problem

An agent can fail because it chose the wrong action, called a tool with invalid arguments, or performed steps in an unsafe order. A log may show what happened, but it does not automatically protect the project from the same failure happening again.

FaultWeft is being built around a small feedback loop:

1. Capture a run as structured events.
2. Inspect and validate the event sequence.
3. Turn a confirmed failure into a regression test.
4. Re-run the test after changing the agent.

## Design principles

- **Local-first:** traces stay on the developer's machine by default.
- **Inspectable:** event data and test results are plain, structured data.
- **Deterministic where possible:** test observable actions and invariants, not only exact model-generated wording.
- **Human-controlled:** generated tests and suggested fixes are reviewed by the developer.
- **Narrow before broad:** start with trace structure and tool-call behavior; do not claim to detect every agent failure.

## Current scope

The first milestone is a small Python core for representing and validating agent traces. It deliberately has no model-provider dependency and makes no network calls.

## Development

Requires Python 3.11 or newer.

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

python -m pip install -e ".[dev]"
python -m pytest
```

## Roadmap

- [x] Create the repository and initial project structure.
- [ ] Define a stable trace/event schema.
- [ ] Add validation for malformed traces and inconsistent step ordering.
- [ ] Add a minimal CLI for inspecting a local trace file.
- [ ] Convert confirmed failures into human-reviewable regression tests.
- [ ] Add safe, isolated test execution.

## Security

Do not commit API keys, credentials, private customer data, or raw production traces. Use synthetic or sanitized traces in examples and tests. Execution of untrusted agent code is out of scope until a dedicated sandbox exists.

## License

No license has been selected yet. Until one is added, normal copyright restrictions apply.

## Project documentation

- [Full product and engineering specification](docs/PROJECT_SPECIFICATION.md)
- [Codex master implementation prompt](docs/CODEX_MASTER_PROMPT.md)
- [Open-source component research and GitHub links](docs/OPEN_SOURCE_AUDIT.md)
- [Third-party code and license provenance ledger](docs/THIRD_PARTY_COMPONENTS.md)
