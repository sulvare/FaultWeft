# FaultWeft — Open-Source Component Research

**Research snapshot:** 2026-12-13  
**Repository:** https://github.com/sulvare/FaultWeft  
**Purpose:** identify real components that can accelerate FaultWeft without turning it into an unmaintainable bundle of dependencies.

> This is a curated first-pass shortlist, not a completed security audit or approval to copy code. Repository contents, licenses, dependencies, releases, and upstream terms can change. Re-check the exact commit and all bundled notices immediately before adoption. A repository's top-level license may not cover every directory or dependency.

## Decision rules

- Prefer libraries and focused components over importing an entire competing product.
- Read source, tests, CI, dependency manifests, security advisories, and license files before adoption.
- Do not choose by star count or obscurity.
- A license is permission with conditions, not a transfer of ownership.
- A missing LICENSE file is **not** permission to copy, modify, or redistribute. Such a project is study-only unless the actual rightsholder gives a sufficiently clear written grant.
- Preserve copyright/license notices and document modifications wherever required.
- Record exact commit SHA, license, source URL, files reused, local changes, and approval evidence in `docs/THIRD_PARTY_COMPONENTS.md`.
- Never change code merely to disguise its origin.

## 1. Core trace/event ingestion, schemas, replay, normalization

### A. AgentReplay — replay and deterministic regression concepts
- Repository: https://github.com/hassanzafarr/AgentReplay
- License file: https://github.com/hassanzafarr/AgentReplay/blob/master/LICENSE
- README: https://github.com/hassanzafarr/AgentReplay
- Observed license: MIT (license file inspected on 2026-12-13).
- What is useful: records nondeterministic inputs (LLM responses, tool results, clock/randomness) and replays them offline; illustrates replay miss/divergence reporting and regression workflows.
- Fit: highly relevant to FaultWeft's reproduce/prevent loop.
- Limits: LangGraph/LangChain-oriented; replay is not equivalent to detecting every semantic failure; must inspect exact interception boundaries, serialization, secret handling, and compatibility before adoption.
- Decision: **STUDY; possible ADAPT after source/test audit.** Do not import wholesale or couple FaultWeft Core to LangGraph.

### B. OpenTelemetry Python
- Repository: https://github.com/open-telemetry/opentelemetry-python
- License file: https://github.com/open-telemetry/opentelemetry-python/blob/main/LICENSE
- Observed license: Apache-2.0 (license file inspected on 2026-12-13).
- What is useful: mature tracing primitives, context propagation, instrumentation/exporter ecosystem, semantic conventions and established telemetry concepts.
- Fit: potential future ingestion/export adapter; do not make OTel mandatory for the first local JSONL MVP.
- Limits: generic observability is not agent-specific failure detection or regression generation; mapping agent/tool semantics requires explicit adapters.
- Decision: **ADOPT AS AN OPTIONAL INTEROPERABILITY TARGET / STUDY FIRST.** Prefer depending on focused API packages only when an actual OTel adapter is implemented.

## 2. Analyzer, agent evaluation, trace inspection

### A. Langfuse
- Repository: https://github.com/langfuse/langfuse
- License file: https://github.com/langfuse/langfuse/blob/main/LICENSE
- Observed licensing: MIT for content outside specified Enterprise Edition directories; the root license explicitly routes certain `ee/` paths to a separate license. Third-party components retain their own licenses.
- What is useful: trace concepts, trace/session inspection, evaluation workflows, datasets and developer experience.
- Fit: architecture and workflow reference; possible integration target for importing/exporting traces.
- Limits: substantial full-stack product; directory-specific licensing means no blanket assumption that every file is MIT; importing the platform would add unnecessary complexity.
- Decision: **STUDY; consider interoperability, not wholesale adoption.** Inspect path-specific notices before using any code.

### B. Arize Phoenix
- Repository: https://github.com/Arize-ai/phoenix
- License file: https://github.com/Arize-ai/phoenix/blob/main/LICENSE
- Observed license: Elastic License 2.0 (ELv2), inspected on 2026-12-13.
- What is useful: trace visualization, evaluation, datasets/experiments, OpenTelemetry-based workflows.
- Fit: useful product/architecture reference and possible external integration target.
- Limits: ELv2 restricts offering the software as a hosted/managed service and imposes other conditions. This is not a permissive MIT/Apache component.
- Decision: **STUDY ONLY for now. Do not copy/adapt code or make it a FaultWeft dependency without a specific legal/business review.**

## 3. Regression testing, test generation, property-based testing

