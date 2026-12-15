import importlib.util
from datetime import datetime, timezone
from io import BytesIO
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from faultweft import (
    AgentEvent,
    EventKind,
    KnownToolsInvariant,
    Trace,
    analyze_trace,
    preview_regression_test,
    write_regression_test_preview,
)
from faultweft.regression_runner import (
    _BoundedCapture,
    _clean_output,
    MAX_CAPTURE_BYTES,
    run_trusted_test,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TrustedRegressionRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.test_file = self.root / "test_local.py"
        self.test_file.write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    def test_requires_explicit_approval_before_starting_subprocess(self) -> None:
        with patch("faultweft.regression_runner.subprocess.Popen") as run:
            result = run_trusted_test(self.test_file, trusted_root=self.root)

        self.assertEqual(result.status, "approval_required")
        run.assert_not_called()

    def test_rejects_paths_outside_root_and_parent_traversal(self) -> None:
        outside = self.root.parent / f"{self.root.name}-outside.py"
        outside.write_text("def test_ok(): pass\n", encoding="utf-8")
        self.addCleanup(outside.unlink, missing_ok=True)

        for test_path in (outside, self.root / "nested" / ".." / "test_local.py"):
            with self.subTest(test_path=test_path):
                result = run_trusted_test(
                    test_path,
                    trusted_root=self.root,
                    approved=True,
                )
                self.assertEqual(result.status, "invalid_path")

    def test_rejects_symlink_that_resolves_outside_root(self) -> None:
        outside = self.root.parent / f"{self.root.name}-outside.py"
        outside.write_text("def test_ok(): pass\n", encoding="utf-8")
        self.addCleanup(outside.unlink, missing_ok=True)
        link = self.root / "test_link.py"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is not available")

        result = run_trusted_test(link, trusted_root=self.root, approved=True)

        self.assertEqual(result.status, "invalid_path")

    def test_rejects_timeout_outside_one_to_three_hundred_seconds(self) -> None:
        for timeout in (0, 301, float("inf"), True):
            with self.subTest(timeout=timeout):
                result = run_trusted_test(
                    self.test_file,
                    trusted_root=self.root,
                    approved=True,
                    timeout_seconds=timeout,
                )
                self.assertEqual(result.status, "invalid_timeout")

    def test_uses_fixed_command_reduced_environment_and_scrubs_output(self) -> None:
        process = Mock()
        process.stdout = BytesIO(
            (
                "passed token=synthetic-secret "
                "AWS_SECRET_ACCESS_KEY=synthetic-aws-secret "
                "OPENAI_API_KEY=synthetic-openai-secret\n"
            ).encode("utf-8")
        )
        process.stderr = BytesIO(b"")
        process.wait.return_value = 0
        with (
            patch.dict(os.environ, {"API_KEY": "parent-secret"}, clear=True),
            patch("faultweft.regression_runner.importlib.util.find_spec", return_value=object()),
            patch("faultweft.regression_runner.subprocess.Popen", return_value=process) as run,
        ):
            result = run_trusted_test(
                self.test_file,
                trusted_root=self.root,
                approved=True,
                timeout_seconds=9,
            )

        self.assertEqual(result.status, "passed")
        self.assertIn("[REDACTED]", result.stdout)
        self.assertNotIn("synthetic-secret", result.stdout)
        self.assertNotIn("synthetic-aws-secret", result.stdout)
        self.assertNotIn("synthetic-openai-secret", result.stdout)
        environment = run.call_args.kwargs["env"]
        self.assertNotIn("parent-secret", environment.values())
        self.assertNotIn("API_KEY", environment)
        self.assertEqual(environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"], "1")
        self.assertEqual(environment["PYTHONNOUSERSITE"], "1")
        self.assertEqual(run.call_args.kwargs["shell"], False)
        self.assertEqual(run.call_args.kwargs["cwd"], self.root.resolve())
        self.assertEqual(run.call_args.args[0][1:3], ["-m", "pytest"])
        self.assertIn("--confcutdir", run.call_args.args[0])
        self.assertIn("--rootdir", run.call_args.args[0])
        self.assertEqual(run.call_args.args[0][-1], str(self.test_file.resolve()))
        process.wait.assert_called_once_with(timeout=9.0)

    def test_reports_pytest_unavailable_without_running_process(self) -> None:
        with (
            patch("faultweft.regression_runner.importlib.util.find_spec", return_value=None),
            patch("faultweft.regression_runner.subprocess.Popen") as run,
        ):
            result = run_trusted_test(
                self.test_file,
                trusted_root=self.root,
                approved=True,
            )

        self.assertEqual(result.status, "runner_unavailable")
        run.assert_not_called()

    def test_timeout_and_capture_output_are_bounded_and_scrubbed(self) -> None:
        process = Mock()
        process.stdout = BytesIO(b"Bearer abcdefghijk")
        process.stderr = BytesIO(b"token=private\n")
        process.wait.side_effect = [subprocess.TimeoutExpired(cmd=["pytest"], timeout=1), -9]
        with (
            patch("faultweft.regression_runner.importlib.util.find_spec", return_value=object()),
            patch("faultweft.regression_runner.subprocess.Popen", return_value=process),
        ):
            result = run_trusted_test(
                self.test_file,
                trusted_root=self.root,
                approved=True,
                timeout_seconds=1,
            )

        self.assertEqual(result.status, "timed_out")
        self.assertIn("[REDACTED]", result.stdout)
        self.assertIn("[REDACTED]", result.stderr)
        self.assertLessEqual(len(result.stdout.encode("utf-8")), MAX_CAPTURE_BYTES)
        process.kill.assert_called_once_with()

    def test_truncates_oversized_output(self) -> None:
        process = Mock()
        process.stdout = BytesIO(b"x" * (MAX_CAPTURE_BYTES + 10))
        process.stderr = BytesIO(b"")
        process.wait.return_value = 1
        with (
            patch("faultweft.regression_runner.importlib.util.find_spec", return_value=object()),
            patch("faultweft.regression_runner.subprocess.Popen", return_value=process),
        ):
            result = run_trusted_test(
                self.test_file,
                trusted_root=self.root,
                approved=True,
            )

        self.assertEqual(result.status, "failed")
        self.assertIn("output truncated", result.stdout)
        self.assertLessEqual(len(result.stdout.encode("utf-8")), MAX_CAPTURE_BYTES)

    def test_pipe_reader_discards_excess_while_continuing_to_drain(self) -> None:
        class RepeatingStream:
            def __init__(self) -> None:
                self.remaining_chunks = 128
                self.bytes_read = 0

            def read(self, size: int) -> bytes:
                if self.remaining_chunks == 0:
                    return b""
                self.remaining_chunks -= 1
                self.bytes_read += size
                return b"x" * size

        stream = RepeatingStream()
        capture = _BoundedCapture()
        capture.drain(stream)  # type: ignore[arg-type]
        output, truncated = capture.snapshot()

        self.assertEqual(stream.remaining_chunks, 0)
        self.assertEqual(stream.bytes_read, 128 * 8192)
        self.assertTrue(truncated)
        self.assertEqual(len(output.encode("utf-8")), MAX_CAPTURE_BYTES)

    def test_truncated_private_key_block_is_redacted_without_end_marker(self) -> None:
        raw = BytesIO(
            b"-----BEGIN PRIVATE KEY-----"
            + b"synthetic-private-key-material-" * 1024
            + b"-----END PRIVATE KEY-----"
        )
        capture = _BoundedCapture()
        capture.drain(raw)
        output, truncated = capture.snapshot()

        cleaned = _clean_output(output, truncated=truncated)

        self.assertTrue(truncated)
        self.assertIn("[REDACTED PRIVATE KEY]", cleaned)
        self.assertNotIn("synthetic-private-key-material", cleaned)

    @unittest.skipIf(
        importlib.util.find_spec("pytest") is None,
        "pytest is not installed in this environment",
    )
    def test_synthetic_regression_demo_fails_before_fix_and_passes_after(self) -> None:
        before = PROJECT_ROOT / "examples" / "regression_cycle" / "before_fix"
        after = PROJECT_ROOT / "examples" / "regression_cycle" / "after_fix"

        before_result = run_trusted_test(
            before / "test_regression.py",
            trusted_root=before,
            approved=True,
        )
        after_result = run_trusted_test(
            after / "test_regression.py",
            trusted_root=after,
            approved=True,
        )

        self.assertEqual(
            before_result.status,
            "failed",
            before_result.stdout + before_result.stderr,
        )
        self.assertEqual(
            after_result.status,
            "passed",
            after_result.stdout + after_result.stderr,
        )

    @unittest.skipIf(
        importlib.util.find_spec("pytest") is None,
        "pytest is not installed in this environment",
    )
    def test_generated_preview_write_and_run_fails_before_then_passes_after(self) -> None:
        timestamp = datetime(2026, 12, 15, tzinfo=timezone.utc)
        trace = Trace(
            "generated-demo-before-fix",
            (
                AgentEvent(
                    "generated-demo-before-fix",
                    0,
                    EventKind.TOOL_CALL,
                    timestamp,
                    {"name": "legacy_search", "arguments": {"query": "synthetic"}},
                ),
            ),
        )
        invariant = KnownToolsInvariant(
            invariant_id="generated-demo-known-tools",
            known_tools=frozenset({"search"}),
        )
        finding = analyze_trace(trace, invariants=(invariant,))[0]
        preview = preview_regression_test(trace, finding, invariant)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            results = []
            for name, tool_name in (("before_fix", "legacy_search"), ("after_fix", "search")):
                test_root = root / name
                test_root.mkdir()
                fixture = (
                    "from datetime import datetime, timezone\n\n"
                    "import pytest\n\n"
                    "from faultweft import AgentEvent, EventKind, Trace\n\n\n"
                    "@pytest.fixture\n"
                    "def trace_under_test():\n"
                    "    timestamp = datetime(2026, 12, 15, tzinfo=timezone.utc)\n"
                    "    return Trace(\n"
                    "        'generated-demo',\n"
                    "        (AgentEvent(\n"
                    "            'generated-demo', 0, EventKind.TOOL_CALL, timestamp,\n"
                    f"            {{'name': {tool_name!r}, 'arguments': "
                    f"{{'query': 'synthetic'}}}},\n"
                    "        ),),\n"
                    "    )\n"
                )
                (test_root / "conftest.py").write_text(fixture, encoding="utf-8")
                test_path = test_root / "test_generated_regression.py"
                write_regression_test_preview(
                    preview,
                    test_path,
                    allowed_root=test_root,
                )
                results.append(
                    run_trusted_test(
                        test_path,
                        trusted_root=test_root,
                        approved=True,
                    )
                )

        self.assertEqual(results[0].status, "failed", results[0].stdout + results[0].stderr)
        self.assertEqual(results[1].status, "passed", results[1].stdout + results[1].stderr)


if __name__ == "__main__":
    unittest.main()
