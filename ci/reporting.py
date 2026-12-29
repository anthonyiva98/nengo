"""Record progress, timings and test results for local and hosted runs.

The launcher owns the report. Target interpreters only need to run the
installation checks and tests.
"""

import json
import os
import platform
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter


def artifact_prefix(env):
    """Group downloads by workflow and run, without truncating larger numbers."""
    repo = env["GITHUB_REPOSITORY"].split("/")[-1]
    number = int(env["GITHUB_RUN_NUMBER"])
    return f"{repo}-{env['CI_SELECTION']}-{number:04d}"


def stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Report:
    def __init__(self, parent, root):
        self.start = perf_counter()
        parent.mkdir(parents=True, exist_ok=True)
        prefix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-")
        self.path = Path(tempfile.mkdtemp(prefix=prefix, dir=parent)).resolve()
        self.folder = self.path
        rev = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True
        )
        self.data = dict(
            start=stamp(),
            status="running",
            host=platform.system(),
            arch=platform.machine(),
            launcher=platform.python_version(),
            revision=rev.stdout.strip() if not rev.returncode else None,
            stages=[],
            jobs=[],
        )
        self.plan = {}
        self.current = self.data
        print("Report:", self.path, flush=True)
        self.save()

    def set_plan(self, rows, modes, reuse=False):
        """Number planned slots so failures never renumber subsequent jobs."""
        self.plan = {}
        self.jobs = len(rows) * len(modes)
        self.plan[0, "snapshot"] = (1, "")
        if "wheel" in modes:
            self.plan[0, "wheel reuse" if reuse else "distribution build"] = (2, "")
        for i, row in enumerate(rows):
            for j, mode in enumerate(modes):
                job = i * len(modes) + j + 1
                names = ["verify wheel"] if mode == "wheel" else []
                names += [
                    "create environment",
                    "runtime install",
                    "runtime checks",
                    "simulation",
                ]
                if row["profile"] != "runtime":
                    names += ["test dependencies", "dependency checks", "pytest"]
                names.append("environment cleanup")
                for step, name in enumerate(names, 1):
                    info = f" [job {job}/{self.jobs} | stage {step}/{len(names)}]"
                    self.plan[job, name] = (len(self.plan) + 1, info)
        self.plan[0, "workspace cleanup"] = (len(self.plan) + 1, "")
        self.data.update(planned_steps=len(self.plan), planned_jobs=self.jobs)

    def save(self):
        # Replace atomically so readers never see a partially written checkpoint.
        tmp = self.path / "summary.tmp"
        tmp.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path / "summary.json")

    def note(self, message):
        line = f"[{stamp()}] {message}"
        print(line, flush=True)
        with (self.folder / "run.log").open("a", encoding="utf-8") as log:
            print(line, file=log)

    @contextmanager
    def stage(self, name):
        """Checkpoint a timed operation even if it fails or is interrupted."""
        event = dict(name=name, start=stamp(), status="running")
        record = self.current
        record["stages"].append(event)
        job = 0 if record is self.data else len(self.data["jobs"])
        prefix = ""
        if (job, name) in self.plan:
            number, info = self.plan[job, name]
            event["step"] = number
            prefix = f"[step {number}/{len(self.plan)}]{info} "
        self.note(f"{prefix}Starting {name}")
        self.save()
        start = perf_counter()
        try:
            yield
        except BaseException as exc:
            event["status"] = (
                "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
            )
            event["error"] = str(exc)
            event["code"] = getattr(exc, "returncode", None)
            record.setdefault("failed_stage", name)
            raise
        else:
            event["status"] = "passed"
        finally:
            event.update(end=stamp(), seconds=round(perf_counter() - start, 3))
            self.note(f"{name} {event['status']} ({event['seconds']:.2f}s)")
            self.save()

    def command(self, cwd, *cmd, inventory=None):
        # Stream child output directly to disk, even when the console is redirected.
        with (self.folder / "run.log").open("ab") as log:
            log.write(
                ("+ " + subprocess.list2cmdline([str(c) for c in cmd]) + "\n").encode()
            )
            log.flush()
            if inventory:
                output = subprocess.check_output(cmd, cwd=cwd, stderr=log)
                (self.folder / inventory).write_bytes(output)
                log.write(output)
            else:
                subprocess.run(
                    cmd, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, check=True
                )

    @contextmanager
    def job(self, label, row, mode):
        """Keep logs and stage results separate for each installation."""
        folder = self.path / label
        folder.mkdir()
        record = dict(
            label=label,
            target=row,
            mode=mode,
            stages=[],
            start=stamp(),
            status="running",
        )
        self.data["jobs"].append(record)
        self.folder, self.current = folder, record
        start = perf_counter()
        try:
            yield
        except BaseException as exc:
            record["status"] = (
                "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
            )
            record["error"] = str(exc)
            raise
        else:
            record["status"] = "passed"
        finally:
            record.update(end=stamp(), seconds=round(perf_counter() - start, 3))
            self.folder, self.current = self.path, self.data
            self.save()

    def junit(self):
        """Extract test counts when pytest produced a readable XML report."""
        path = self.folder / "pytest.xml"
        if path.exists():
            try:
                suites = list(ET.parse(path).iter("testsuite"))
                self.current["pytest"] = {
                    key: sum(int(s.get(key, 0)) for s in suites)
                    for key in ("tests", "failures", "errors", "skipped")
                }
            except (ET.ParseError, ValueError, OSError) as exc:
                self.note(f"Could not summarize pytest XML: {exc}")

    def finish(self, status):
        """Write final status, elapsed time and cumulative stage timings."""
        self.data.update(
            end=stamp(), status=status, seconds=round(perf_counter() - self.start, 3)
        )
        totals = Counter()
        lines = [
            f"{status.upper()}  {self.data['seconds']:.1f}s  {self.data['start']} to {self.data['end']}"
        ]
        for record in [self.data, *self.data["jobs"]]:
            for event in record["stages"]:
                totals[event["name"]] += event["seconds"]
            if "label" in record:
                lines.append(
                    f"{record['label']:<32} {record['status']:<12} {record['seconds']:7.1f}s  {record.get('failed_stage', '')}"
                )
        self.data["stage_seconds"] = {k: round(v, 3) for k, v in totals.most_common()}
        lines.extend(["", "Cumulative stage times, longest first"])
        lines.extend(f"{key:<32} {value:7.1f}s" for key, value in totals.most_common())
        self.save()
        text = "\n".join(lines) + "\n"
        (self.path / "summary.txt").write_text(text, encoding="utf-8")
        print(text, "Report:", self.path, flush=True)


if __name__ == "__main__":
    # Setup and Report redirect this step output to GITHUB_OUTPUT.
    print(f"prefix={artifact_prefix(os.environ)}")
