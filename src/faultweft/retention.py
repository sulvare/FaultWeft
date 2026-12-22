"""Explicit, local cleanup for expired trace files in one selected folder."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import stat

from faultweft.ingest.files import read_trace_file


class RetentionError(ValueError):
    """Raised when a retention policy or selected directory is invalid."""


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """A caller-selected maximum age for local trace files."""

    max_age: timedelta

    def __post_init__(self) -> None:
        if not isinstance(self.max_age, timedelta) or self.max_age <= timedelta(0):
            raise RetentionError("max_age must be a positive timedelta")


@dataclass(frozen=True, slots=True)
class RetentionResult:
    """Names and counts that make dry-run and deletion behavior auditable."""

    cutoff: datetime
    dry_run: bool
    candidates: tuple[str, ...]
    deleted: tuple[str, ...]
    failed: tuple[str, ...]
    skipped_links: int
    skipped_changed: int


_PARTIAL_TRACE_NAME = re.compile(r"^.+\.jsonl\.[^.]+\.partial$", re.IGNORECASE)
_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def cleanup_expired_trace_files(
    directory: str | Path,
    *,
    policy: RetentionPolicy,
    now: datetime | None = None,
    dry_run: bool = True,
) -> RetentionResult:
    """Preview or remove expired trace files directly inside ``directory``.

    The scan is non-recursive and considers only `.json`, `.jsonl`, FaultWeft
    session `.partial` files, and abandoned FaultWeft trace-writer `.tmp` files.
    Symlinks, junctions, subdirectories, and special files are never followed
    or removed. Deletion unlinks directory entries; it is not secure erasure.
    """
    if not isinstance(policy, RetentionPolicy):
        raise RetentionError("policy must be a RetentionPolicy")
    if not isinstance(dry_run, bool):
        raise RetentionError("dry_run must be a boolean")

    selected_now = datetime.now(timezone.utc) if now is None else now
    if (
        not isinstance(selected_now, datetime)
        or selected_now.tzinfo is None
        or selected_now.utcoffset() is None
    ):
        raise RetentionError("now must be a timezone-aware datetime")
    cutoff = selected_now.astimezone(timezone.utc) - policy.max_age

    root = _resolve_directory(directory)
    candidates: list[tuple[str, os.stat_result]] = []
    skipped_links = 0
    failed: list[str] = []
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                is_trace = _is_trace_extension(entry.name)
                if not is_trace and not _is_managed_trace_name(entry.name):
                    continue
                try:
                    details = (root / entry.name).lstat()
                except OSError:
                    failed.append(entry.name)
                    continue
                if _is_link_or_reparse_point(details):
                    skipped_links += 1
                    continue
                if not stat.S_ISREG(details.st_mode):
                    continue
                if details.st_mtime >= cutoff.timestamp():
                    continue
                if is_trace:
                    try:
                        read_trace_file(root / entry.name)
                    except (OSError, ValueError):
                        # The extension alone does not establish that this is a FaultWeft trace.
                        continue
                candidates.append((entry.name, details))
    except OSError:
        raise RetentionError("cannot scan the selected trace directory") from None

    candidates.sort(key=lambda item: item[0].casefold())
    candidate_names = tuple(name for name, _ in candidates)
    deleted: list[str] = []
    skipped_changed = 0
    if not dry_run:
        for name, original_details in candidates:
            target = root / name
            try:
                current = target.lstat()
            except OSError:
                failed.append(name)
                continue
            if (
                _is_link_or_reparse_point(current)
                or not stat.S_ISREG(current.st_mode)
                or not _same_file(original_details, current)
                or current.st_mtime >= cutoff.timestamp()
            ):
                skipped_changed += 1
                continue
            try:
                target.unlink()
            except OSError:
                failed.append(name)
            else:
                deleted.append(name)

    return RetentionResult(
        cutoff=cutoff,
        dry_run=dry_run,
        candidates=candidate_names,
        deleted=tuple(deleted),
        failed=tuple(failed),
        skipped_links=skipped_links,
        skipped_changed=skipped_changed,
    )


def _resolve_directory(directory: str | Path) -> Path:
    try:
        raw = os.fspath(directory)
        if not isinstance(raw, str) or "\x00" in raw:
            raise ValueError
        candidate = Path(raw).expanduser()
        details = candidate.lstat()
        if _is_link_or_reparse_point(details) or not stat.S_ISDIR(details.st_mode):
            raise ValueError
        return candidate.resolve(strict=True)
    except (OSError, TypeError, ValueError):
        raise RetentionError("directory must be an existing non-symlink folder") from None


def _is_link_or_reparse_point(details: os.stat_result) -> bool:
    attributes = getattr(details, "st_file_attributes", 0)
    return stat.S_ISLNK(details.st_mode) or bool(attributes & _REPARSE_POINT)


def _same_file(left: os.stat_result, right: os.stat_result) -> bool:
    return (
        left.st_dev,
        left.st_ino,
        left.st_size,
        left.st_mtime_ns,
    ) == (
        right.st_dev,
        right.st_ino,
        right.st_size,
        right.st_mtime_ns,
    )


def _is_managed_trace_name(name: str) -> bool:
    lowered = name.casefold()
    if name.startswith(".") and _PARTIAL_TRACE_NAME.fullmatch(name):
        return True
    return (
        name.startswith(".faultweft-")
        and not name.startswith(".faultweft-test-")
        and lowered.endswith(".tmp")
    )


def _is_trace_extension(name: str) -> bool:
    return name.casefold().endswith((".json", ".jsonl"))