### A. pytest
- Repository: https://github.com/pytest-dev/pytest
- License file: https://github.com/pytest-dev/pytest/blob/main/LICENSE
- Observed license: MIT, inspected on 2026-12-13.
- What is useful: mature Python test runner, fixtures, plugins, parametrization, readable failure output.
- Fit: use as the project's development/test foundation; generated regression tests can target pytest.
- Limits: pytest is a test framework, not a secure sandbox. Running untrusted generated tests requires a separate isolation boundary.
- Decision: **ADOPT as a development/test dependency when implementation needs it; do not treat it as sandboxing.**

### B. Hypothesis
- Repository: https://github.com/HypothesisWorks/hypothesis
- License file: https://github.com/HypothesisWorks/hypothesis/blob/master/LICENSE.txt
- Observed license: Mozilla Public License 2.0 (MPL-2.0), with repository-specific exceptions/third-party notices possible; inspect the exact files used.
- What is useful: property-based testing, generated inputs, shrinking failing examples to minimal counterexamples.
- Fit: strong option for validating trace schemas, event ordering, serialization, detector invariants, and minimized reproduction cases.
- Limits: it does not automatically generate meaningful agent regression tests from arbitrary traces; generated properties still need domain-specific design.
- Decision: **ADOPT/TRY for test development after checking dependency and notice requirements; especially useful for core invariants.**

### Generator gap
No standalone test-generation engine is approved in this first pass. FaultWeft should initially generate small, reviewable pytest tests from structured findings using its own narrow templates and explicit assertion types. Do not add a large agent framework just to generate test files.

## 4. Test runner / sandboxing / isolated execution

### Current decision: experimental rootless Podman backend is not approved yet
- pytest is not a sandbox.
- A subprocess with a timeout is not a complete security boundary.
- A Docker container is not automatically safe merely because it is a container; configuration, mounts, capabilities, network, user, resource limits, and host runtime matter.
- Before running untrusted generated code, compare OS-level isolation options (container hardening, gVisor, Firecracker/microVMs, or a separately hosted disposable runner) against the actual threat model.
- First MVP: run only trusted, developer-owned tests locally, with explicit confirmation and a clear warning. Do not accept arbitrary trace-supplied code.
- A rootless Podman backend is now an experimental in-repository candidate; its API stays disabled until the Linux attack CI passes and a separate security review closes blockers. See `docs/THREAT_MODEL_SANDBOX.md`.
- The sandbox image uses a digest-pinned official Python base image and hash-pinned pytest dependencies; exact versions, sources, licenses, and the sandbox-only purpose are recorded in `docs/THIRD_PARTY_COMPONENTS.md`.

## 5. MCP server SDK / ChatGPT integration

### A. Official MCP Python SDK
- Repository: https://github.com/modelcontextprotocol/python-sdk
- License file: https://github.com/modelcontextprotocol/python-sdk/blob/main/LICENSE
- Documentation: https://py.sdk.modelcontextprotocol.io/
- Observed license: MIT, inspected on 2026-12-13.
- What is useful: official Python implementation for MCP clients and servers; tools/resources/prompts and standard transports.
- Fit: preferred starting point for the separate FaultWeft MCP integration layer.
- Limits: MCP only exposes tools/resources explicitly provided by the server; it does not grant hidden access to arbitrary agent traces or ChatGPT conversations. Confirm current ChatGPT connector/app requirements from official OpenAI documentation before deployment.
- Decision: **PREFERRED SDK CANDIDATE.** Keep it isolated from FaultWeft Core and pin a compatible version.

## First implementation shortlist

| FaultWeft need | Candidate | Initial decision |
|---|---|---|
| Deterministic agent replay | AgentReplay | Study; possible selective adaptation |
| Trace interoperability | OpenTelemetry Python | Optional adapter target |
| Trace/evaluation workflow reference | Langfuse | Study; inspect path-specific licensing |
| Trace/evaluation workflow reference | Phoenix | Study only under ELv2 review |
| Python regression tests | pytest | Adopt as needed |
| Property-based invariants/shrinking | Hypothesis | Try/adopt for core tests |
| MCP integration | Official MCP Python SDK | Preferred SDK candidate |
| Secure execution sandbox | Experimental rootless Podman backend | Not approved; Linux attack CI and separate security review are pending |

## Audit status and next actions

This document is a shortlist, not a claim that every repository has passed a full code/security review. Before merging any third-party code:
1. pin the upstream commit SHA and package version;
2. inspect source files actually needed, tests, CI, dependency tree, release history, and security advisories;
3. inspect root and nested license/notice files;
4. decide whether to use as a dependency, copy/adapt specific files, or implement an independent alternative;
5. record the component and exact local modifications in `docs/THIRD_PARTY_COMPONENTS.md`;
6. add required notices to the distributed package;
7. add FaultWeft tests around the integration boundary;
8. document why the dependency is worth its maintenance cost.

