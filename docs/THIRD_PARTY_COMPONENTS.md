# FaultWeft — Third-Party Components and Provenance Ledger

This file records third-party code and dependencies actually incorporated into FaultWeft. Research-only candidates belong in `docs/OPEN_SOURCE_AUDIT.md`, not in this ledger.

## Rules

- Never remove or obscure upstream copyright, license, attribution, or modification notices.
- Never alter code to disguise its origin or misrepresent authorship.
- A public repository without a license is not approved for copying or modification.
- For individually authorized code, preserve the written permission and verify that the person granting it controls the relevant rights.
- Confirm whether permission covers copying, modification, redistribution, commercial use, and sublicensing where relevant.
- Check nested licenses, bundled assets, generated files, and transitive dependencies.
- Keep a copy/link to the exact license text and record the upstream commit SHA.
- If ownership or license scope is unclear, stop and do not incorporate the code.

## Component record template

Copy this section for each component actually used.

### [Component name]

- Upstream repository:
- Upstream documentation:
- Exact commit SHA / release:
- Files or modules incorporated:
- License:
- License file URL:
- Copyright holder(s):
- Permission evidence (if individually authorized; private evidence must not be published):
- Rights confirmed: copying / modification / redistribution / commercial use / sublicensing (mark only what is confirmed)
- Required notices and attribution:
- Local modifications:
- FaultWeft integration point:
- Why this component was selected:
- Tests added around the integration:
- Security/dependency review:
- Reviewer and review date:
- Removal/replacement plan:

## Current status

No third-party source code has been copied into FaultWeft. `pytest` is declared only in the optional `dev` extra (`pytest>=8.0`); `langchain` and `langchain-core` are declared only in the optional `langchain` extra. `cryptography` is declared only in the optional `sandbox` extra; none of these are base runtime dependencies. The release workflow also uses `build` as a CI-only tool; it is not installed with FaultWeft. The shortlist in `docs/OPEN_SOURCE_AUDIT.md` is research only and does not mean those candidate repositories' code was copied.

### cryptography 51.0.1 — optional sandbox signature verifier

