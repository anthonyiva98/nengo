"""Offline matrix and runner orchestration regression checks."""

import ast
import io
import json
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import matrix
import run as runner


class DistributionTests(unittest.TestCase):
    def test_ci_exclusion(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        wheel = root / "project.whl"
        for source_ci, wheel_ci in [(False, False), (True, False), (False, True)]:
            with self.subTest(source_ci=source_ci, wheel_ci=wheel_ci):
                with tarfile.open(root / "project.tar.gz", "w:gz") as archive:
                    archive.addfile(tarfile.TarInfo("project/nengo/__init__.py"))
                    if source_ci:
                        archive.addfile(tarfile.TarInfo("project/ci/run.py"))
                with zipfile.ZipFile(wheel, "w") as archive:
                    archive.writestr("nengo/__init__.py", "")
                    if wheel_ci:
                        archive.writestr("ci/nested/test.py", "")
                if source_ci or wheel_ci:
                    with self.assertRaisesRegex(ValueError, "contains CI files"):
                        runner.check_dist(root)
                else:
                    self.assertEqual(runner.check_dist(root), wheel)


class MatrixTests(unittest.TestCase):
    def setUp(self):
        self.data = matrix.load()

    def test_shared_tool_overrides(self):
        raw = (matrix.CI / "matrix.toml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "matrix.toml"
            path.write_text(
                raw.replace(
                    "[reference_tools]", '[reference_tools]\nunknown = "1.0.0"'
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "reference tool"):
                matrix.load(path)
        self.assertEqual(
            self.data["python"]["3.13"]["pytest"],
            self.data["reference_tools"]["pytest"],
        )
        self.assertEqual(self.data["python"]["3.8"]["pytest"], "8.3.5")

    def test_discovery(self):
        latest = matrix.plan(self.data, "smoke", "latest")
        reference = matrix.plan(self.data, "smoke")
        for discovery, base in zip(latest, reference, strict=True):
            self.assertEqual(discovery["pins"], {})
            self.assertNotEqual(discovery["job"], base["job"])
            self.assertEqual(discovery["python"], base["python"])
            self.assertEqual(discovery["os"], base["os"])
            self.assertTrue({"numpy", *matrix.TOOLS} <= base["pins"].keys())

    def test_boundary_below_floor(self):
        raw = (matrix.CI / "matrix.toml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "matrix.toml"
            path.write_text(
                raw.replace('numpy = "min_numpy"', 'numpy = "0.0.1"', 1),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "below NumPy floor"):
                matrix.load(path)

    def test_counts(self):
        for name, count in [("quick", 10), ("extended", 24), ("all", 30)]:
            self.assertEqual(len(matrix.plan(self.data, name)), count)

    def test_workflow_coverage(self):
        jobs = {}
        for name in matrix.WORKFLOWS:
            rows = matrix.plan(self.data, name)
            labels = {
                (
                    r["os"],
                    r["python"],
                    r["profile"],
                    r["pins"].get("numpy"),
                    r["policy"],
                )
                for r in rows
            }
            self.assertEqual(len(labels), len(rows))
            jobs[name] = {r["job"] for r in rows}
            self.assertEqual(len(jobs[name]), len(rows))
            self.assertEqual({r["os"] for r in rows}, {"linux", "windows"})
        self.assertLess(jobs["pr"], jobs["health"])
        self.assertLess(jobs["health"], jobs["release"])
        self.assertLess(jobs["dependencies"], jobs["release"])
        self.assertEqual(
            len(jobs["dependencies"] & jobs["health"]), len(self.data["boundary"])
        )
        for strategy in ("numpy-floor", "latest"):
            for row in matrix.plan(self.data, "quick", strategy):
                if row["os"] != "macos":
                    self.assertIn(row["job"], jobs["dependencies"])

    def test_discovery_keeps_latest_unconstrained(self):
        rows = matrix.plan(self.data, "dependencies")
        extras = [r for r in rows if r["policy"] == "latest-extras"]
        self.assertEqual(sorted(r["profile"] for r in extras), ["basic", "full"])
        for row in rows:
            pins = row["pins"]
            if row["policy"] == "latest":
                self.assertNotIn("pytest", pins)
                self.assertNotIn("numpy", pins)
            elif row["policy"] in ("numpy-floor", "latest-extras"):
                ref = self.data["python"][row["python"]]
                self.assertEqual(pins["pytest"], ref["pytest"])
                if row["policy"] == "numpy-floor":
                    self.assertEqual(pins["numpy"], ref["min_numpy"])
                else:
                    self.assertEqual(pins, {"pytest": ref["pytest"]})

    def test_quick_coverage(self):
        rows = matrix.plan(self.data, "quick")
        expected = {
            (platform, py, "full")
            for platform in self.data["platforms"]
            for py in self.data["quick"]
        }
        expected.add(("linux", self.data["reference"], "basic"))
        actual = {(r["os"], r["python"], r["profile"]) for r in rows}
        self.assertEqual(actual, expected)
        self.assertEqual(len({r["job"] for r in rows}), len(rows))

    def test_platform_selection(self):
        # Separate hosted runs must partition the plan without changing target IDs.
        for selection in ("smoke", "quick"):
            rows = matrix.plan(self.data, selection)
            for systems in (("linux", "windows"), ("macos",), ("linux",), ()):
                argv = ["matrix.py", "--selection", selection, "--format", "json"]
                for system in systems:
                    argv.extend(["--os", system])
                output = io.StringIO()
                with patch.object(sys, "argv", argv), patch("sys.stdout", output):
                    matrix.main()
                expected = [r for r in rows if not systems or r["os"] in systems]
                self.assertEqual(json.loads(output.getvalue())["include"], expected)

    def test_smoke(self):
        for py in self.data["python"]:
            self.data["reference"] = py
            rows = matrix.plan(self.data, "smoke")
            self.assertEqual([r["os"] for r in rows], self.data["platforms"])
            for row in rows:
                self.assertEqual((row["python"], row["profile"]), (py, "full"))
                self.assertIn(row, matrix.plan(self.data, "all"))

    def test_smoke_host_filter(self):
        for platform, system in [
            ("win32", "windows"),
            ("darwin", "macos"),
            ("linux", "linux"),
        ]:
            with patch.object(sys, "platform", platform), patch.object(
                sys, "argv", ["run.py", "--selection", "smoke", "--dry-run"]
            ), patch("sys.stdout", new_callable=io.StringIO) as output:
                runner.main()
                self.assertEqual(ast.literal_eval(output.getvalue())["os"], system)

    def test_job_roundtrip(self):
        # Every ID emitted for a hosted job must resolve to that same row locally.
        for strategy in matrix.STRATEGIES:
            selections = ("smoke", "quick", "extended", "all")
            if strategy == "reference":
                selections += matrix.WORKFLOWS
            for selection in selections:
                for row in matrix.plan(self.data, selection, strategy):
                    platform = {
                        "windows": "win32",
                        "macos": "darwin",
                        "linux": "linux",
                    }[row["os"]]
                    argv = [
                        "run.py",
                        "--selection",
                        selection,
                        "--job",
                        row["job"],
                        "--versions",
                        strategy,
                        "--dry-run",
                    ]
                    with patch.object(sys, "platform", platform), patch.object(
                        sys, "argv", argv
                    ), patch("sys.stdout", new_callable=io.StringIO) as output:
                        runner.main()
                        self.assertEqual(ast.literal_eval(output.getvalue()), row)

    def test_invalid_job(self):
        jobs = matrix.plan(self.data, "all")
        windows = next(r["job"] for r in jobs if r["os"] == "windows")
        linux = jobs[0]["job"]
        for job, options, message in [
            ("unknown", [], "Unknown job"),
            (windows, [], "requires windows"),
            (linux, ["--versions", "latest"], "Unknown job"),
            (linux, ["--profile", "basic"], "individual target"),
            (jobs[-1]["job"], ["--selection", "quick"], "Unknown job"),
        ]:
            with patch.object(sys, "platform", "linux"), patch.object(
                sys, "argv", ["run.py", "--job", job, "--dry-run", *options]
            ), patch("sys.stderr", new_callable=io.StringIO) as err:
                with self.assertRaises(SystemExit) as caught:
                    runner.main()
                self.assertEqual(caught.exception.code, 2)
                self.assertIn(message, err.getvalue())

    def test_snapshot_returns_canonical_path(self):
        # Exercise an alternate spelling without requiring Windows short names.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "setup.py").touch()
            (root / "alias").mkdir()
            with patch.object(runner, "ROOT", root), patch.object(
                subprocess, "check_output", return_value=b"setup.py\0"
            ):
                tree = runner.snapshot(root / "alias" / "..")
            self.assertEqual(tree, root.resolve() / "checkout")
            self.assertTrue((tree / "setup.py").is_file())

    def test_interpreter(self):
        version = "%d.%d" % sys.version_info[:2]
        self.assertTrue(runner.interpreter(sys.executable, version)["executable"])
        with self.assertRaisesRegex(ValueError, "Expected Python"):
            runner.interpreter(sys.executable, "0.0")

    def test_legacy(self):
        for row in matrix.plan(self.data, "experimental"):
            self.assertTrue(row["blocked"])
            self.assertEqual(row["profile"], "runtime")
            self.assertEqual(set(row["pins"]), {"numpy"})
            with self.assertRaises(ValueError):
                matrix.target(self.data, row["python"], "linux", "full")

    def test_basic(self):
        pins = matrix.target(self.data, "3.13", "windows", "basic")["pins"]
        self.assertEqual(set(pins), {"pytest", "matplotlib", "numpy"})
        self.assertEqual(pins["numpy"], "2.2.6")

    def test_strategies(self):
        target = (self.data, "3.13", "linux", "runtime")
        self.assertEqual(matrix.target(*target, "latest")["pins"], {})
        self.assertEqual(
            matrix.target(*target, "numpy-floor")["pins"], {"numpy": "2.1.0"}
        )
        latest = matrix.plan(self.data, "extended", "latest")
        self.assertTrue(any(r["pins"].get("numpy") == "2.5.5" for r in latest))

    def test_windows_only(self):
        for system in matrix.SYSTEMS:
            for profile in matrix.PROFILES:
                pins = matrix.target(self.data, "3.8", system, profile)["pins"]
                self.assertEqual(
                    "pywinpty" in pins, (system, profile) == ("windows", "full")
                )

    def test_conflict(self):
        rule = self.data["constraint"][0]
        self.data["constraint"].append(dict(rule, version="2.0.14"))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            matrix.plan(self.data, "quick")

    def test_duplicate(self):
        self.data["boundary"].append(self.data["boundary"][0])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            matrix.plan(self.data, "extended")

    def test_readme(self):
        matrix.docs(self.data, False)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "README.md"
            old = (
                b"manual\r\n<!-- matrix:start -->\r\nold\r\n<!-- matrix:end -->\r\nkeep"
            )
            path.write_bytes(old)
            with self.assertRaisesRegex(ValueError, "Stale"):
                matrix.docs(self.data, False, path)
            self.assertEqual(path.read_bytes(), old)
            matrix.docs(self.data, True, path)
            current = path.read_bytes()
            self.assertTrue(current.startswith(b"manual\r\n"))
            self.assertTrue(current.endswith(b"\r\nkeep"))
            self.assertNotIn(b"\n", current.replace(b"\r\n", b""))
            matrix.docs(self.data, False, path)
            matrix.docs(self.data, True, path)
            self.assertEqual(current, path.read_bytes())

    @patch("sys.stdout", new_callable=io.StringIO)
    @patch("sys.stderr", new_callable=io.StringIO)
    def test_build_once_and_continue(self, stderr, stdout):
        rows = matrix.plan(self.data, "quick")[:2]
        args = SimpleNamespace(
            versions="reference",
            selection="quick",
            constraints=None,
            pytest_args=[],
            install="both",
            wheel=None,
            sha256=None,
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            runner, "snapshot"
        ), patch.object(runner, "build") as build, patch.object(
            runner, "validate"
        ) as validate:
            wheel = Path(tmp) / "fake.whl"
            wheel.write_bytes(b"test")
            build.return_value = wheel
            validate.side_effect = [
                subprocess.CalledProcessError(1, "test"),
                None,
                None,
                None,
            ]
            with self.assertRaises(SystemExit) as caught:
                runner.execute(
                    Path(tmp), rows, args, runner.Report(Path(tmp), runner.ROOT)
                )
            self.assertEqual(caught.exception.code, 1)
            self.assertIn("Failed modes", stderr.getvalue())
            self.assertIn("source", stdout.getvalue())
            build.assert_called_once()
            self.assertEqual(
                [call.args[2] for call in validate.call_args_list],
                ["wheel", "source"] * 2,
            )

    @patch("sys.stdout", new_callable=io.StringIO)
    @patch("sys.stderr", new_callable=io.StringIO)
    def test_hash_mismatch(self, stderr, stdout):
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            runner, "snapshot"
        ), patch.object(runner, "validate") as validate:
            root = Path(tmp)
            path = root / "artifacts" / "fake.whl"
            path.parent.mkdir()
            path.write_bytes(b"wrong")
            args = SimpleNamespace(
                versions="reference",
                selection="quick",
                constraints=None,
                pytest_args=[],
                install="both",
                wheel=path,
                sha256="0" * 64,
            )
            with self.assertRaises(SystemExit):
                runner.execute(
                    root,
                    matrix.plan(self.data, "quick")[:1],
                    args,
                    runner.Report(root, runner.ROOT),
                )
            validate.assert_called_once()
            self.assertIn("SHA256 mismatch", stderr.getvalue())
            self.assertIn("source", stdout.getvalue())
            self.assertEqual(validate.call_args.args[2], "source")

    def test_wheel_collection_root_and_isolation(self):
        # Infrastructure checks use only the standard library.
        pytest = SimpleNamespace(hookimpl=lambda **kwargs: lambda hook: hook)
        with patch.dict(sys.modules, pytest=pytest):
            options = runpy.run_path(str(matrix.CI / "observe.py"))["wheel_options"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            checkout = root / "checkout"
            checkout.mkdir()
            (checkout / "conftest.py").write_text("marker = 123")
            env = root / "venv"
            site = env / "site-packages"
            package = SimpleNamespace(origin=str(site / "nengo" / "__init__.py"))
            before = sys.path.copy()
            with patch.object(sys, "prefix", str(env)), patch(
                "importlib.util.find_spec", return_value=package
            ):
                args, plugin = options(checkout)
                self.assertEqual(plugin.marker, 123)
                self.assertEqual(sys.path, before)
                self.assertEqual(args[:2], ["--rootdir", str(site)])
                self.assertEqual(
                    args[2:],
                    [
                        "--ignore",
                        str(site / "nengo/tests/test_setup.py"),
                        "--ignore",
                        str(site / "nengo/tests/test_examples.py"),
                    ],
                )
                # Simulate two spellings of the same location without requiring
                # Windows short names or permission to create symbolic links.
                alias = root / "alias"
                package.origin = str(alias / "nengo/__init__.py")
                with patch.object(
                    Path,
                    "resolve",
                    autospec=True,
                    side_effect=lambda path: (
                        site / "nengo" if path.parent == alias else path
                    ),
                ):
                    args, _ = options(checkout)
                self.assertEqual(args[1], str(alias))
                self.assertEqual(args[3], str(alias / "nengo/tests/test_setup.py"))
                package.origin = str(checkout / "nengo/__init__.py")
                with self.assertRaisesRegex(RuntimeError, "isolated wheel"):
                    options(checkout)