For any project with no license or unclear ownership, do not copy code until a written permission from the actual rightsholder clearly covers the intended acts (copying, modification, redistribution, commercial use, sublicensing if needed) and any conditions are recorded.


## 6. Lesser-known / emerging projects — targeted discovery

These smaller or less-established repositories were found in a separate discovery pass. They are intentionally listed separately from mature infrastructure. A low star count is not evidence of quality; treat these as research leads and inspect code, tests, release history, security posture, and exact upstream commit before adopting anything.

### A. AgentCI — replay-first regression testing
- Repository: https://github.com/Jasvina/agentci
- License: MIT; `LICENSE` and `pyproject.toml` inspected on 2026-12-13.
- Useful ideas: portable agent episode schema, frozen tool-output replay, baseline-vs-candidate comparisons, CI-oriented regression checks.
- FaultWeft fit: directly overlaps the regression-test workflow; compare its episode schema and replay contract against our own before deciding whether to reuse concepts or integrate.
- Risks/limits: alpha-stage project; do not assume production hardening or broad framework compatibility.
- Decision: **HIGH-PRIORITY STUDY; possible selective adaptation** after tests/source review.

### B. tracedrift — lightweight divergence diagnosis
- Repository: https://github.com/StackcampAI/tracedrift
- License: MIT; `LICENSE` and `pyproject.toml` inspected on 2026-12-13.
- Useful ideas: decorator-based tracing, SQLite trace store, divergence diagnosis, swapping one step's output for counterfactual replay.
- FaultWeft fit: potentially useful reference for a compact local trace store and diagnosis workflow.
- Risks/limits: alpha (0.1.0); Python >=3.9; verify whether divergence scoring is robust and how it handles stochasticity, sensitive payloads, and trace schema evolution.
- Decision: **STUDY; possible component candidate** after test and source audit.

### C. recut-ai — regression and counterfactual replay
- Repository: https://github.com/ksek87/recut-ai
- License: MIT; `LICENSE` and `pyproject.toml` inspected on 2026-12-13.
- Useful ideas: local trace/replay, counterfactual step changes, CI regression testing, CLI-first workflow.
- FaultWeft fit: close product-domain match; compare its replay/test abstractions and instrumentation surface with AgentReplay and AgentCI.
- Risks/limits: alpha; dependencies include Pydantic, Typer, SQLModel, Rich, dotenv, and HTTPX, so dependency footprint and network behavior need review.
- Decision: **HIGH-PRIORITY STUDY; do not import the whole package without dependency and architecture review.**

### D. agentvcr — local time-travel debugging
- Repository: https://github.com/Amspt666/agentvcr
- License: MIT; `LICENSE` and `pyproject.toml` inspected on 2026-12-13.
- Useful ideas: local recording, replay, fork, diff, and exporting regression tests.
- FaultWeft fit: useful comparison for local-first UX and trace branching.
- Risks/limits: alpha; includes direct provider and web-server dependencies; validate whether its claimed no-network/local-first paths are genuinely isolated and optional.
- Decision: **STUDY; compare focused modules only.**

### E. Agent Reliability Lab — broad lightweight evaluation toolkit
- Repository: https://github.com/lpy235/agent-reliability-lab
- License: **not verified in this pass**; do not copy code until the actual license or written rightsholder permission is confirmed.
- Useful ideas: JSONL regression cases, SQLite run storage, replay with fixed context, run diffs, PII redaction, dry-run tool policies, evaluation reports.
- FaultWeft fit: useful reference for how trace, eval, redaction, and reports can work together.
- Risks/limits: overlapping product scope; license and full source/test quality remain unverified.
- Decision: **STUDY ONLY until license and ownership are confirmed.**

### F. Other discovery leads — not yet audited

- Retrace: https://github.com/arnpal961/retrace — record/replay and causal diff; pre-alpha, inspect scope and license before any use.
- FlightBox: https://github.com/he-yufeng/FlightBox — local-first flight recorder, replay and pytest export; inspect license/source before use.
- Replay Agent Recorder: https://github.com/Futuresis/replay-agent-recorder — record/replay/fork workflow; inspect license/source before use.
- AgentLens: https://github.com/BugsBunnyWanders/agentlens — local-first fork/replay debugger; inspect license/source before use.
- Autonoma tool-calling harness: https://github.com/Autonoma-Tools/testing-ai-agent-tool-calls — framework-neutral tool-call test patterns; inspect license/source before use.
- Reprise: https://github.com/itsshreyasbhardwaj-design/reprise — MCP-native local replay concept; small early-stage repository, inspect carefully.
- Regista: https://github.com/mohakwagh/regista — Python agent harness with structured traces/replay; compare architecture and dependency weight.

Do not treat the discovery leads as approved components. A project may be valuable to study even when it is not suitable to copy or depend on.

## 7. Updated research priority

