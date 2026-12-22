from __future__ import annotations

import json
from pathlib import Path
import shutil
import tempfile

from benchmarks.ground_truth.evaluate import calculate_metrics, evaluate_corpus


def test_metrics_have_expected_counts_for_known_labels() -> None:
    result = calculate_metrics(
        expected=[("case-a", "explicit-error-event", 0), ("case-a", "explicit-error-event", 1)],
        predicted=[("case-a", "explicit-error-event", 0), ("case-b", "explicit-error-event", 2)],
    )

    assert (result.tp, result.fp, result.fn) == (1, 1, 1)
    assert result.precision == 0.5
    assert result.recall == 0.5


def test_metrics_are_null_when_denominators_are_zero() -> None:
    result = calculate_metrics(expected=[], predicted=[])

    assert result.precision is None
    assert result.recall is None


def test_authored_corpus_metrics_match_expected_labels() -> None:
    report = evaluate_corpus()

    assert report.spdx_license == "Apache-2.0"
    assert report.case_count == 4
    assert report.metrics["explicit-error-event"].tp == 1
    assert report.metrics["explicit-error-event"].fp == 0
    assert report.metrics["explicit-error-event"].fn == 0
    assert report.metrics["explicit-error-event"].precision == 1.0
    assert report.metrics["explicit-error-event"].recall == 1.0
    assert report.metrics["failed-tool-result"].tp == 1
    assert report.metrics["failed-tool-result"].fp == 0
    assert report.metrics["failed-tool-result"].fn == 0
    assert report.metrics["failed-tool-result"].precision == 1.0
    assert report.metrics["failed-tool-result"].recall == 1.0
    assert report.metrics["missing-tool-result"].tp == 2
    assert report.metrics["missing-tool-result"].fp == 0
    assert report.metrics["missing-tool-result"].fn == 0
    assert report.metrics["missing-tool-result"].precision == 1.0
    assert report.metrics["missing-tool-result"].recall == 1.0


def test_metrics_do_not_match_equal_steps_across_different_cases() -> None:
    root = Path(__file__).parents[1] / "benchmarks" / "ground_truth"
    with tempfile.TemporaryDirectory() as temporary_directory:
        corpus = Path(temporary_directory)
        shutil.copy2(root.parent.parent / "LICENSE", corpus / "LICENSE")
        shutil.copy2(root / "traces" / "successful_tool_flow.jsonl", corpus / "negative.jsonl")
        shutil.copy2(root / "traces" / "explicit_error.jsonl", corpus / "positive.jsonl")
        manifest = {
            "spdx_license": "Apache-2.0",
            "license_file": "LICENSE",
            "provenance": "synthetic evaluator regression test",
            "covered_rules": ["explicit-error-event"],
            "cases": [
                {
                    "case_id": "false-negative-case",
                    "trace": "negative.jsonl",
                    "spdx_license": "Apache-2.0",
                    "provenance": "synthetic trace without an error event",
                    "expected": [
                        {
                            "rule_id": "explicit-error-event",
                            "evidence_step_indices": [0],
                        }
                    ],
                },
                {
                    "case_id": "false-positive-case",
                    "trace": "positive.jsonl",
                    "spdx_license": "Apache-2.0",
                    "provenance": "synthetic trace with an error event",
                    "expected": [],
                },
            ],
        }
        manifest_path = corpus / "manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        metrics = evaluate_corpus(manifest_path).metrics["explicit-error-event"]

    assert (metrics.tp, metrics.fp, metrics.fn) == (0, 1, 1)
