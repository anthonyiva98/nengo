"""Offline coverage of complete, failed and partially uploaded runs."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import aggregate
import check_evidence


class AggregateTests(unittest.TestCase):
    def test_version_tables(self):
        source = dict(
            status="failed", failures=["both", "only|source"], pins=["numpy==1"]
        )
        wheel = dict(status="failed", failures=["both"], pins=["numpy==1"])
        pair = dict(source=source, wheel=wheel)
        targets = {
            "linux-py3.13-full-a": pair,
            "windows-py3.13-full-a": pair,
            "linux-py3.8-basic-b": dict(
                source=source, wheel=dict(wheel, pins=["numpy==2"])
            ),
        }
        md = "\n".join(aggregate.version_tables(dict(targets=targets)))
        self.assertLess(md.index("Python 3.8"), md.index("Python 3.13"))
        self.assertEqual(md.count("| OS |"), 2)
        self.assertIn("| `both` | X | X | X | X |", md)
        self.assertIn("| `only&#124;source` | X | - | X | - |", md)
        self.assertIn("source: numpy==1 - wheel: numpy==2", md)

    def test_collapsed_failures(self):
        def pair(path):
            return dict(
                source=dict(status="failed", failures=[path, "case[2]"]),
                wheel=dict(status="failed", failures=["case[2]"]),
            )

        targets = {
            "linux-py3.15-full-a": pair("test[a/b]"),
            "windows-py3.15-full-a": pair(r"test[a\\b]"),
        }
        md = "\n".join(aggregate.version_tables(dict(targets=targets)))
        self.assertIn("<details><summary>Failed tests (2)", md)
        self.assertIn("| `test[a/b]` | X | - | X | - |", md)
        self.assertEqual(md.count("| 1 | 1 | 0 |"), 2)
        del targets["linux-py3.15-full-a"]["wheel"]
        md = "\n".join(aggregate.version_tables(dict(targets=targets)))
        self.assertIn("| - | - | - |", md)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = dict(job="target-1", profile="full")
        self.plan = [self.target]

    def write(self, mode, status="passed", name="example", parent=None):
        folder = self.root / (parent or mode)
        job = folder / "job"
        job.mkdir(parents=True)
        failure = status == "failed"
        case = "<failure/>" if failure else ""
        (job / "pytest.xml").write_text(
            f'<testsuite><testcase classname="suite" name="{name}">{case}</testcase></testsuite>'
        )
        record = dict(
            label="job",
            target=self.target,
            mode=mode,
            seconds=2,
            status=status,
            stages=[dict(name="simulation", status="passed")],
            pytest=dict(tests=1, failures=int(failure), errors=0, skipped=0),
            reproduce="python ci/run.py --install " + mode,
        )
        if failure:
            record["failed_stage"] = "pytest"
        data = dict(
            install=mode,
            targets=self.plan,
            revision="abcdef",
            status=status,
            wheel_sha256="abc",
            jobs=[record],
        )
        (folder / "summary.json").write_text(json.dumps(data))
        return job

    def test_observations_compare_without_gating(self):
        for mode, seed in [("source", 1), ("wheel", 2)]:
            job = self.write(mode)
            case = dict(
                key="tests/a.py::test_x[1]",
                seed=seed,
                rng="same",
                rc=mode,
                phases={"call": ["passed", seed]},
            )
            data = dict(cases={mode: case}, environment={"plugins": [mode]})
            (job / "observations.json").write_text(json.dumps(data))
            (job / "dependencies.txt").write_text("common==1\nextra==%s\n" % seed)
        report = aggregate.collect(self.root)
        self.assertEqual(report["status"], "passed")
        diff = report["parity"]["target-1"]
        self.assertEqual(diff["matched"], 1)
        self.assertEqual(diff["seed"]["different"], [case["key"]])
        self.assertEqual(diff["rc"]["different"], [case["key"]])
        self.assertEqual(diff["rng"]["different"], [])
        self.assertEqual(diff["seconds"][case["key"]], [1, 2])
        self.assertEqual(diff["dependencies"], ["extra==1", "extra==2"])
        self.assertIn("plugins", diff["environment"])

    def test_disjoint_tests_are_not_parity(self):
        for mode in ("source", "wheel"):
            folder = self.write(mode)
            data = dict(cases={mode: dict(key=mode, phases={})}, environment={})
            (folder / "observations.json").write_text(json.dumps(data))
        report = aggregate.collect(self.root)
        self.assertIn("no shared test IDs", report["errors"][0])
        self.assertEqual(report["parity"]["target-1"]["status"], "no matching tests")

    def test_partial_observations(self):
        a, b = [self.write(m) / "observations.json" for m in ("source", "wheel")]
        self.assertEqual(aggregate.collect(self.root)["parity"], {})
        a.write_text("{")
        self.assertEqual(
            aggregate.collect(self.root)["parity"]["target-1"]["status"], "unpaired"
        )
        b.write_text("{}")
        report = aggregate.collect(self.root)
        self.assertEqual(report["status"], "passed")
        self.assertIn("unreadable", report["parity"]["target-1"]["status"])

    def test_one_local_run_both_modes(self):
        for mode in aggregate.MODES:
            self.write(mode)
        records = []
        for mode in aggregate.MODES:
            path = self.root / mode / "summary.json"
            run = json.loads(path.read_text())
            path.unlink()
            (path.parent / "job").rename(self.root / ("job-" + mode))
            records.append(dict(run["jobs"][0], label="job-" + mode))
        (self.root / "summary.json").write_text(
            json.dumps(dict(run, jobs=records, install="both"))
        )
        result = aggregate.collect(self.root)
        self.assertEqual(result["pytest"]["tests"], 2)
        self.assertEqual(result["simulations"], 2)
        self.assertEqual(result["status"], "passed")

    def test_runtime_only(self):
        self.target["profile"] = "runtime"
        folder = self.write("source")
        (folder / "pytest.xml").unlink()
        path = folder.parent / "summary.json"
        data = json.loads(path.read_text())
        del data["jobs"][0]["pytest"]
        path.write_text(json.dumps(data))
        self.assertEqual(aggregate.collect(self.root)["status"], "passed")

    def test_pass_requires_matching_cases(self):
        folder = self.write("source")
        self.write("wheel")
        xml = folder / "pytest.xml"
        for marker in ("failure", "error", "skipped"):
            with self.subTest(marker=marker):
                xml.write_text(
                    f'<testsuite><testcase name="example"><{marker}/></testcase></testsuite>'
                )
                report = aggregate.collect(self.root)
                self.assertEqual(report["status"], "incomplete")
                self.assertEqual(report["passed"], 1)
                self.assertEqual(aggregate.exit_code(report, True), 1)
                self.assertIn("pytest evidence", report["errors"][0])

    def test_empty_suite_cannot_pass(self):
        folder = self.write("source")
        path = folder.parent / "summary.json"
        data = json.loads(path.read_text())
        data["jobs"][0]["pytest"]["tests"] = 0
        path.write_text(json.dumps(data))
        (folder / "pytest.xml").write_text("<testsuite/>")
        self.assertEqual(aggregate.collect(self.root)["passed"], 0)
        (folder / "pytest.xml").unlink()
        self.assertEqual(aggregate.collect(self.root)["passed"], 0)

    def test_consistent_skips_are_valid(self):
        folder = self.write("source")
        path = folder.parent / "summary.json"
        data = json.loads(path.read_text())
        data["jobs"][0]["pytest"].update(tests=2, skipped=1)
        path.write_text(json.dumps(data))
        (folder / "pytest.xml").write_text(
            '<testsuite><testcase name="one"/><testcase name="two"><skipped/></testcase></testsuite>'
        )
        self.assertEqual(aggregate.collect(self.root)["status"], "passed")

    def test_missing_simulation_does_not_count_as_pass(self):
        path = self.write("source").parent / "summary.json"
        data = json.loads(path.read_text())
        data["jobs"][0]["stages"] = []
        path.write_text(json.dumps(data))
        result = aggregate.collect(self.root)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["passed"], 0)

    def test_summary_limits_repeated_failures(self):
        for mode in aggregate.MODES:
            self.write(mode, status="failed")
        report = aggregate.collect(self.root)
        for job in report["targets"]["target-1"].values():
            job.pop("case_problems", None)
            job["failures"] = [f"case{i}" for i in range(7)]
        with patch.object(aggregate, "SUMMARY_GROUPS", 5):
            md = aggregate.render(report, compact=True)
        self.assertIn("Showing 5 of 7", md)
        self.assertIn("| `case0` | 2 |", md)
        self.assertNotIn("`case6`", md)
        self.assertIn("`case6`", aggregate.render(report))
        self.assertEqual(md.count("<details>"), md.count("</details>"))

    def test_runtime_dimensions(self):
        key = "linux-py3.10-full-np1.0-reference"
        job = dict(
            python="3.10.22",
            numpy="2.2.6",
            policy="reference",
            status="passed",
            stages={"pytest": 1.0},
        )
        report = {"targets": {key: {"source": job}}}
        row = "| Linux | 3.10.22 | Full | 2.2.6 | reference | source |"
        self.assertIn(row, aggregate.runtime_details(report)[4])
        lines = []
        _, timings = aggregate.installation_details(report, lines)
        self.assertIn(row, lines[0])
        self.assertIn(row, timings[0])
        self.assertEqual(
            aggregate.runtime_columns(key, "wheel", {}),
            ["Linux", "3.10", "Full", "-", "-", "wheel"],
        )
        self.assertEqual(aggregate.runtime_columns("custom", "wheel", {})[0], "custom")

    def test_workflow_summaries(self):
        self.write("source", status="failed")
        self.write("wheel")
        report = aggregate.collect(self.root)
        technical = aggregate.render(report)
        for selection, name in aggregate.WORKFLOW_NAMES.items():
            data = dict(report, selection=selection)
            md = aggregate.render(data, compact=True)
            self.assertIn(name, md)
            self.assertIn("| Section | Result | Notes |", md)
            self.assertIn("| **pytest** | **FAIL** |", md)
            self.assertEqual("**Basic** runs pytest" in md, selection == "health")
            for text in (md, technical):
                self.assertIn("| Failure occurrences | Affected installations |", text)
                self.assertIn("Each installation counts once per group.", text)
            common = [
                "Results at a glance",
                "### Compatibility overview",
                "Where tests failed",
                "Run details",
                "Test plan and CI checks",
                "Runtime results and execution times",
                "Reproduce affected checks",
            ]
            positions = [md.index(title) for title in common]
            self.assertEqual(positions, sorted(positions))
            self.assertEqual("Release readiness" in md, selection == "release")
            self.assertEqual("by test profile" in md, selection == "health")
            self.assertEqual("by installation method" in md, selection == "pr")
            self.assertEqual(
                "Affected installations by policy" in md, selection == "dependencies"
            )
            self.assertEqual("No PR base comparison" in md, selection == "pr")
            self.assertEqual(
                "Dependency policies" in md, selection in ("dependencies", "release")
            )
            self.assertEqual(
                "Paired environments" in md, selection in ("health", "release")
            )
            self.assertEqual("published release" in md, selection == "release")
            self.assertEqual(technical, aggregate.render(data))
            self.assertEqual(md.count("<details>"), md.count("</details>"))

    def test_planned_profiles_and_missing_results(self):
        jobs = {
            "linux-py3.8-runtime-a": {"source": dict(status="passed")},
            "windows-py3.13-full-b": {"wheel": dict(status="missing")},
        }
        scope, count = aggregate.planned_scope(dict(targets=jobs))
        self.assertEqual(count, 1)
        self.assertIn("- Windows - Python 3.13", scope)
        self.assertIn("- NumPy only - 1 installation", scope)
        report = dict(expected=2, upstream={}, simulations=1, pytest={}, targets=jobs)
        entries = [job for pair in jobs.values() for job in pair.values()]
        lines = aggregate.component_summary(report, entries, count)
        self.assertIn(("pytest reports received", "0 / 1"), lines)

    def test_sixth_group_has_debug_example(self):
        self.write("source", status="failed")
        report = aggregate.collect(self.root)
        job = report["targets"].pop("target-1")["source"]
        report["targets"]["linux-py3.8-full-a"] = {"source": job}
        job["case_problems"] = [
            dict(
                test=f"demo.test_{i}",
                kind="failure",
                message="ValueError: bad",
                traceback=f"demo/model.py:{i}: in test",
            )
            for i in range(1, 7)
        ]
        for selection in aggregate.WORKFLOW_NAMES:
            report.update(selection=selection, ref="triage/example")
            md = aggregate.render(report, compact=True)
            self.assertIn("Ref `triage/example`", md)
            self.assertIn("Showing 6 of 6", md)
            self.assertIn("Debug example - demo/model.py:6", md)
            self.assertIn("Linux source - Python 3.8", md)
            self.assertIn("demo.test_6", md)

    def test_dependency_stages(self):
        jobs = [
            dict(status="failed", policy="latest", stage="pytest without test results"),
            dict(status="failed", policy="latest", stage="pytest"),
            dict(status="missing"),
            dict(status="passed", policy="latest"),
        ]
        targets = {str(i): {"source": job} for i, job in enumerate(jobs)}
        lines = aggregate.coverage_summary(dict(targets=targets), "dependencies")
        self.assertIn("| latest | 3 | 1 | 2 | 0 |", lines)
        self.assertIn("| Unknown | 1 | 0 | 0 | 1 |", lines)

    def test_dependency_distribution_counts_each_installation_once(self):
        targets = {
            "a": {"source": dict(policy="latest"), "wheel": dict(policy="reference")}
        }
        records = {("a", "source"): [{}, {}]}
        groups = [(("demo.py:1", "failure", "ValueError", True), records)]
        report = dict(selection="dependencies", targets=targets)
        lines = aggregate.dependency_distribution(report, groups)
        self.assertIn("| `demo.py:1` (ValueError) | 1 | - |", lines)

    def test_execution_totals_exclude_errors_and_skips(self):
        counts = dict(tests=12, skipped=3, failures=2, errors=1)
        report = dict(pytest=counts, upstream={})
        lines = aggregate.results_overview(report, [], [], None)
        self.assertIn("| 12 | 6 | 2 | 1 | 3 |", lines)

    def test_missing_suites_are_not_reported_as_test_failures(self):
        jobs = [dict(pytest=dict(tests=1, failures=1)), dict(status="missing")]
        report = dict(pytest=dict(tests=1, failures=1), upstream={})
        lines = aggregate.results_overview(report, [], jobs, 2)
        md = "\n".join(lines)
        self.assertIn("1 of 2 suites returned results", md)
        self.assertIn("**1** reported failures or errors", md)

    def test_overview_distinguishes_missing_and_failed_checks(self):
        report = dict(expected=2, simulations=1, pytest={}, upstream={})
        passing = dict(status="passed", simulation="passed", pytest=dict(tests=1))
        missing = dict(status="missing")
        jobs = [passing, missing]
        md = "\n".join(aggregate.results_overview(report, [], jobs, 2))
        self.assertIn("| **NumPy-only smoke test** | **INCOMPLETE** |", md)
        self.assertIn("| **pytest** | **INCOMPLETE** |", md)
        missing.update(stage="simulation", status="failed", simulation="failed")
        md = "\n".join(aggregate.results_overview(report, [], jobs, 2))
        self.assertIn("| **NumPy-only smoke test** | **FAIL** |", md)
        self.assertIn("| **pytest** | **INCOMPLETE** |", md)
        missing.update(stage="pytest without test results", simulation="passed")
        report["simulations"] = 2
        md = "\n".join(aggregate.results_overview(report, [], jobs, 2))
        self.assertIn("| **NumPy-only smoke test** | **PASS** |", md)
        self.assertIn("| **pytest** | **FAIL** |", md)
        self.assertIn("before producing results", md)

    def test_overview_runtime_only(self):
        report = dict(expected=1, simulations=1, pytest={}, upstream={})
        md = "\n".join(aggregate.results_overview(report, [], [], 0))
        self.assertIn("1 / 1 passed", md)
        self.assertNotIn("**pytest**", md)

    def test_static_failure_does_not_fail_pytest(self):
        report = dict(upstream=dict(static="failure"), pytest={})
        jobs = [dict(status="passed", pytest=dict(tests=1))]
        md = "\n".join(aggregate.results_overview(report, [], jobs, 1))
        self.assertIn("| **Static checks** | **FAIL** |", md)
        self.assertIn("| **pytest** | **PASS** |", md)

    def test_pass_summary(self):
        self.write("source")
        report = aggregate.collect(self.root)
        md = aggregate.render(report, compact=True)
        self.assertIn("Commit `abcdef`", md)
        self.assertIn("Runtime results and execution times", md)
        self.assertIn("<summary>Reproduce checks", md)
        self.assertNotIn("Most frequent", md)
        self.assertIn("| PASS | - |", md)

    def test_compatibility_overview(self):
        passed = dict(status="passed")
        targets = {
            "linux-py3.13-basic-a": dict(source=passed, wheel=passed),
            "linux-py3.13-full-b": dict(
                source=dict(status="failed"), wheel=dict(status="blocked")
            ),
            "linux-py3.13-full-c": dict(source=dict(status="missing")),
            "windows-py3.8-full-d": dict(source=passed, wheel=passed),
        }
        md = "\n".join(aggregate.overview(dict(targets=targets)))
        self.assertIn("| 3.8 | - | - | PASS | PASS |", md)
        self.assertIn("| 3.13 | INCOMPLETE | INCOMPLETE | - | - |", md)
        del targets["linux-py3.13-full-c"]
        md = "\n".join(aggregate.overview(dict(targets=targets)))
        self.assertIn("| 3.13 | **PARTIAL** | INCOMPLETE | - | - |", md)
        self.assertEqual(aggregate.compatibility_status({"failed"}), "**FAIL**")
        self.assertLess(md.index("3.8"), md.index("3.13"))
        self.assertNotIn("macOS", md)
        del targets["windows-py3.8-full-d"]
        self.assertNotIn(
            "Windows", "\n".join(aggregate.overview(dict(targets=targets)))
        )

    def test_evidence_paths(self):
        for name in ("source", "wheel", "static"):
            path = self.root / ("reports-" + name) / name / "status.json"
            path.parent.mkdir(parents=True)
            path.write_text("{}")
        files = check_evidence.inventory(self.root)
        self.assertEqual(
            set(files),
            {"source/status.json", "wheel/status.json", "static/status.json"},
        )
        self.assertEqual(files["static/status.json"]["bytes"], 2)
        self.assertEqual(len(files["static/status.json"]["sha256"]), 64)

    def test_evidence_collisions(self):
        with self.assertRaisesRegex(ValueError, "No evidence"):
            check_evidence.inventory(self.root)
        for name in ("a", "b"):
            (self.root / name).mkdir()
            (self.root / name / "run.log").write_text(name)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            check_evidence.inventory(self.root)

    def test_case_evidence(self):
        path = self.write("source", status="failed") / "pytest.xml"
        path.write_text(
            '<testsuite><testcase classname="suite" name="same">'
            '<failure message="wrong result">first trace</failure>'
            "<system-out>captured output</system-out></testcase>"
            '<testcase classname="suite" name="same">'
            '<error message="fixture failed">second trace</error></testcase></testsuite>'
        )
        report = aggregate.collect(self.root)
        items = report["targets"]["target-1"]["source"]["case_problems"]
        self.assertEqual([item["kind"] for item in items], ["failure", "error"])
        self.assertEqual(items[1]["traceback"], "second trace")
        technical = aggregate.render(report)
        self.assertIn("first trace", technical)
        self.assertIn("fixture failed", technical)
        self.assertNotIn("captured output", technical)
        summary = aggregate.render(report, compact=True)
        self.assertIn("first trace", summary)
        self.assertNotIn("captured output", summary)

    def test_failure_keys(self):
        item = dict(
            test="demo.tests.test_one",
            kind="failure",
            message="ValueError: invalid",
            traceback="demo/core.py:72: in step",
        )
        key = aggregate.failure_key(item)
        self.assertEqual(key[0], "demo/core.py:72")
        other = dict(
            item,
            test="demo.tests.test_two",
            traceback=r"wheel\Lib\site-packages\demo\core.py:72: in step",
        )
        self.assertEqual(key, aggregate.failure_key(other))
        for change in [
            dict(message="TypeError: invalid"),
            dict(traceback="demo/core.py:73: in step"),
            dict(kind="error"),
            dict(traceback="elsewhere/core.py:72: in step"),
        ]:
            self.assertNotEqual(key, aggregate.failure_key(dict(item, **change)))
        self.assertNotEqual(
            aggregate.failure_key(dict(item, traceback="")),
            aggregate.failure_key(dict(other, traceback="")),
        )

    def test_group_retains_all_occurrences(self):
        for mode in aggregate.MODES:
            self.write(mode, status="failed")
        report = aggregate.collect(self.root)
        for mode, job in report["targets"]["target-1"].items():
            job["case_problems"] = [
                dict(
                    test="demo.test_case",
                    kind="failure",
                    message="KeyError: missing",
                    traceback=f"demo/model.py:12: in {mode}",
                )
            ] * 2
        md = aggregate.render(report)
        self.assertIn("| `demo/model.py:12` | KeyError | 4 | 2 |", md)
        for mode in aggregate.MODES:
            self.assertEqual(md.count(f"demo/model.py:12: in {mode}"), 2)
            self.assertIn(f"python ci/run.py --install {mode}", md)
        summary = aggregate.render(report, compact=True)
        self.assertNotIn("Test failure groups", summary)
        self.assertEqual(summary.count("<details><summary>Debug example - "), 1)
        self.assertIn("demo.test_case", summary)
        self.assertIn("KeyError: missing", summary)
        self.assertIn("demo/model.py:12: in source", summary)

    def test_case_excerpt(self):
        self.assertNotIn(
            "private-value", aggregate.case_excerpt("token=private-value", 600)
        )
        text = aggregate.case_excerpt("start" + "x" * 800 + "end", 600)
        self.assertLessEqual(len(text), 600)
        self.assertTrue(text.startswith("start"))
        self.assertTrue(text.endswith("end"))

    def test_unconfigured_template_is_not_a_generation_failure(self):
        folder = self.root / "static"
        folder.mkdir()
        (folder / "generation.log").write_text("optional.txt:\n  File not found\n")
        (folder / "static.log").write_text("")
        for outcome in ("success", "failure"):
            status = dict(
                revision="abcdef", generation_and_check=outcome, static_script="success"
            )
            (folder / "status.json").write_text(json.dumps(status))
            data = aggregate.collect(self.root)["static"]
            self.assertEqual(data["generated"], [])
            self.assertEqual(data["generation"], outcome)

    def test_static_evidence(self):
        self.write("source")
        folder = self.root / "reports-static-1" / "static"
        folder.mkdir(parents=True)
        status = dict(
            revision="abcdef", generation_and_check="failure", static_script="failure"
        )
        (folder / "status.json").write_text(json.dumps(status))
        old = aggregate.collect(self.root)
        self.assertEqual(
            old["static"]["missing_logs"], ["generation.log", "static.log"]
        )
        (folder / "generation.log").write_text(
            "a.txt:\n  Content does not match template\nb.txt:\n  File not found\n"
        )
        (folder / "static.log").write_text(
            "$ pylint package\nmodule.py:14:1: C0411: Import order\n"
            "COMMAND 'pylint' FAILED\n$ isort package\nERROR: a.py Imports are incorrectly sorted\n"
            "$ black --check package\nwould reformat b.py\n"
            "1: T1 Title exceeds max length\n$ flake8 ci\nci/foo.py:1:2: F401 unused import\n"
            "$ other\nCOMMAND 'other' FAILED\n"
        )
        report = aggregate.collect(self.root, upstream={"static": "failure"})
        self.assertEqual(
            report["static"]["generated"],
            [{"path": "a.txt", "issue": "Content mismatch"}],
        )
        self.assertEqual(len(report["static"]["findings"]), 5)
        self.assertEqual(report["static"]["missing_logs"], [])
        page = aggregate.render(report, compact=True)
        self.assertIn("gitlint (1)", page)
        self.assertIn("pylint (1) - `module.py:14` (`C0411`)", page)
        self.assertIn("other failed", page)
        self.assertNotIn("Import order", page)
        self.assertIn("Import order", aggregate.render(report))
        self.assertFalse(report["errors"])
        self.assertEqual(aggregate.exit_code(report, True), 0)
        (folder / "status.json").write_text(json.dumps(dict(status, revision="other")))
        self.assertTrue(aggregate.collect(self.root)["errors"])

    def test_pair(self):
        self.write("source")
        self.write("wheel")
        result = aggregate.collect(self.root, self.plan, digest="abc")
        self.assertEqual(
            (result["status"], result["passed"], result["expected"]), ("passed", 2, 2)
        )
        self.assertFalse(result["observations"])

    def test_differences_are_advisory(self):
        for i, mode in enumerate(aggregate.MODES):
            folder = self.write(mode, name=mode)
            (folder / "run.log").write_text(f"1 passed, {12+i} deselected")
            (folder / "dependencies.txt").write_text(f"package=={i}.0")
        result = aggregate.collect(self.root)
        self.assertEqual(len(result["observations"]), 3)
        self.assertEqual(result["status"], "passed")

    def test_missing_and_blocked(self):
        self.write("source")
        for outcome, status in [("success", "missing"), ("skipped", "blocked")]:
            result = aggregate.collect(self.root, self.plan, dict(wheel=outcome))
            self.assertNotEqual(result["status"], "passed")
            self.assertEqual(result["targets"]["target-1"]["wheel"]["status"], status)

    def test_empty(self):
        self.assertNotEqual(aggregate.collect(self.root)["status"], "passed")

    def test_wrong_build_or_revision(self):
        self.write("wheel")
        self.assertTrue(aggregate.collect(self.root, digest="xyz")["errors"])
        self.assertTrue(aggregate.collect(self.root, revision="other")["errors"])

    def test_duplicate(self):
        self.write("source")
        self.write("source", parent="again")
        self.assertNotEqual(aggregate.collect(self.root)["status"], "passed")

    def test_partial_data(self):
        self.write("source")
        (self.root / "summary.json").write_text("{")
        result = aggregate.collect(self.root, self.plan)
        self.assertEqual(result["passed"], 1)
        self.assertIn("Cannot use", aggregate.render(result))

    def test_bad_xml(self):
        (self.write("source") / "pytest.xml").write_text("<")
        self.assertTrue(aggregate.collect(self.root)["errors"])

    def test_hosted_failure_still_publishes(self):
        self.write("source", "failed", name="broken")
        self.write("wheel")
        needs = dict(
            setup=dict(
                result="success",
                outputs=dict(
                    matrix=json.dumps(dict(include=self.plan)),
                    sha256="abc",
                    plan="success",
                    build="success",
                    infrastructure="success",
                ),
            ),
            source=dict(result="failure"),
            wheel=dict(result="success"),
        )
        page = self.root / "page"
        out = self.root / "combined"
        with patch.dict(
            os.environ,
            CI_NEEDS=json.dumps(needs),
            CI_SELECTION="pr",
            GITHUB_SHA="abcdef",
            GITHUB_SERVER_URL="https://github.com",
            GITHUB_REPOSITORY="owner/example",
            GITHUB_RUN_ID="98765",
            GITHUB_RUN_NUMBER="42",
            GITHUB_RUN_ATTEMPT="2",
            GITHUB_STEP_SUMMARY=str(page),
        ), patch.object(
            sys,
            "argv",
            [
                "aggregate",
                "--reports",
                str(self.root),
                "--output",
                str(out),
                "--github",
            ],
        ):
            with patch("builtins.print"):
                self.assertEqual(aggregate.main(), 0)
        text = page.read_text(encoding="utf-8")
        self.assertEqual(text, (out / "summary.md").read_text(encoding="utf-8"))
        download = (out / "technical.md").read_text(encoding="utf-8")
        url = "https://github.com/owner/example/actions/runs/98765"
        for markdown in (text, download):
            self.assertIn(f"[Run #42 - attempt 2]({url})", markdown)
        metadata = json.loads((out / "combined.json").read_text())
        self.assertEqual(metadata["run_url"], url)
        self.assertIn("### Other targets", download)
        self.assertIn("Runtime results and stage times", download)
        self.assertNotIn("<summary>Other targets - environment", text)
        self.assertIn("PR Validation - FAILED", text)
        self.assertIn("<summary>Reproduce affected checks", text)
        self.assertIn("Runtime results and execution times", text)
        self.assertNotIn("<details open", text)
        self.assertIn("suite.broken", text)
        self.assertIn("Suites with failures or errors | 1 / 2", text)
        self.assertIn("NumPy-only smoke test", text)
        self.assertNotIn("Selected stage times", text)
        self.assertNotIn("Report error", text)
        self.assertEqual(aggregate.exit_code(aggregate.collect(self.root), False), 1)
        self.assertEqual(json.loads((out / "combined.json").read_text())["passed"], 1)

    def test_pytest_without_log_or_results(self):
        with tempfile.TemporaryDirectory() as folder:
            job = dict(status="failed", failed_stage="pytest", stages=[], label="job")
            result, _ = aggregate.details(Path(folder), job)
            self.assertEqual(result["stage"], "pytest without test results")

    def test_shared_plugin_error(self):
        for mode in aggregate.MODES:
            folder = self.write(mode, "failed")
            (folder / "pytest.xml").unlink()
            (folder / "dependencies.txt").write_text("pytest==9.1.0\npluggy==1.6.0\n")
            path = folder.parent / "summary.json"
            data = json.loads(path.read_text())
            del data["jobs"][0]["pytest"]
            path.write_text(json.dumps(data))
            (folder / "run.log").write_text(
                'Error while loading plugin "example".\npluggy.PluginValidationError: bad signature\n'
            )
            (folder / "observations.json").write_text(
                '{"cases": {}, "environment": {}}'
            )
        result = aggregate.collect(
            self.root, self.plan, dict(source="failure", wheel="failure")
        )
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(aggregate.exit_code(result, True), 0)
        md = aggregate.render(result)
        self.assertIn("comparison unavailable", md)
        self.assertEqual(md.count("bad signature"), 1)
        for text in (md, aggregate.render(result, compact=True)):
            self.assertIn("pytest without test results", text)
            self.assertIn("NumPy-only smoke test", text)
            self.assertNotIn("pytest plugin loading", text)
        self.assertIn("pytest==9.1.0", md)
        self.assertIn("source + wheel", md)

    def test_missing_artifacts_fail_reporting(self):
        report = aggregate.collect(self.root, self.plan, dict(source="failure"))
        self.assertEqual(aggregate.exit_code(report, True), 1)

    def test_sensitive_exception(self):
        self.assertIsNone(aggregate.diagnostic("ValueError: token=private", "pytest"))

    def test_static_result_is_independent_of_installations(self):
        for mode in aggregate.MODES:
            self.write(mode)
        for status in ("success", "failure"):
            result = aggregate.collect(self.root, self.plan, {"static": status})
            self.assertEqual(result["passed"], 2)
            self.assertEqual(
                result["status"], "passed" if status == "success" else "failed"
            )
            self.assertIn("static", aggregate.render(result).lower())
            self.assertEqual(aggregate.exit_code(result, True), 0)

    def test_failed_infrastructure(self):
        self.write("source")
        self.write("wheel")
        result = aggregate.collect(self.root, self.plan, dict(infrastructure="failure"))
        self.assertNotEqual(result["status"], "passed")
        self.assertEqual(result["passed"], 2)
