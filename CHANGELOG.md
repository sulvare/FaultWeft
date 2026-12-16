# Changelog

Notable user-facing changes are recorded here. Version `0.1.0` is the current release target; it has not been published yet.

## [Unreleased]

### Added

- Local Python API for recording structured agent events and JSON/JSONL traces.
- CLI commands to validate, inspect, analyze, report, compare, sanitize, and manage expired local traces.
- Deterministic trace findings, replay comparison, and reviewed regression-test previews.
- Optional LangChain adapter with a deterministic synthetic integration example.
- Best-effort redaction for sensitive field names and recognizable secret-shaped text.
- JSONL recording sessions, bounded reads, synthetic ground-truth evaluation, and a manual scalability benchmark.

### Security and limitations

- Analysis findings describe recorded evidence or declared structural rules; they do not prove factual truth of model text.
- Text redaction is best effort. The experimental untrusted-test sandbox remains disabled until its Linux attack suite is confirmed.
- The trusted local test runner is not a sandbox and may access files and network resources available to the user.

