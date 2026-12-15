from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

from faultweft import run_untrusted_test


class UntrustedSandboxBoundaryTests(unittest.TestCase):
    def test_unavailable_sandbox_rejects_without_starting_or_opening_test(self) -> None:
        missing_path = Path("missing-untrusted-test.py")
        with (
            patch("subprocess.Popen") as process_start,
            patch("builtins.open", side_effect=AssertionError("must not open test")) as file_open,
        ):
            result = run_untrusted_test(missing_path)

        self.assertEqual(result.status, "sandbox_unavailable")
        self.assertFalse(result.started)
        self.assertIn("not opened or run", result.message)
        process_start.assert_not_called()
        file_open.assert_not_called()

    def test_untrusted_api_never_falls_back_to_trusted_runner(self) -> None:
        with (
            patch("faultweft.regression_runner.run_trusted_test") as trusted_runner,
            patch("subprocess.Popen") as process_start,
        ):
            result = run_untrusted_test("test_hostile.py")

        self.assertEqual(result.status, "sandbox_unavailable")
        trusted_runner.assert_not_called()
        process_start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
