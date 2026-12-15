"""Explicit file output for human-reviewed regression test previews."""

from __future__ import annotations

import os
from pathlib import Path

from faultweft.ingest._atomic_writer import AtomicWriteError, write_new_file
from faultweft.redaction import RedactionPolicy, redact_text
from faultweft.regression import RegressionTestPreview

DEFAULT_MAX_TEST_BYTES = 1_048_576


class RegressionTestWriteError(ValueError):
    """Raised when a preview cannot be safely written to a new file."""


def write_regression_test_preview(
    preview: RegressionTestPreview,
    path: str | Path,
    *,
    allowed_root: str | Path | None = None,
    max_bytes: int = DEFAULT_MAX_TEST_BYTES,
    policy: RedactionPolicy | None = None,
) -> int:
    """Write preview source to a new `.py` file without overwriting anything.

    The generated source is only written as text; this function never imports
    or executes it. The returned value is the number of bytes written.
    """
    if not isinstance(preview, RegressionTestPreview) or not isinstance(preview.source, str):
        raise RegressionTestWriteError("a generated test preview is required")
    if preview.requires_review is not True:
        raise RegressionTestWriteError("a reviewable test preview is required")
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")

    destination = _resolve_allowed_test_path(
        path,
        allowed_root=allowed_root if allowed_root is not None else Path.cwd() / "tests",
        must_exist=False,
    )

    try:
        content = redact_text(preview.source, policy=policy).encode("utf-8")
    except UnicodeEncodeError:
        raise RegressionTestWriteError("cannot encode test preview") from None
    if len(content) > max_bytes:
        raise RegressionTestWriteError(f"test preview exceeds the {max_bytes}-byte limit")

    try:
        return write_new_file(content, destination, prefix=".faultweft-test-")
    except AtomicWriteError as exc:
        if exc.cleanup_failed and exc.published:
            raise RegressionTestWriteError(
                "test preview was written, but temporary cleanup failed; "
                "a hidden temporary file may remain"
            ) from None
        if exc.cleanup_failed:
            reason = (
                "test preview file already exists"
                if exc.already_exists
                else "cannot write test preview"
            )
            raise RegressionTestWriteError(
                f"{reason}; temporary cleanup failed and a hidden temporary file may remain"
            ) from None
        if exc.already_exists:
            raise RegressionTestWriteError("test preview file already exists") from None
        raise RegressionTestWriteError("cannot write test preview") from None


def _resolve_allowed_test_path(
    path: str | Path,
    *,
    allowed_root: str | Path,
    must_exist: bool,
) -> Path:
    """Resolve a Python test path and enforce a canonical directory boundary."""
    try:
        raw_path = os.fspath(path)
        if not isinstance(raw_path, str) or "\x00" in raw_path:
            raise ValueError("invalid path")
        candidate = Path(raw_path).expanduser()
        if ".." in candidate.parts:
            raise ValueError("parent traversal")
        root = Path(allowed_root).expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError("allowed root is not a directory")
        unresolved = candidate if candidate.is_absolute() else Path.cwd() / candidate
        if must_exist:
            resolved = unresolved.resolve(strict=True)
        else:
            parent = unresolved.parent.resolve(strict=True)
            resolved = parent / unresolved.name
        resolved.relative_to(root)
        if resolved == root:
            raise ValueError("path points to the allowed root")
        if resolved.suffix.lower() != ".py":
            raise RegressionTestWriteError("test preview extension must be .py")
        if must_exist and not resolved.is_file():
            raise ValueError("test target is not a regular file")
        return resolved
    except RegressionTestWriteError:
        raise
    except (OSError, TypeError, ValueError):
        raise RegressionTestWriteError(
            "test path must be inside the allowed project test directory"
        ) from None
