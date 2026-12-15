"""Fail-closed boundary for executing untrusted regression tests.

This module deliberately has no process-launch implementation. Until a verified
OS isolation backend is available, untrusted code is rejected without opening
the requested path or falling back to the trusted local test runner.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

SandboxStatus = Literal["sandbox_unavailable"]


@dataclass(frozen=True, slots=True)
class UntrustedTestResult:
    """Result of a fail-closed request to run untrusted test code."""

    status: SandboxStatus
    started: bool
    message: str


def run_untrusted_test(test_path: str | Path) -> UntrustedTestResult:
    """Reject untrusted execution until an OS-backed sandbox is verified.

    ``test_path`` is intentionally not resolved or opened. This API is kept
    separate from ``run_trusted_test`` so an unavailable sandbox cannot silently
    downgrade to an ordinary local subprocess.
    """
    del test_path
    return UntrustedTestResult(
        status="sandbox_unavailable",
        started=False,
        message="No verified OS isolation backend is available; the test was not opened or run.",
    )
