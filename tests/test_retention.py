"""Tests for explicit and non-recursive trace retention cleanup."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from faultweft import (
    RetentionError,
    RetentionPolicy,
    TraceRecorder,
    cleanup_expired_trace_files,
    trace_to_json,
    trace_to_jsonl,
)
from faultweft.cli import main


class RetentionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.folder = Path(self.temp_dir.name)
        self.now = datetime(2026, 12, 16, tzinfo=timezone.utc)
        self.trace = TraceRecorder("retention-test").finish()

    def _touch(self, name: str, *, age: timedelta) -> Path:
        path = self.folder / name
        if path.suffix.casefold() == ".json":
            content = trace_to_json(self.trace)
        elif path.suffix.casefold() == ".jsonl":
            content = trace_to_jsonl(self.trace)
        else:
            content = "synthetic temporary trace file"
        path.write_text(content, encoding="utf-8")
        timestamp = (self.now - age).timestamp()
        os.utime(path, (timestamp, timestamp))
        return path

    def test_dry_run_lists_expired_files_without_deleting(self) -> None:
        old_json = self._touch("old.json", age=timedelta(days=3))
        old_jsonl = self._touch("old.jsonl", age=timedelta(days=2))
        unrelated_json = self.folder / "notes.json"
        unrelated_json.write_text('{"not":"a FaultWeft trace"}', encoding="utf-8")
        unrelated_jsonl = self.folder / "notes.jsonl"
        unrelated_jsonl.write_text("not a JSONL trace\n", encoding="utf-8")
        active = self._touch("active.jsonl", age=timedelta(hours=2))
        unrelated = self._touch("notes.txt", age=timedelta(days=30))
        nested_dir = self.folder / "nested"
        nested_dir.mkdir()
        nested = nested_dir / "nested-old.json"
        nested.write_text("synthetic", encoding="utf-8")
        os.utime(nested, (old_json.stat().st_mtime, old_json.stat().st_mtime))
        old_timestamp = (self.now - timedelta(days=30)).timestamp()
        os.utime(unrelated_json, (old_timestamp, old_timestamp))
        os.utime(unrelated_jsonl, (old_timestamp, old_timestamp))

        result = cleanup_expired_trace_files(
            self.folder,
            policy=RetentionPolicy(timedelta(days=1)),
            now=self.now,
        )

        self.assertTrue(result.dry_run)
        self.assertEqual(result.candidates, ("old.json", "old.jsonl"))
        self.assertEqual(result.deleted, ())
        self.assertTrue(old_json.exists())
        self.assertTrue(old_jsonl.exists())
        self.assertTrue(active.exists())
        self.assertTrue(unrelated.exists())
        self.assertTrue(unrelated_json.exists())
        self.assertTrue(unrelated_jsonl.exists())
        self.assertTrue(nested.exists())

    def test_apply_deletes_only_old_managed_trace_files(self) -> None:
        old_trace = self._touch("old.json", age=timedelta(days=5))
        old_jsonl = self._touch("old.jsonl", age=timedelta(days=5))
        unrelated_json = self._touch("notes.json", age=timedelta(days=5))
        unrelated_json.write_text('{"keep":"unrelated"}', encoding="utf-8")
        unrelated_jsonl = self._touch("notes.jsonl", age=timedelta(days=5))
        unrelated_jsonl.write_text("keep unrelated data\n", encoding="utf-8")
        old_timestamp = (self.now - timedelta(days=5)).timestamp()
        os.utime(unrelated_json, (old_timestamp, old_timestamp))
        os.utime(unrelated_jsonl, (old_timestamp, old_timestamp))
        old_partial = self._touch(".trace.jsonl.abcd.partial", age=timedelta(days=5))
        old_temp = self._touch(".faultweft-abcd.tmp", age=timedelta(days=5))
        old_test_temp = self._touch(".faultweft-test-abcd.tmp", age=timedelta(days=5))
        active = self._touch("active.json", age=timedelta(hours=1))
        other = self._touch("keep.txt", age=timedelta(days=5))

        result = cleanup_expired_trace_files(
            self.folder,
            policy=RetentionPolicy(timedelta(days=2)),
            now=self.now,
            dry_run=False,
        )

        self.assertFalse(result.dry_run)
        self.assertEqual(
            result.deleted,
            (
                ".faultweft-abcd.tmp",
                ".trace.jsonl.abcd.partial",
                "old.json",
                "old.jsonl",
            ),
        )
        for path in (old_trace, old_jsonl, old_partial, old_temp):
            self.assertFalse(path.exists())
        for path in (old_test_temp, active, other, unrelated_json, unrelated_jsonl):
            self.assertTrue(path.exists())

    def test_symlinks_are_skipped_without_touching_their_targets(self) -> None:
        outside_dir = Path(self.temp_dir.name).parent / f"{Path(self.temp_dir.name).name}-outside"
        outside_dir.mkdir()
        self.addCleanup(lambda: outside_dir.rmdir())
        outside = outside_dir / "outside.json"
        outside.write_text("synthetic outside file", encoding="utf-8")
        self.addCleanup(outside.unlink, missing_ok=True)
        timestamp = (self.now - timedelta(days=5)).timestamp()
        os.utime(outside, (timestamp, timestamp))
        link = self.folder / "linked.json"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is not available")

        result = cleanup_expired_trace_files(
            self.folder,
            policy=RetentionPolicy(timedelta(days=1)),
            now=self.now,
            dry_run=False,
        )

        self.assertEqual(result.candidates, ())
        self.assertEqual(result.skipped_links, 1)
        self.assertTrue(link.is_symlink())
        self.assertEqual(outside.read_text(encoding="utf-8"), "synthetic outside file")

    def test_invalid_age_time_and_directory_are_rejected(self) -> None:
        with self.assertRaises(RetentionError):
            RetentionPolicy(timedelta(0))
        with self.assertRaises(RetentionError):
            cleanup_expired_trace_files(
                self.folder,
                policy=RetentionPolicy(timedelta(days=1)),
                now=datetime(2026, 12, 16),
            )
        with self.assertRaises(RetentionError):
            cleanup_expired_trace_files(
                self.folder / "missing",
                policy=RetentionPolicy(timedelta(days=1)),
                now=self.now,
            )

    def test_deletion_failures_are_reported_per_file(self) -> None:
        old_trace = self._touch("race.json", age=timedelta(days=5))
        self._touch("other.json", age=timedelta(days=5))

        with patch("faultweft.retention.Path.unlink", side_effect=PermissionError):
            result = cleanup_expired_trace_files(
                self.folder,
                policy=RetentionPolicy(timedelta(days=2)),
                now=self.now,
                dry_run=False,
            )

        self.assertEqual(result.failed, ("other.json", "race.json"))
        self.assertTrue(old_trace.exists())

    def test_cli_previews_by_default_and_requires_apply_for_deletion(self) -> None:
        old_trace = self._touch("cli-old.json", age=timedelta(days=5))
        output = io.StringIO()

        with redirect_stdout(output):
            preview_code = main(["cleanup-traces", str(self.folder), "--older-than-days", "2"])
        self.assertEqual(preview_code, 0)
        self.assertIn("Dry run", output.getvalue())
        self.assertIn("cli-old.json", output.getvalue())
        self.assertTrue(old_trace.exists())

        output = io.StringIO()
        with redirect_stdout(output):
            apply_code = main(
                [
                    "cleanup-traces",
                    str(self.folder),
                    "--older-than-days",
                    "2",
                    "--apply",
                ]
            )
        self.assertEqual(apply_code, 0)
        self.assertIn("1 deleted", output.getvalue())
        self.assertFalse(old_trace.exists())

    def test_cli_rejects_invalid_age(self) -> None:
        output = io.StringIO()
        errors = io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = main(["cleanup-traces", str(self.folder), "--older-than-days", "0"])
        self.assertEqual(code, 64)
        self.assertIn("between 1 and 36500", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
