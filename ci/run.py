"""Run Nengo compatibility checks locally or in GitHub Actions.

Launch this script with Python 3.11 or newer. Each selected target runs in
its own environment using the requested Python version. Use --dry-run to
inspect the plan before building or installing packages.
"""

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

import matrix
from reporting import Report

CI = Path(__file__).resolve().parent
ROOT = CI.parent


def snapshot(work):
    """Copy current tracked file contents, including edits and staged additions."""
    names = subprocess.check_output(["git", "ls-files", "--cached", "-z"], cwd=ROOT)
    tree = work / "checkout"
    for raw in names.split(b"\0"):
        if not raw:
            continue
        relative = Path(raw.decode("utf-8"))
        source = ROOT / relative
        if source.is_symlink():
            sys.exit("Cannot snapshot symbolic link: " + str(relative))
        if not source.is_file():
            continue
        dest = tree / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, dest)
    if not (tree / "setup.py").is_file():
        sys.exit("Run from a Git checkout of Nengo Core.")
    # Legacy pip compares editable paths as strings when adding extras.
    # Expand Windows short names before either install writes an egg-link.
    return tree.resolve(strict=True)


def environment(report, work, name, launcher):
    """Create an isolated environment and return its Python executable."""
    path = work / name
    report.command(work, *launcher, "-I", "-m", "venv", path)
    return path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def build(report, work, tree):
    """Build both distributions once and return the wheel for validation."""
    # The default build creates the wheel from the sdist to exercise both artifacts.
    python = environment(report, work, "builder", [sys.executable])
    report.command(work, python, "-I", "-m", "pip", "install", "build")
    dist = work / "dist"
    report.command(tree, python, "-I", "-m", "build", "--outdir", dist)
    (wheel,) = dist.glob("*.whl")
    (sdist,) = dist.glob("*.tar.gz")
    print("Built", wheel.name, sdist.name, flush=True)
    return wheel


def interpreter(python, target):
    """Check the Python major and minor version and collect runtime metadata."""
    info = json.loads(
        subprocess.check_output(
            [
                python,
                "-I",
                "-c",
                "import json, platform, sys; print(json.dumps(dict("
                "version=platform.python_version(), executable=sys.executable, "
                "arch=platform.machine(), system=platform.system())))",
            ],
            text=True,
        )
    )
    if info["version"].split(".")[:2] != target.split("."):
        raise ValueError(
            f"Expected Python {target}, got {info['version']} from {python}"
        )
    return info


def reproduce(args, row, mode):
    """Build a shell command for one installation mode on the same OS."""
    command = ["py", "-3.13"] if os.name == "nt" else ["python3.13"]
    command += ["ci/run.py", "--install", mode]
    if args.selection in matrix.WORKFLOWS:
        command += ["--selection", args.selection]
    else:
        command += ["--versions", args.versions]
    if "job" in row:
        command += ["--job", row["job"]]
    else:
        command += ["--python", row["python"], "--profile", row["profile"]]
        if args.numpy:
            command += ["--numpy", args.numpy]
    if args.constraints:
        command += ["--constraints", str(args.constraints)]
    if mode == "wheel" and args.wheel:
        command += ["--wheel", str(args.wheel), "--sha256", args.sha256]
    if args.pytest_args and row["profile"] != "runtime":
        command += ["--", *args.pytest_args]
    return subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)


