from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch

from faultweft.cli import main
from faultweft.regression_runner import TrustedTestResult


class RunTestCliTests(TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.test_file = self.root / "test_example.py"
        self.test_file.write_text("def test_example():\n    assert True\n", encoding="utf-8")

    def run_cli(self, *args: str) -> tuple[int, str, str]:
        stdout = StringIO()
        stderr = StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_requires_interactive_terminal_without_running_test(self) -> None:
        stdin = Mock()
        stdin.isatty.return_value = False
        with (
            patch("sys.stdin", stdin),
            patch("faultweft.cli.run_trusted_test") as run_test,
        ):
            code, _, stderr = self.run_cli(
                "run-test", str(self.test_file), "--trusted-root", str(self.root)
            )

        self.assertEqual(code, 64)
        self.assertIn("interactive terminal", stderr)
        run_test.assert_not_called()

    def test_requires_exact_run_confirmation(self) -> None:
        stdin = Mock()
        stdin.isatty.return_value = True
        with (
            patch("sys.stdin", stdin),
            patch("builtins.input", return_value="run it"),
            patch("faultweft.cli.run_trusted_test") as run_test,
        ):
            code, stdout, _ = self.run_cli(
                "run-test", str(self.test_file), "--trusted-root", str(self.root)
            )

        self.assertEqual(code, 0)
        self.assertIn("Test not run", stdout)
        run_test.assert_not_called()

    def test_explicit_confirmation_runs_and_formats_result(self) -> None:
        stdin = Mock()
        stdin.isatty.return_value = True
        result = TrustedTestResult("passed", 0, 0.125, "1 passed\n", "")
        with (
            patch("sys.stdin", stdin),
            patch("builtins.input", return_value="run"),
            patch("faultweft.cli.run_trusted_test", return_value=result) as run_test,
        ):
            code, stdout, stderr = self.run_cli(
                "run-test",
                str(self.test_file),
                "--trusted-root",
                str(self.root),
                "--timeout",
                "15",
            )

        self.assertEqual(code, 0)
        self.assertIn("Regression test: passed", stdout)
        self.assertIn("access to local files and the network", stderr)
        self.assertIn(f"Test file: {self.test_file.resolve()}", stderr)
        self.assertIn(f"Trusted root: {self.root.resolve()}", stderr)
        run_test.assert_called_once_with(
            self.test_file.resolve(),
            trusted_root=self.root.resolve(),
            approved=True,
            timeout_seconds=15,
        )

    def test_json_output_stays_on_stdout_and_failure_returns_nonzero(self) -> None:
        stdin = Mock()
        stdin.isatty.return_value = True
        result = TrustedTestResult("failed", 1, 0.25, "1 failed\n", "")
        with (
            patch("sys.stdin", stdin),
            patch("builtins.input", return_value="run"),
            patch("faultweft.cli.run_trusted_test", return_value=result),
        ):
            code, stdout, stderr = self.run_cli(
                "run-test",
                str(self.test_file),
                "--trusted-root",
                str(self.root),
                "--format",
                "json",
            )

        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stdout)["status"], "failed")
        self.assertIn("WARNING", stderr)

    def test_invalid_target_is_rejected_before_approval_prompt(self) -> None:
        stdin = Mock()
        stdin.isatty.return_value = True
        outside = self.root.parent / f"{self.root.name}-outside.py"
        outside.write_text("def test_outside(): pass\n", encoding="utf-8")
        self.addCleanup(outside.unlink, missing_ok=True)
        with (
            patch("sys.stdin", stdin),
            patch("builtins.input") as input_mock,
            patch("faultweft.cli.run_trusted_test") as run_test,
        ):
            code, _, stderr = self.run_cli(
                "run-test",
                str(outside),
                "--trusted-root",
                str(self.root),
                "--format",
                "json",
            )

        self.assertEqual(code, 3)
        self.assertIn("TEST.PATH_INVALID", stderr)
        self.assertNotIn(str(outside), stderr)
        input_mock.assert_not_called()
        run_test.assert_not_called()


if __name__ == "__main__":
    import unittest

    unittest.main()
