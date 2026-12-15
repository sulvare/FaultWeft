from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from faultweft import RegressionTestPreview, write_regression_test_preview
from faultweft.ingest._atomic_writer import AtomicWriteError
from faultweft.regression_files import RegressionTestWriteError


def make_preview(source: str = "# reviewed test source\n") -> RegressionTestPreview:
    return RegressionTestPreview(
        test_name="test_preview",
        finding_id="finding-1",
        rule_id="rule-1",
        explanation="review before use",
        source=source,
    )


class RegressionTestFileWriterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.folder = Path(self.temp_dir.name)

    def test_writes_exact_source_without_executing_it(self) -> None:
        marker = self.folder / "executed"
        source = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
        destination = self.folder / "test_preview.py"

        byte_count = write_regression_test_preview(
            make_preview(source), destination, allowed_root=self.folder
        )

        self.assertEqual(destination.read_text(encoding="utf-8"), source)
        self.assertEqual(byte_count, len(source.encode("utf-8")))
        self.assertFalse(marker.exists())
        self.assertEqual([item.name for item in self.folder.iterdir()], [destination.name])

    def test_refuses_to_overwrite_existing_file(self) -> None:
        destination = self.folder / "test_preview.py"
        destination.write_text("keep this", encoding="utf-8")

        with self.assertRaisesRegex(RegressionTestWriteError, "already exists"):
            write_regression_test_preview(make_preview(), destination, allowed_root=self.folder)

        self.assertEqual(destination.read_text(encoding="utf-8"), "keep this")

    def test_rejects_non_python_extension_and_does_not_create_file(self) -> None:
        destination = self.folder / "preview.txt"

        with self.assertRaisesRegex(RegressionTestWriteError, "extension"):
            write_regression_test_preview(make_preview(), destination, allowed_root=self.folder)

        self.assertFalse(destination.exists())
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_size_limit_is_checked_before_file_creation(self) -> None:
        destination = self.folder / "test_preview.py"

        with self.assertRaisesRegex(RegressionTestWriteError, "byte limit"):
            write_regression_test_preview(
                make_preview("# long source\n"), destination, allowed_root=self.folder, max_bytes=4
            )

        self.assertFalse(destination.exists())

    def test_does_not_create_missing_parent_directory(self) -> None:
        destination = self.folder / "missing" / "test_preview.py"

        with self.assertRaisesRegex(RegressionTestWriteError, "inside the allowed"):
            write_regression_test_preview(make_preview(), destination, allowed_root=self.folder)

        self.assertFalse(destination.parent.exists())

    def test_partial_write_does_not_publish_or_leave_a_file(self) -> None:
        destination = self.folder / "test_preview.py"

        class PartialWriter:
            def __init__(self, descriptor: int) -> None:
                self.descriptor = descriptor

            def __enter__(self) -> "PartialWriter":
                return self

            def write(self, content: bytes) -> int:
                partial = content[: max(1, len(content) // 2)]
                os.write(self.descriptor, partial)
                return len(partial)

            def __exit__(self, *_: object) -> None:
                os.close(self.descriptor)

        with patch(
            "faultweft.ingest._atomic_writer.os.fdopen",
            side_effect=lambda descriptor, _mode: PartialWriter(descriptor),
        ):
            with self.assertRaises(RegressionTestWriteError):
                write_regression_test_preview(make_preview(), destination, allowed_root=self.folder)

        self.assertFalse(destination.exists())
        self.assertEqual(list(self.folder.iterdir()), [])

    @unittest.skipIf(
        os.name == "nt",
        "Windows rename removes the temporary path during publication",
    )
    def test_cleanup_failure_reports_published_output_without_paths(self) -> None:
        destination = self.folder / "test_preview.py"
        original_unlink = Path.unlink
        temporary_paths: list[Path] = []

        def fail_temporary_unlink(
            candidate: Path,
            *args: object,
            **kwargs: object,
        ) -> None:
            if candidate.parent == self.folder and candidate.name.startswith(".faultweft-test-"):
                temporary_paths.append(candidate)
                raise OSError("simulated cleanup failure")
            original_unlink(candidate, *args, **kwargs)

        with patch.object(Path, "unlink", new=fail_temporary_unlink):
            with self.assertRaises(RegressionTestWriteError) as context:
                write_regression_test_preview(make_preview(), destination, allowed_root=self.folder)

        self.assertTrue(destination.is_file())
        self.assertEqual(len(temporary_paths), 1)
        self.assertTrue(temporary_paths[0].exists())
        message = str(context.exception)
        self.assertIn("written", message)
        self.assertIn("cleanup failed", message)
        self.assertNotIn(str(destination), message)
        self.assertNotIn(str(temporary_paths[0]), message)

    def test_atomic_writer_error_does_not_include_path_or_contents(self) -> None:
        # The internal exception contains only state flags for safe translation.
        error = AtomicWriteError(already_exists=True)
        self.assertNotIn(str(self.folder), str(error))
        self.assertNotIn("reviewed test source", str(error))

    def test_refuses_path_outside_allowed_root(self) -> None:
        destination = self.folder.parent / f"{self.folder.name}-outside.py"

        with self.assertRaisesRegex(RegressionTestWriteError, "inside the allowed"):
            write_regression_test_preview(make_preview(), destination, allowed_root=self.folder)

        self.assertFalse(destination.exists())

    def test_refuses_parent_traversal_even_when_resolved_path_is_inside(self) -> None:
        (self.folder / "nested").mkdir()
        destination = self.folder / "nested" / ".." / "test_preview.py"

        with self.assertRaisesRegex(RegressionTestWriteError, "inside the allowed"):
            write_regression_test_preview(make_preview(), destination, allowed_root=self.folder)

        self.assertFalse((self.folder / "test_preview.py").exists())


if __name__ == "__main__":
    unittest.main()