def validate(work, tree, mode, wheel, args, row, report):
    """Exercise the NumPy-only install before adding any test dependencies."""
    profile = row["profile"]
    target = row["python"]
    numpy = row["pins"].get("numpy")
    host = "%d.%d" % sys.version_info[:2]
    launcher = [sys.executable]
    if args.target_python:
        launcher = [args.target_python]
    elif target != host:
        launcher = ["py", "-" + target] if os.name == "nt" else ["python" + target]
    with report.stage("create environment"):
        report.current["launcher"] = list(map(str, launcher))
        python = environment(report, work, mode, launcher)
        report.current["interpreter"] = interpreter(python, target)
    pip = [python, "-I", "-m", "pip"]
    install = [*pip, "install"]
    if args.constraints:
        install.extend(["-c", args.constraints.resolve()])
    pins = work / "pins.txt"
    pins.write_text(
        "".join(f"{key}=={value}\n" for key, value in row["pins"].items()),
        encoding="utf-8",
    )
    install.extend(["-c", pins])
    if numpy:
        install.append("numpy==" + numpy)
    package = ["-e", str(tree)] if mode == "source" else [str(wheel)]
    with report.stage("runtime install"):
        report.command(work, *install, *package)
    with report.stage("runtime checks"):
        report.command(work, *pip, "check")
        report.command(work, *pip, "freeze", inventory="runtime.txt")
        check = [
            python,
            "-I",
            CI / "check_install.py",
            target,
            mode,
            tree,
            numpy or "",
        ]
        if not numpy:
            check[-1] = subprocess.check_output(
                [python, "-I", "-c", "import numpy; print(numpy.__version__)"],
                cwd=work,
                text=True,
            ).strip()
            # Keep the resolved NumPy version fixed as optional packages are added.
            install.append("numpy==" + check[-1])
        report.current["numpy"] = check[-1]
        report.command(work, *check, "runtime")
    with report.stage("simulation"):
        report.command(work, python, "-I", CI / "test_runtime.py")
    if profile == "runtime":
        return
    with report.stage("test dependencies"):
        if profile == "basic":
            # Read on the modern host so Python 3.8 targets can use their own pip.
            with (tree / "pyproject.toml").open("rb") as fp:
                requirements = tomllib.load(fp)["dependency-groups"]["basic"]
            if not requirements or not all(isinstance(r, str) for r in requirements):
                raise ValueError("Basic requires a flat list of package requirements")
            report.command(work, *install, *requirements)
        else:
            report.command(
                work, *install, *package[:-1], package[-1] + "[tests,optional]"
            )
    with report.stage("dependency checks"):
        report.command(work, *pip, "check")
        report.command(work, *pip, "freeze", inventory="dependencies.txt")
        report.command(work, *check, profile)
    # Run wheel tests outside the checkout so local files cannot mask missing modules.
    with report.stage("pytest"):
        try:
            report.command(
                tree if mode == "source" else work,
                python,
                "-I",
                CI / "observe.py",
                report.folder / "observations.json",
                mode,
                tree,
                "-c",
                tree / "setup.cfg",
                "-p",
                "no:cacheprovider",
                "--pyargs",
                "nengo",
                *args.pytest_args,
                "--junitxml",
                report.folder / "pytest.xml",
            )
        finally:
            report.junit()


def select_targets(parser, args):
    data = matrix.load()
    system = {"win32": "windows", "linux": "linux", "darwin": "macos"}[sys.platform]
    if args.job is not None:
        args.selection = args.selection or "all"
    if args.selection:
        if args.python or args.numpy or args.profile:
            parser.error("Select a matrix or an individual target")
        if args.selection == "experimental":
            parser.error(
                "Blocked by package metadata. Preview with matrix.py --selection experimental"
            )
        rows = matrix.plan(data, args.selection, args.versions)
        if args.job is not None:
            rows = [r for r in rows if r["job"] == args.job]
            if len(rows) != 1:
                parser.error(
                    f"Unknown job for {args.selection}/{args.versions}: {args.job}"
                )
            if rows[0]["os"] != system:
                parser.error(f"Job requires {rows[0]['os']}, running on {system}")
        rows = [r for r in rows if r["os"] == system]
    else:
        py = args.python or "%d.%d" % sys.version_info[:2]
        rows = [
            matrix.target(
                data, py, system, args.profile or "runtime", args.versions, args.numpy
            )
        ]
    return rows


def validate_options(parser, args, rows):
    if not rows:
        parser.error("No targets for this platform")
    if args.pytest_args and all(r["profile"] == "runtime" for r in rows):
        parser.error("Select a pytest profile to pass pytest arguments")
    if bool(args.wheel) != bool(args.sha256) or (
        args.wheel and args.install == "source"
    ):
        parser.error("Use --wheel and --sha256 together for wheel validation")
    if args.target_python:
        if len({r["python"] for r in rows}) != 1:
            parser.error("--target-python requires one Python version")
        # Preserve venv symlinks when changing working directories.
        args.target_python = args.target_python.absolute()
        if not args.target_python.is_file():
            parser.error(f"Missing interpreter: {args.target_python}")
        interpreter(args.target_python, rows[0]["python"])


