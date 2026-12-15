"""Explicit execution of trusted, project-owned regression tests.

This runner is not a sandbox. A test can still read files available to the user
and access the network, so callers must only approve code they trust.
"""

from __future__ import annotations

import importlib.util
import math
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

from faultweft.regression_files import _resolve_allowed_test_path

TestRunStatus = Literal[
    "passed",
    "failed",
    "timed_out",
    "runner_unavailable",
    "runner_error",
    "approval_required",
    "invalid_path",
    "invalid_timeout",
]

MAX_TEST_TIMEOUT_SECONDS = 300
MAX_CAPTURE_BYTES = 16_384

_PRIVATE_KEY = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----",
    re.IGNORECASE | re.DOTALL,
)
_INCOMPLETE_PRIVATE_KEY = re.compile(
    r"-----BEGIN [^-]*PRIVATE KEY-----.*\Z",
    re.IGNORECASE | re.DOTALL,
)
_BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+")
_CREDENTIAL = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|auth(?:orization)?|"
    r"aws[_-]?secret[_-]?access[_-]?key|bearer[_-]?token|client[_-]?secret|"
    r"cookie|credentials?|id[_-]?token|openai[_-]?api[_-]?key|password|"
    r"private[_-]?key|refresh[_-]?token|secret[_-]?access[_-]?key|secret|"
    r"session[_-]?token|set[_-]?cookie|token|x[_-]?api[_-]?key)"
    r"\b(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_COMMON_TOKEN = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"
)


@dataclass(frozen=True, slots=True)
class TrustedTestResult:
    """Bounded and best-effort-scrubbed result from one local pytest run."""

    status: TestRunStatus
    exit_code: int | None
    duration_seconds: float
    stdout: str
    stderr: str


@dataclass(frozen=True, slots=True)
class TrustedTestTarget:
    """Canonical test file and trust root shown before explicit approval."""

    path: Path
    root: Path


class TrustedTestPathError(ValueError):
    """Raised when a test file is not inside its selected trust root."""