- Upstream: [pyca/cryptography](https://github.com/pyca/cryptography); package: [PyPI cryptography 51.0.1](https://pypi.org/project/cryptography/51.0.1/).
- Version and license checked on 2026-12-18; the optional `sandbox` extra constrains it to `>=51.0.1,<52`.
- License expression: `Apache-2.0 OR BSD-3-Clause`, as recorded by PyPI for this release.
- Use: Ed25519 verification and offline signing of sandbox OCI provenance. Import is lazy in the verifier and the dependency is not installed with the base package.
- Security boundary: CI creates an ephemeral test key only to exercise the verifier; it is not trusted by production. No private key belongs in the repository or Actions secrets.
- Source: no upstream source was copied into FaultWeft.

### PyPA gh-action-pypi-publish 1.14.3 — PyPI release action

- Upstream: [pypa/gh-action-pypi-publish](https://github.com/pypa/gh-action-pypi-publish).
- Exact release: `v1.14.3`, pinned commit `7245906fb61fa33a13554f9d5fb856fe61758086`.
- License: BSD-3-Clause, checked against the upstream repository on 2026-12-18.
- Use: the manual PyPI workflow uploads already built and verified GitHub Release artifacts through Trusted Publishing; no API token is stored in the repository.
- This action is CI-only and not a FaultWeft runtime dependency.

### PyPA build 1.6.1 — release-only build tool

- Source: [pypa/build](https://github.com/pypa/build); package: [PyPI build 1.6.1](https://pypi.org/project/build/1.6.1/).
- License: MIT.
- Use: build the release wheel and source archive in `.github/workflows/release.yml`; this tool is not installed with FaultWeft and is not a runtime dependency.
- Version and license checked on 2026-12-18; the workflow pins version `1.6.1`.

### pytest — optional development/test dependency

- Upstream repository: https://github.com/pytest-dev/pytest
- Upstream documentation: https://docs.pytest.org/
- Exact commit SHA / release: Not pinned; `pyproject.toml` declares `pytest>=8.0`. Version 9.2.0 was resolved in the local `.venv` during this setup, but is not pinned by the project.
- Files or modules incorporated: None; pytest is an external test runner available through the optional `dev` extra.
- License: MIT, as recorded in the research snapshot in `docs/OPEN_SOURCE_AUDIT.md`; verify the selected release's license before distribution.
- License file URL: https://github.com/pytest-dev/pytest/blob/main/LICENSE
- Copyright holder(s): See the license and notices for the selected upstream release.
- Permission evidence: No individual permission is applicable to the MIT-licensed release observed in the research snapshot; no release has been selected for the unpinned range.
- Rights confirmed: No release-specific rights review has been recorded; verify the selected version's license and notices before bundling or redistribution. No FaultWeft source was copied.
- Required notices and attribution: Preserve the MIT license notice if pytest is bundled or redistributed; it is not bundled by FaultWeft.
- Local modifications: None.
- FaultWeft integration point: Optional `dev` extra in `pyproject.toml`; no runtime import or dependency.
- Why this component was selected: A conventional Python test runner for development checks.
- Tests added around the integration: The project tests use standard-library `unittest`; pytest can discover and run them. In this workspace, pytest 9.2.0 ran the full suite: 198 passed, 2 platform-specific tests skipped, with 85 subtests (2026-12-14).
- Security/dependency review: Dev-only; not a sandbox. The lower-bound-only version range is not locked to a release.
- Reviewer and review date: Initial repository shortlist recorded in `docs/OPEN_SOURCE_AUDIT.md` on 2026-12-13; no release-specific review recorded.
- Removal/replacement plan: Remove it from the `dev` extra if pytest is no longer used, or pin and re-review a selected release.

### LangChain — optional framework adapter dependency

- Upstream repository: https://github.com/langchain-ai/langchain
- Upstream documentation: https://reference.langchain.com/python/
- Exact commit SHA / release: the `create_agent` API and package metadata were checked against `langchain==1.7.0` and `langchain-core==1.9.5` on 2026-12-15. The optional `langchain` extra currently allows `langchain>=1.7.0,<2.0.0` and `langchain-core>=1.9.4,<2.0.0`.
- Files or modules incorporated: None; the package is imported as an optional dependency. No LangChain source code was copied.
- License: MIT for both packages, according to their selected PyPI releases and package license files.
- License file URLs: https://github.com/langchain-ai/langchain/blob/master/LICENSE and https://github.com/langchain-ai/langchain/blob/master/libs/core/LICENSE
- Copyright holder(s): LangChain, Inc., per the upstream license text.
- Permission evidence: No individual permission is needed for the separately installed MIT-licensed dependency; FaultWeft does not bundle or redistribute its files.
- Rights confirmed: The upstream release declares the MIT license. Preserve its notice if the dependency is ever bundled or redistributed.
- Required notices and attribution: No upstream source notice is embedded in FaultWeft; retain the upstream MIT notice when distributing the dependency itself.
- Local modifications: None to LangChain. FaultWeft's adapter is original code in `src/faultweft/integrations/langchain.py`.
- FaultWeft integration point: `LangChainTraceHandler` records lifecycle callbacks and automatically discovers structured JSON tool callbacks unless an explicit tool allowlist is supplied; `make_replay_tool` returns saved responses during tests.
- Why this component was selected: The supported `create_agent` API provides a real agent loop over LangChain Core tools without requiring a model-provider package for deterministic tests.
- Tests added around the integration: Capture/replay success, failure and non-JSON handling, artifact-format rejection, callback failure behavior, and an offline `create_agent.stream` flow through finding, regression preview, replay, and comparison.
- Security/dependency review: Tool arguments and JSON results remain in memory without automatic redaction. The callback omits prompts, model messages, chain inputs/outputs and exception text; replay uses the saved result without executing Pydantic validators or the source function. The adapter makes no network requests; user tool/model code may. Synchronous streaming callbacks are covered; async behavior was not specifically verified. No live provider or secrets are used in ordinary tests.
- Reviewer and review date: Version, API, and MIT license checked against the selected releases on 2026-12-15.
- Removal/replacement plan: Remove the optional dependency, adapter module, example, tests, and documentation if the integration is no longer maintained or needed.
