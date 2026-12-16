"""Evaluate deterministic findings against the checked-in synthetic corpus."""

from __future__ import annotations

from collections import Counter
from collections.abc import Hashable, Iterable, Mapping
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import sys
from typing import TypeAlias

from faultweft.analysis import Finding, analyze_trace
from faultweft.ingest.files import read_trace_file

RuleLabel: TypeAlias = tuple[str, int]
CorpusLabel: TypeAlias = tuple[str, str, int]
_MANIFEST_PATH = Path(__file__).with_name("manifest.json")


@dataclass(frozen=True, slots=True)
class RuleMetrics:
    """Confusion counts and metrics for event-evidence labels of one rule."""

    tp: int
    fp: int
    fn: int
    precision: float | None
    recall: float | None
    gold_positive: int
    predicted_positive: int


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    """Summary for one corpus manifest."""

    spdx_license: str
    case_count: int
    metrics: Mapping[str, RuleMetrics]


def labels_from_findings(
    findings: Iterable[Finding], covered_rules: set[str] | frozenset[str]
) -> Counter[RuleLabel]:
    """Project findings onto the corpus key `(rule_id, evidence.step_index)`."""
    labels: Counter[RuleLabel] = Counter()
    for finding in findings:
        if finding.rule_id not in covered_rules:
            continue
        if not finding.deterministic:
            raise ValueError(
                f"covered rule {finding.rule_id!r} produced a non-deterministic finding"
            )
        labels.update((finding.rule_id, item.step_index) for item in finding.evidence)
    return labels


def calculate_metrics(expected: Iterable[Hashable], predicted: Iterable[Hashable]) -> RuleMetrics:
    """Count multiset TP/FP/FN pairs and compute precision and recall."""
    expected_counts = Counter(expected)
    predicted_counts = Counter(predicted)
    labels = expected_counts.keys() | predicted_counts.keys()
    tp = sum(min(expected_counts[label], predicted_counts[label]) for label in labels)
    fp = sum(max(0, predicted_counts[label] - expected_counts[label]) for label in labels)
    fn = sum(max(0, expected_counts[label] - predicted_counts[label]) for label in labels)
    predicted_positive = sum(predicted_counts.values())
    gold_positive = sum(expected_counts.values())
    return RuleMetrics(
        tp=tp,
        fp=fp,
        fn=fn,
        precision=tp / predicted_positive if predicted_positive else None,
        recall=tp / gold_positive if gold_positive else None,
        gold_positive=gold_positive,
        predicted_positive=predicted_positive,
    )


def evaluate_corpus(manifest_path: str | Path = _MANIFEST_PATH) -> EvaluationReport:
    """Load traces and calculate metrics for the rules listed in the manifest."""
    path = Path(manifest_path).resolve()
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("cannot read ground-truth manifest") from exc
    if not isinstance(manifest, dict):
        raise ValueError("ground-truth manifest must be an object")

    spdx_license = manifest.get("spdx_license")
    license_file = manifest.get("license_file")
    provenance = manifest.get("provenance")
    covered_rules = manifest.get("covered_rules")
    cases = manifest.get("cases")
    if not isinstance(spdx_license, str) or not spdx_license:
        raise ValueError("manifest spdx_license must be a non-empty string")
    if not isinstance(license_file, str) or not license_file:
        raise ValueError("manifest license_file must be a non-empty path")
    if not (path.parent / license_file).resolve().is_file():
        raise ValueError("manifest license_file does not exist")
    if not isinstance(provenance, str) or not provenance.strip():
        raise ValueError("manifest provenance must be non-empty")
    if not isinstance(covered_rules, list) or not covered_rules:
        raise ValueError("manifest covered_rules must be a non-empty list")
    if any(not isinstance(rule, str) or not rule for rule in covered_rules):
        raise ValueError("manifest covered_rules must contain non-empty strings")
    if len(set(covered_rules)) != len(covered_rules):
        raise ValueError("manifest covered_rules must be unique")
    if not isinstance(cases, list) or not cases:
        raise ValueError("manifest cases must be a non-empty list")

    covered = frozenset(covered_rules)
    expected_by_rule: dict[str, list[CorpusLabel]] = {rule: [] for rule in covered_rules}
    predicted_by_rule: dict[str, list[CorpusLabel]] = {rule: [] for rule in covered_rules}
    seen_case_ids: set[str] = set()
    manifest_dir = path.parent

    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("each ground-truth case must be an object")
        case_id = case.get("case_id")
        trace_name = case.get("trace")
        case_license = case.get("spdx_license")
        provenance = case.get("provenance")
        expected = case.get("expected")
        if not isinstance(case_id, str) or not case_id or case_id in seen_case_ids:
            raise ValueError("case_id values must be non-empty and unique")
        seen_case_ids.add(case_id)
        if case_license != spdx_license:
            raise ValueError(f"case {case_id!r} must use the manifest SPDX license")
        if not isinstance(provenance, str) or not provenance.strip():
            raise ValueError(f"case {case_id!r} must include provenance")
        if not isinstance(trace_name, str) or not trace_name:
            raise ValueError(f"case {case_id!r} must include a trace path")
        if not isinstance(expected, list):
            raise ValueError(f"case {case_id!r} expected labels must be a list")

        trace_path = (manifest_dir / trace_name).resolve()
        if manifest_dir not in trace_path.parents:
            raise ValueError(f"case {case_id!r} trace path must stay inside the corpus directory")
        trace = read_trace_file(trace_path)
        valid_steps = {event.step_index for event in trace.events}

        for item in expected:
            if not isinstance(item, dict):
                raise ValueError(f"case {case_id!r} expected entries must be objects")
            rule_id = item.get("rule_id")
            steps = item.get("evidence_step_indices")
            if not isinstance(rule_id, str) or rule_id not in covered:
                raise ValueError(f"case {case_id!r} references an uncovered rule")
            if not isinstance(steps, list) or not steps:
                raise ValueError(
                    f"case {case_id!r} expected evidence steps must be a non-empty list"
                )
            if any(type(step) is not int or step not in valid_steps for step in steps):
                raise ValueError(f"case {case_id!r} references an invalid evidence step")
            expected_by_rule[rule_id].extend((case_id, rule_id, step) for step in steps)

        findings = analyze_trace(trace)
        for (rule_id, step_index), count in labels_from_findings(findings, covered).items():
            predicted_by_rule[rule_id].extend([(case_id, rule_id, step_index)] * count)

    metrics = {
        rule_id: calculate_metrics(expected_by_rule[rule_id], predicted_by_rule[rule_id])
        for rule_id in covered_rules
    }
    return EvaluationReport(
        spdx_license=spdx_license,
        case_count=len(cases),
        metrics=metrics,
    )


def main() -> int:
    """Print the current corpus metrics as JSON."""
    try:
        report = evaluate_corpus()
    except (OSError, ValueError) as exc:
        print(f"ground-truth evaluation failed: {exc}", file=sys.stderr)
        return 1
    output = {
        "spdx_license": report.spdx_license,
        "case_count": report.case_count,
        "metrics": {rule_id: asdict(value) for rule_id, value in report.metrics.items()},
    }
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