def main():
    """Resolve CLI options into host-compatible jobs and finalize the run report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, default=ROOT / ".ci-reports")
    parser.add_argument("--python")
    parser.add_argument(
        "--target-python", type=Path, help="Interpreter executable path"
    )
    parser.add_argument(
        "--job", help="Exact matrix ID from matrix.py (defaults to all)"
    )
    parser.add_argument("--selection", choices=matrix.SELECTIONS)
    parser.add_argument("--versions", choices=matrix.STRATEGIES, default="reference")
    parser.add_argument("--wheel", type=Path, help="Reuse a wheel with --sha256")
    parser.add_argument("--sha256")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--numpy", help="Exact NumPy version")
    parser.add_argument("--constraints", type=Path)
    parser.add_argument(
        "--install", choices=["source", "wheel", "both"], default="both"
    )
    parser.add_argument("--profile", choices=matrix.PROFILES)
    parser.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.pytest_args[:1] == ["--"]:
        args.pytest_args.pop(0)
    rows = select_targets(parser, args)
    validate_options(parser, args, rows)
    for row in rows:
        print(row, flush=True)
    if args.dry_run:
        return
    if any(x.split("=")[0] in ("--junitxml", "--junit-xml") for x in args.pytest_args):
        parser.error("Each job writes pytest.xml automatically. Set --reports instead.")
    report = Report(args.reports, ROOT)
    report.data.update(
        selection=args.selection,
        requested_job=args.job,
        target_python=str(args.target_python) if args.target_python else None,
        versions=(
            "mixed" if args.selection in ("dependencies", "release") else args.versions
        ),
        install=args.install,
        targets=rows,
        pytest_args=args.pytest_args,
    )
    status = "failed"
    try:
        tmp = tempfile.TemporaryDirectory(prefix="nengo-")
        try:
            execute(Path(tmp.name).resolve(strict=True), rows, args, report)
        finally:
            with report.stage("workspace cleanup"):
                tmp.cleanup()
        status = "passed"
    except KeyboardInterrupt:
        status = "interrupted"
        sys.exit(130)
    finally:
        report.finish(status)


def digest(path):
    """Compute the SHA-256 checksum of a wheel without loading it all into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare_wheel(work, tree, args, report):
    with report.stage("wheel reuse" if args.wheel else "distribution build"):
        if args.wheel:
            wheel = work / args.wheel.name
            shutil.copyfile(args.wheel, wheel)
        else:
            wheel = build(report, work, tree)
        sha = digest(wheel)
        report.data["wheel_sha256"] = sha
        if args.sha256 and sha != args.sha256.lower():
            raise ValueError("Wheel SHA256 mismatch")
    return wheel


def run_installation(work, tree, mode, wheel, args, row, report):
    if mode == "wheel":
        with report.stage("verify wheel"):
            if digest(wheel) != report.data["wheel_sha256"]:
                raise ValueError("Wheel changed during run")
    job = tempfile.TemporaryDirectory(dir=work)
    try:
        validate(Path(job.name), tree, mode, wheel, args, row, report)
    finally:
        with report.stage("environment cleanup"):
            job.cleanup()


def execute(work, rows, args, report):
    """Prepare shared artifacts and run each installation independently."""
    modes = ["wheel", "source"] if args.install == "both" else [args.install]
    report.set_plan(rows, modes, bool(args.wheel))
    with report.stage("snapshot"):
        tree = snapshot(work)
    # Record failures and keep independent jobs running, including source if build fails.
    failures = {}
    wheel = None
    if "wheel" in modes:
        try:
            wheel = prepare_wheel(work, tree, args, report)
        except (subprocess.CalledProcessError, OSError, ValueError) as exc:
            print(f"Wheel unavailable: {exc}", file=sys.stderr)
            failures["wheel preparation"] = 1
            wheel = None
    for i, row in enumerate(rows):
        for mode in modes:
            label = f"{i:02d}-py{row['python']}-{row['profile']}-{mode}"
            replay = reproduce(args, row, mode)
            job_info = f"[job {len(report.data['jobs']) + 1}/{report.jobs}]"
            if mode == "wheel" and wheel is None:
                report.note(f"{job_info} Blocked {label} (wheel unavailable)")
                report.data["jobs"].append(
                    dict(
                        label=label,
                        target=row,
                        mode=mode,
                        stages=[],
                        reproduce=replay,
                        status="blocked",
                        seconds=0,
                        failed_stage="wheel preparation",
                    )
                )
                continue
            try:
                report.note(f"{job_info} Running {label} ({row['reason']})")
                with report.job(label, row, mode):
                    report.current["reproduce"] = replay
                    run_installation(work, tree, mode, wheel, args, row, report)
            except (subprocess.CalledProcessError, OSError, ValueError) as exc:
                failures[label] = getattr(exc, "returncode", 1)
                print(f"{label} failed: {exc}", file=sys.stderr)
            else:
                report.note(f"{label} passed")
    if failures:
        print("Failed modes:", failures, file=sys.stderr)
        sys.exit(next(iter(failures.values())))


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        KeyError,
        ValueError,
        TypeError,
        subprocess.CalledProcessError,
    ) as exc:
        sys.exit(str(exc))
