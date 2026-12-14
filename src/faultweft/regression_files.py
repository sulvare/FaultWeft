"""Explicit file output for human-reviewed regression test previews."""

from __future__ import annotations

from pathlib import Path

from faultweft.ingest._atomic_writer import AtomicWriteError, write_new_file
from faultweft.regression import RegressionTestPreview

DEFAULT_MAX_TEST_BYTES = 1_048_576


class RegressionTestWriteError(ValueError):
    """Raised when a preview cannot be safely written to a new file."""


def write_regression_test_preview(
    preview: RegressionTestPreview,
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_TEST_BYTES,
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

    try:
        destination = Path(path).expanduser()
    except (OSError, TypeError, ValueError):
        raise RegressionTestWriteError("cannot write test preview") from None

    if destination.suffix.lower() != ".py":
        raise RegressionTestWriteError("test preview extension must be .py")

    try:
        content = preview.source.encode("utf-8")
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
