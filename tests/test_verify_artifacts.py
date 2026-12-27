"""Characterization tests for the offline artifact verifier."""

import io
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.ci import scan_verify_artifacts as scan


class ArtifactVerifierTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.metrics = self.root / "metrics.jsonl"

    def invoke(self, *args):
        errors = io.StringIO()
        with patch.object(sys, "argv", ["scan", *args]), redirect_stderr(errors):
            status = scan.main()
        return status, errors.getvalue().replace(str(self.root), "fixture")

    def test_metrics_accepts_blank_lines_and_allowed_top_level_keys(self):
        for content in ("", " \r\n", '{}\n{"event":"test","ts":1}\n'):
            with self.subTest(content=content):
                self.metrics.write_text(content, encoding="utf-8")
                self.assertEqual(self.invoke("--metrics", str(self.metrics)), (0, ""))

    def test_metrics_lists_all_problems_in_physical_line_order(self):
        self.metrics.write_bytes(
            b'\n{"z_unknown":"do-not-print","x_unknown":2}\r\n'
            b'not-json\n{"event":"valid"}\n{"another":true}'
        )
        self.assertEqual(
            self.invoke("--metrics", str(self.metrics)),
            (2, "fixture/metrics.jsonl:2: unknown fields ['x_unknown', 'z_unknown']\n"
             "fixture/metrics.jsonl:3: invalid JSON — Expecting value: line 1 column 1 (char 0)\n"
             "fixture/metrics.jsonl:5: unknown fields ['another']\n"),
        )

    def test_missing_file_and_missing_argument_keep_distinct_messages(self):
        self.assertEqual(self.invoke("--metrics"), (2, "--metrics requires a file argument\n"))
        self.assertEqual(
            self.invoke("--metrics", str(self.metrics)),
            (2, "fixture/metrics.jsonl: file not found\n"),
        )

    def test_combined_run_keeps_both_reports_and_every_duplicate_claim(self):
        self.metrics.write_text('{"unexpected":1}\n', encoding="utf-8")
        (self.root / "tracked.py").touch()
        (self.root / "untracked.py").touch()
        (self.root / "README.md").write_text(
            "deployed: tracked.py\nwired up: untracked.py\n"
            "deployed: missing.py\ndeployed: missing.py\n",
            encoding="utf-8",
        )
        paths = []

        def history(argv, *, cwd, **options):
            self.assertEqual(cwd, self.root)
            self.assertEqual(argv[:2], ["git", "log"])
            self.assertEqual(argv[-2], "--")
            paths.append(argv[-1])
            return subprocess.CompletedProcess(argv, 0, "abc\n" if argv[-1] == "tracked.py" else "")

        with patch.object(scan, "REPO_ROOT", self.root), patch.object(scan.subprocess, "run", history):
            status, errors = self.invoke("--metrics", str(self.metrics), "--claims")
        self.assertEqual(status, 2)
        self.assertEqual(paths, ["tracked.py", "untracked.py"])
        self.assertEqual(errors.splitlines(), [
            "fixture/metrics.jsonl:1: unknown fields ['unexpected']",
            "fixture/README.md: positive claim 'wired up: untracked.py' — no git history (vapor deploy)",
            "fixture/README.md: positive claim 'deployed: missing.py' — path missing on disk",
            "fixture/README.md: positive claim 'deployed: missing.py' — path missing on disk",
        ])

    def test_document_scope_and_order(self):
        locations = [
            "docs/verify/nested/proof.md", "docs/decisions/b.md", "docs/decisions/a.md",
            "docs/decisions/nested/not-scanned.md", "reference/INDEPENDENT-REVIEW.md",
            "README.md", "README.zh-CN.md", "CLAUDE.md", "other.md",
        ]
        for name in locations:
            file = self.root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("deployed: missing.py", encoding="utf-8")
        with patch.object(scan, "REPO_ROOT", self.root):
            status, errors = self.invoke("--claims")
        self.assertEqual(status, 2)
        indexes = [0, 4, 5]
        paths = [line.split(":", 1)[0] for line in errors.splitlines()]
        self.assertEqual(paths, ["fixture/" + locations[i] for i in indexes])


class MetricValueShapeTest(unittest.TestCase):
    def test_non_object_json_does_not_hide_later_diagnostics(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            for value in ("null", "[]", "[1,2]", "0", "-4.5", '"private-value"', "true", "false"):
                with self.subTest(value=value):
                    path.write_text('{"event":"ok"}\n' + value + '\n{"unknown":1}\n', encoding="utf-8")
                    errors = io.StringIO()
                    with redirect_stderr(errors):
                        status = scan.check_metrics(str(path))
                    self.assertEqual(status, 2)
                    self.assertEqual(errors.getvalue().splitlines(), [
                        f"{path}:2: expected a JSON object",
                        f"{path}:3: unknown fields ['unknown']",
                    ])


if __name__ == "__main__":
    unittest.main()