For the next audit pass, compare these small projects side by side rather than adding all of them:
1. **AgentCI vs recut-ai vs AgentReplay** for replay and regression-test semantics.
2. **tracedrift vs Agent Reliability Lab** for divergence diagnosis and local trace storage.
3. **agentvcr vs FlightBox vs Replay Agent Recorder** for local-first replay/fork/diff UX.
4. **Regista** for whether a full agent harness offers any reusable boundary without forcing FaultWeft to become an agent framework.

Select at most one or two focused components per subsystem. Prefer implementing a clean FaultWeft adapter over importing a competing product's whole architecture.

## 9. Implementation update — LangChain Core (2026-12-14)

- Decision: use `langchain-core` as an optional API dependency for the first concrete agent-framework adapter; do not copy upstream source code.
- Version checked: 1.9.4 on PyPI, released 2026-12-10; license reported as MIT. The package requires Python 3.11 or newer. See [the exact PyPI release](https://pypi.org/project/langchain-core/1.9.4/) and [upstream core license](https://github.com/langchain-ai/langchain/blob/master/libs/core/LICENSE).
- Integration scope: callback capture and response replay for explicitly registered LangChain Core `StructuredTool` instances. No model provider, prompts, or automatic agent discovery are included.
- Package declaration: optional `langchain` extra in `pyproject.toml`, with `langchain-core>=1.9.4,<2.0`.
- Source provenance: no LangChain implementation code was copied; the adapter is authored in `src/faultweft/integrations/langchain.py`. See the dependency and test record in `docs/THIRD_PARTY_COMPONENTS.md`.
- Limits: the adapter records raw callback arguments and JSON results in memory without automatic redaction; user tool/model functions may access the network. Replay advertises the original JSON schema but exact-matches recorded inputs without running Pydantic validators or source functions. The synchronous path is covered; asynchronous behavior is not specifically verified.

## 8. New low-star, unlicensed discovery candidates (checked 2026-12-13)

These repositories are added because their problem areas overlap with FaultWeft and their GitHub star counts are currently small. Counts are a dated snapshot, not a quality score. The GitHub API reported no license metadata, and their root directories had no top-level `LICENSE` file at the time of checking. This does not prove every file is unlicensed, so re-check nested files and repository history.

- [sehajmakkar/agent-labs](https://github.com/sehajmakkar/agent-labs) — execution-tree tracing, deterministic replay, failure localization, trajectory diff, and regression checks; 0 stars; no top-level `LICENSE` and GitHub license metadata is empty as checked on 2026-12-13. **RESEARCH ONLY; no copying, adaptation, or dependency use without written permission or a license.**
- [bireshpatel/agent-assert](https://github.com/bireshpatel/agent-assert) — trace-backed assertions for tool choice/order, boundaries, and output rules; 3 stars; no top-level `LICENSE` and GitHub license metadata is empty as checked on 2026-12-13. README describes it as a sample/reference project. **RESEARCH ONLY; no copying, adaptation, or dependency use without written permission or a license.**
- [nderman/agent-harness](https://github.com/nderman/agent-harness) — cassette replay, trajectory checks, guardrails, and baseline regression tests; 3 stars; no top-level `LICENSE` and GitHub license metadata is empty as checked on 2026-12-13. **RESEARCH ONLY; no copying, adaptation, or dependency use without written permission or a license.**

A missing license does not grant permission to copy, adapt, redistribute, or depend on the code. Read and compare for research only; request written permission or wait for an explicit license before considering reuse. Do not put these projects in the third-party component ledger unless reuse is later authorized and reviewed.

## 10. Stage 10 update — second framework candidate review (2026-12-15)

- First adapter evidence: LangChain `create_agent` now has an offline integration test covering automatic tool capture, a deterministic finding, a generated regression test, replay, and comparison. See `tests/test_langchain_agent_integration.py` and `docs/THIRD_PARTY_COMPONENTS.md`.
- Candidate: [CrewAI](https://github.com/crewAIInc/crewAI), stable `crewai==1.15.52` checked on [PyPI](https://pypi.org/project/crewai/) on 2026-12-15; the upstream [license](https://github.com/crewAIInc/crewAI/blob/main/LICENSE) is MIT. The development pre-release was not selected.
- Fit: the versioned [event-listener API](https://docs.crewai.com/v1.15.52/en/concepts/event-listener) describes lifecycle events for agents, tasks, tools, and LLM calls, including streaming events. CrewAI is a separate framework rather than a LangChain package.
- Decision: evaluate CrewAI as the next adapter candidate, but do not add it as a dependency yet. Before implementation, verify event ordering and correlation in concurrent runs, listener cleanup, privacy-safe payload normalization, and a deterministic end-to-end replay scenario against the selected release.
