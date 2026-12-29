"""Regression tests for durable timing and failure reports."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path

from reporting import Report, artifact_prefix


class ArtifactTests(unittest.TestCase):
    def test_artifact_prefix(self):
        env = dict(GITHUB_REPOSITORY="owner/example", GITHUB_RUN_NUMBER="42")
        for selection in ("pr", "health", "dependencies", "release"):
            env["CI_SELECTION"] = selection
            self.assertEqual(artifact_prefix(env), f"example-{selection}-0042")
        env["GITHUB_RUN_NUMBER"] = "10001"
        self.assertEqual(artifact_prefix(env), "example-release-10001")


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(io.StringIO()))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.report = Report(self.root, Path(__file__).resolve().parent)

    def read(self):
        return json.loads(
            (self.report.path / "summary.json").read_text(encoding="utf-8")
        )

    def test_partial_and_final(self):
        log = self.report
        with log.job("wheel", {}, "wheel"):
            with log.stage("dependencies"):
                self.assertEqual(
                    self.read()["jobs"][0]["stages"][0]["status"], "running"
                )
                log.command(
                    self.root,
                    sys.executable,
                    "-c",
                    "print('pkg==1')",
                    inventory="deps.txt",
                )
            (log.folder / "pytest.xml").write_text(
                '<testsuite tests="3" failures="1" skipped="1"/>'
            )
            log.junit()
        log.finish("passed")
        data = self.read()
        self.assertIsNotNone(datetime.fromisoformat(data["start"]).tzinfo)
        self.assertGreaterEqual(data["seconds"], data["stage_seconds"]["dependencies"])
        self.assertEqual(data["jobs"][0]["pytest"]["tests"], 3)
        self.assertIn("pkg==1", (log.path / "wheel/deps.txt").read_text())

    def test_failure_survives_cleanup(self):
        log = self.report
        with self.assertRaises(subprocess.CalledProcessError):
            with log.job("source", {}, "source"):
                try:
                    with log.stage("pytest"):
                        log.command(
                            self.root, sys.executable, "-c", "raise SystemExit(5)"
                        )
                finally:
                    with log.stage("cleanup"):
                        pass
        log.finish("failed")
        row = self.read()["jobs"][0]
        self.assertEqual(row["failed_stage"], "pytest")
        self.assertEqual(row["stages"][0]["code"], 5)
        self.assertEqual(row["stages"][1]["status"], "passed")

    def test_interrupted(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.report.stage("build"):
                raise KeyboardInterrupt
        self.report.finish("interrupted")
        self.assertEqual(self.read()["stages"][0]["status"], "interrupted")

    def test_unique_directories(self):
        other = Report(self.root, self.root)
        self.assertNotEqual(other.path, self.report.path)

    def test_quick_progress(self):
        log = self.report
        log.set_plan([{"profile": "full"}] * 3, ["wheel", "source"])
        # Snapshot, build and cleanup plus three pairs of 9 wheel and 8 source stages.
        self.assertEqual(len(log.plan), 54)
        self.assertEqual(
            log.plan[1, "test dependencies"], (8, " [job 1/6 | stage 6/9]")
        )
        self.assertEqual(log.plan[6, "pytest"], (52, " [job 6/6 | stage 7/8]"))
        self.assertEqual(log.plan[0, "workspace cleanup"][0], 54)

    def test_progress_after_failure(self):
        log = self.report
        row = {"profile": "runtime"}
        log.set_plan([row], ["source"])
        with self.assertRaises(ValueError):
            with log.job("source", row, "source"):
                try:
                    with log.stage("create environment"):
                        raise ValueError("failed")
                finally:
                    with log.stage("environment cleanup"):
                        pass
        text = (log.path / "source/run.log").read_text()
        self.assertIn(
            "[step 6/7] [job 1/1 | stage 5/5] Starting environment cleanup", text
        )
        self.assertEqual(self.read()["jobs"][0]["status"], "failed")

    def test_blocked_job_progress(self):
        log = self.report
        row = {"profile": "basic"}
        log.set_plan([row], ["wheel", "source"], reuse=True)
        self.assertEqual(log.plan[0, "wheel reuse"][0], 2)
        log.data["jobs"].append({"status": "blocked"})
        with log.job("source", row, "source"):
            with log.stage("create environment"):
                pass
        self.assertEqual(self.read()["jobs"][1]["stages"][0]["step"], 12)