class _BoundedCapture:
    """Drain a pipe continuously while retaining only a small fixed prefix."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._truncated = False
        self._lock = threading.Lock()

    def drain(self, stream: BinaryIO) -> None:
        try:
            while chunk := stream.read(8192):
                with self._lock:
                    remaining = MAX_CAPTURE_BYTES - len(self._buffer)
                    if remaining > 0:
                        self._buffer.extend(chunk[:remaining])
                    if len(chunk) > max(remaining, 0):
                        self._truncated = True
        except (OSError, ValueError):
            return

    def snapshot(self) -> tuple[str, bool]:
        with self._lock:
            return bytes(self._buffer).decode("utf-8", errors="replace"), self._truncated


def resolve_trusted_test_target(
    test_path: str | Path,
    *,
    trusted_root: str | Path,
) -> TrustedTestTarget:
    """Resolve and validate a test target before asking the user to approve it."""
    try:
        root = Path(trusted_root).expanduser().resolve(strict=True)
        resolved_test = _resolve_allowed_test_path(
            test_path,
            allowed_root=root,
            must_exist=True,
        )
    except (OSError, TypeError, ValueError):
        raise TrustedTestPathError("test file must be inside the selected trusted root") from None
    return TrustedTestTarget(path=resolved_test, root=root)


def run_trusted_test(
    test_path: str | Path,
    *,
    trusted_root: str | Path,
    approved: bool = False,
    timeout_seconds: int | float = 30,
) -> TrustedTestResult:
    """Run one approved `.py` test under a trusted project directory.

    The command is fixed to the current interpreter and pytest. It uses no
    shell, forwards no arbitrary arguments, and gives the child a small
    environment without parent-process credentials. It does not sandbox code.
    """
    if approved is not True:
        return _result("approval_required", "Explicit test approval is required.")
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
        return _result("invalid_timeout", "Test timeout must be between 1 and 300 seconds.")
    if isinstance(timeout_seconds, float) and not math.isfinite(timeout_seconds):
        return _result("invalid_timeout", "Test timeout must be between 1 and 300 seconds.")
    if not 1 <= timeout_seconds <= MAX_TEST_TIMEOUT_SECONDS:
        return _result("invalid_timeout", "Test timeout must be between 1 and 300 seconds.")

    try:
        target = resolve_trusted_test_target(
            test_path,
            trusted_root=trusted_root,
        )
    except TrustedTestPathError:
        return _result("invalid_path", "Test file must be inside the trusted root.")

    if importlib.util.find_spec("pytest") is None:
        return _result("runner_unavailable", "pytest is not installed in this Python environment.")

    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "--tb=no",
        "--show-capture=no",
        "--no-header",
        "--no-summary",
        "-p",
        "no:cacheprovider",
        "--confcutdir",
        str(target.root),
        "--rootdir",
        str(target.root),
        str(target.path),
    ]
    started = time.monotonic()
    try:
        process = subprocess.Popen(
            command,
            cwd=target.root,
            env=_safe_child_environment(),
            shell=False,
            close_fds=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError:
        return TrustedTestResult(
            status="runner_error",
            exit_code=None,
            duration_seconds=round(time.monotonic() - started, 3),
            stdout="",
            stderr="Test runner could not be started.",
        )

    assert process.stdout is not None
    assert process.stderr is not None
    stdout_capture = _BoundedCapture()
    stderr_capture = _BoundedCapture()
    readers = (
        threading.Thread(target=stdout_capture.drain, args=(process.stdout,), daemon=True),
        threading.Thread(target=stderr_capture.drain, args=(process.stderr,), daemon=True),
    )
    for reader in readers:
        reader.start()

    timed_out = False
    wait_failed = False
    return_code: int | None = None
    try:
        return_code = process.wait(timeout=float(timeout_seconds))
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            process.kill()
        except OSError:
            pass
        try:
            return_code = process.wait()
        except OSError:
            wait_failed = True
    except OSError:
        wait_failed = True
        try:
            process.kill()
        except OSError:
            pass
    finally:
        for reader in readers:
            reader.join(timeout=1)
        for stream in (process.stdout, process.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
        for reader in readers:
            reader.join(timeout=1)

    stdout_text, stdout_truncated = stdout_capture.snapshot()
    stderr_text, stderr_truncated = stderr_capture.snapshot()
    if wait_failed:
        return TrustedTestResult(
            status="runner_error",
            exit_code=None,
            duration_seconds=round(time.monotonic() - started, 3),
            stdout=_clean_output(stdout_text, truncated=stdout_truncated),
            stderr="Test runner status could not be collected.",
        )
    return TrustedTestResult(
        status=(
            "timed_out"
            if timed_out
            else "passed"
            if return_code == 0
            else "failed"
        ),
        exit_code=None if timed_out else return_code,
        duration_seconds=round(time.monotonic() - started, 3),
        stdout=_clean_output(stdout_text, truncated=stdout_truncated),
        stderr=_clean_output(stderr_text, truncated=stderr_truncated),
    )


def _safe_child_environment() -> dict[str, str]:
    """Keep OS process essentials, but never copy the caller's full env."""
    allowed = (
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "TMPDIR",
    )
    environment = {name: os.environ[name] for name in allowed if name in os.environ}
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    environment["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    environment["PYTHONNOUSERSITE"] = "1"
    return environment


def _clean_output(value: str, *, truncated: bool = False) -> str:
    cleaned = _PRIVATE_KEY.sub("[REDACTED PRIVATE KEY]", value)
    if truncated:
        cleaned = _INCOMPLETE_PRIVATE_KEY.sub("[REDACTED PRIVATE KEY]", cleaned)
    cleaned = _BEARER.sub(r"\1[REDACTED]", cleaned)
    cleaned = _CREDENTIAL.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _COMMON_TOKEN.sub("[REDACTED TOKEN]", cleaned)
    encoded = cleaned.encode("utf-8")
    marker = "\n[output truncated]"
    if truncated or len(encoded) > MAX_CAPTURE_BYTES:
        max_content_bytes = MAX_CAPTURE_BYTES - len(marker.encode("utf-8"))
        cleaned = encoded[:max_content_bytes].decode("utf-8", errors="ignore") + marker
    return cleaned


def _result(status: TestRunStatus, message: str = "") -> TrustedTestResult:
    return TrustedTestResult(
        status=status,
        exit_code=None,
        duration_seconds=0.0,
        stdout="",
        stderr=message,
    )
