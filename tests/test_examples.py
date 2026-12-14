from pathlib import Path
import importlib.util
import subprocess
import sys
import unittest


_PROJECT_ROOT = Path(__file__).resolve().parents[1]


class ExampleScriptTests(unittest.TestCase):
    @unittest.skipUnless(
        importlib.util.find_spec("langchain_core"),
        "LangChain Core is an optional example dependency",
    )
    def test_langchain_integration_example_runs_locally(self) -> None:
        example = _PROJECT_ROOT / "examples" / "langchain_integration.py"

        result = subprocess.run(
            [sys.executable, str(example)],
            cwd=_PROJECT_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Captured result:", result.stdout)
        self.assertIn("Replayed result:", result.stdout)
        self.assertIn("Original tool calls: 1", result.stdout)
        self.assertIn("Capture warnings: []", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_synthetic_end_to_end_example_runs_without_saving_files(self) -> None:
        example = _PROJECT_ROOT / "examples" / "end_to_end_synthetic.py"
        before = set(_PROJECT_ROOT.rglob("synthetic-end-to-end-run*"))

        result = subprocess.run(
            [sys.executable, str(example)],
            cwd=_PROJECT_ROOT,
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Observed tool order: search -> summarize", result.stdout)
        self.assertIn("Expected tool order: search -> approve -> summarize", result.stdout)
        self.assertIn("Finding rule: declared-tool-sequence", result.stdout)
        self.assertIn("Regression template preview (not saved or executed):", result.stdout)
        self.assertIn("from faultweft import ToolSequenceInvariant, analyze_trace", result.stdout)
        self.assertIn("Replayed search result:", result.stdout)
        self.assertIn("Replayed summary result:", result.stdout)
        self.assertIn("Replay complete: 0 calls remaining", result.stdout)
        self.assertEqual(result.stderr, "")
        self.assertEqual(set(_PROJECT_ROOT.rglob("synthetic-end-to-end-run*")), before)


if __name__ == "__main__":
    unittest.main()
