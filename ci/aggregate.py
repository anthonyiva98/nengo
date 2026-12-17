"""Combine one run's installation reports into Markdown and JSON (Python 3.11+)."""

import argparse
from collections import Counter
import html
import json
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET

MODES = ("source", "wheel")


def identity(target):
    """Individual local runs have no matrix ID."""
    return target.get("job") or "-".join(
        [
            target["os"],
            "py" + target["python"],
            target["profile"],
            "np" + target["pins"].get("numpy", "latest"),
        ]
    )


def details(folder, job):
    """Read optional evidence without letting a missing log hide a failed job."""
    counts = job.get("pytest", {})
    if counts and any(
        not isinstance(counts.get(k), int)
        for k in ("tests", "errors", "failures", "skipped")
    ):
        raise ValueError("Invalid pytest counts")
    if job.get("seconds") is not None and not isinstance(job["seconds"], (int, float)):
        raise ValueError("Invalid job duration")
    result = dict(
        status=job["status"],
        stage=job.get("failed_stage"),
        seconds=job.get("seconds"),
        python=job.get("interpreter", {}).get("version"),
        numpy=job.get("numpy"),
        pytest=counts,
        reproduce=job.get("reproduce"),
        stages={s["name"]: s.get("seconds") for s in job["stages"]},
    )
    result["simulation"] = next(
        (s["status"] for s in job["stages"] if s["name"] == "simulation"), "—"
    )
    if Path(job["label"]).name != job["label"] or job["label"] in ("..", ".", ""):
        raise ValueError("Invalid job directory")
    inventory = folder / ("dependencies.txt" if counts else "runtime.txt")
    if inventory.is_file():
        result["pins"] = sorted(
            line
            for line in inventory.read_text().splitlines()
            if "==" in line and not line.startswith(("#", "nengo=="))
        )
    log = folder / "run.log"
    if log.is_file():
        # Older reports only record the deselected count in pytest's terminal output.
        matches = re.findall(r"\b(\d+) deselected\b", log.read_text(errors="replace"))
        if matches:
            result["deselected"] = int(matches[-1])
    xml = folder / "pytest.xml"
    if xml.is_file():
        cases = ET.parse(xml).iter("testcase")
        names = [
            (
                c.get("classname", "") + "." + c.get("name", ""),
                c.find("failure") is not None or c.find("error") is not None,
            )
            for c in cases
        ]
        result["cases"] = sorted(name for name, _ in names)
        result["failures"] = [name for name, failed in names if failed]
    return result


def compare(pair):
    """Flag differences for investigation. These observations do not fail a run."""
    a, b = (pair.get(mode, {}) for mode in MODES)
    for key, label in [
        ("python", "Python"),
        ("numpy", "NumPy"),
        ("deselected", "Deselected tests"),
    ]:
        if a.get(key) is not None and b.get(key) is not None and a[key] != b[key]:
            yield f"{label} differed (source {a[key]}, wheel {b[key]})"
    if (
        a.get("pins")
        and b.get("pins")
        and a["pins"] != b["pins"]
        and bool(a["pytest"]) == bool(b["pytest"])
    ):
        yield "Package versions differ. See the inventories in the JSON report."
    if "cases" in a and "cases" in b and a["cases"] != b["cases"]:
        left = Counter(a["cases"]) - Counter(b["cases"])
        right = Counter(b["cases"]) - Counter(a["cases"])
        yield (
            f"JUnit IDs differ ({left.total()} source-only, {right.total()} wheel-only). "
            f"Examples: {next(iter(left), 'none')} / {next(iter(right), 'none')}"
        )


def collect(root, plan=None, upstream=None, revision=None, digest=None):
    """Compare observed jobs with the plan, including jobs that produced no files."""
    errors, notes, rows, expected = [], [], {}, set()
    upstream = upstream or {}
    if upstream.get("build") == "success" and not digest:
        errors.append("Build succeeded without a wheel checksum.")
    if plan is not None:
        expected = {(identity(t), m) for t in plan for m in MODES}
        if not expected:
            errors.append("No targets available from planning.")
    for path in sorted(root.rglob("summary.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            revision = revision or data.get("revision")
            if revision and revision != data.get("revision"):
                raise ValueError("Different revision. Use reports from one commit.")
            if plan is None:
                modes = MODES if data["install"] == "both" else [data["install"]]
                expected.update(
                    (identity(t), m) for t in data["targets"] for m in modes
                )
            if data["status"] != "passed":
                errors.append(
                    f"{path.parent.name} ended {data['status']} at "
                    + (data.get("failed_stage") or "installation checks")
                )
            for job in data["jobs"]:
                key, mode = identity(job["target"]), job["mode"]
                if mode not in MODES or (key, mode) not in expected:
                    raise ValueError(f"Unexpected target {key} / {mode}")
                pair = rows.setdefault(key, {})
                if mode in pair:
                    raise ValueError(f"Duplicate {key} / {mode}. Select one run.")
                entry = details(path.parent / job["label"], job)
                if entry["status"] == "passed":
                    if entry["simulation"] != "passed":
                        errors.append(
                            f"{key} / {mode} has no successful runtime simulation."
                        )
                    counts = entry["pytest"]
                    if job["target"]["profile"] != "runtime" and (
                        not counts
                        or counts["errors"]
                        or counts["failures"]
                        or len(entry.get("cases", [])) != counts["tests"]
                    ):
                        errors.append(
                            f"{key} / {mode} has missing or inconsistent pytest evidence."
                        )
                pair[mode] = entry
                if mode == "wheel":
                    entry["sha256"] = data.get("wheel_sha256")
                    if digest and entry["sha256"] != digest:
                        errors.append(f"{key} wheel digest differs from the build.")
        except (
            OSError,
            ValueError,
            TypeError,
            AttributeError,
            KeyError,
            ET.ParseError,
        ) as exc:
            errors.append(
                f"Cannot use {path.parent.name}/summary.json or its evidence: {exc}"
            )
    if not expected:
        errors.append("No installation reports to summarize.")
    for key, mode in sorted(expected):
        pair = rows.setdefault(key, {})
        if mode not in pair:
            blocked = upstream.get(mode) == "skipped"
            pair[mode] = dict(
                status="blocked" if blocked else "missing",
                stage="upstream job skipped" if blocked else "no usable report",
            )
    for key, pair in sorted(rows.items()):
        notes.extend(f"{key} — {note}" for note in compare(pair))
    jobs = [j for pair in rows.values() for j in pair.values()]
    passed = sum(j["status"] == "passed" for j in jobs)
    ok = (
        not errors
        and passed == len(expected)
        and all(v == "success" for v in upstream.values())
    )
    totals = Counter()
    for job in jobs:
        totals.update(job.get("pytest", {}))
    return dict(
        pytest=dict(totals),
        simulations=sum(job.get("simulation") == "passed" for job in jobs),
        status="passed" if ok else "incomplete or failed",
        revision=revision,
        passed=passed,
        expected=len(expected),
        upstream=upstream,
        errors=errors,
        observations=notes,
        targets=rows,
    )


def cell(value):
    """Keep report text inside its table cell or inline code span."""
    return (
        html.escape(" ".join(str(value).splitlines()))
        .replace("|", "&#124;")
        .replace("`", "&#96;")
    )


def render(report):
    lines = [
        f"## Nengo CI — {report['status'].upper()}",
        "",
        f"**{report['passed']} / {report['expected']} installations passed** · "
        f"Commit `{cell(report['revision'] or 'unknown')[:12]}`",
        "",
    ]
    counts = report["pytest"]
    lines += [
        f"Runtime simulations passed **{report['simulations']}** · "
        f"pytest results **{counts.get('tests',0)}** "
        f"({counts.get('failures',0)} failed, {counts.get('errors',0)} errors, "
        f"{counts.get('skipped',0)} skipped) · "
        f"Observations **{len(report['observations'])}**",
        "",
    ]
    if report["upstream"]:
        lines += [
            " · ".join(
                f"{cell(k)} **{cell(v)}**" for k, v in report["upstream"].items()
            ),
            "",
        ]
    for issue in report["errors"]:
        lines.append(f"- **Report error** `{cell(issue)}`")
    lines += [
        "",
        "| Target | Install | Result | Python | NumPy | Simulation | pytest | Runner time |",
        "|---|---|---|---|---|---|---|---:|",
    ]
    replay, timings = [], []
    for key, pair in sorted(report["targets"].items()):
        for mode in MODES:
            if mode not in pair:
                continue
            job = pair[mode]
            p = job.get("pytest")
            counts = "—"
            if p:
                counts = ", ".join(
                    f"{p[k]} {word}"
                    for k, word in (
                        ("tests", "total"),
                        ("failures", "failed"),
                        ("errors", "errors"),
                        ("skipped", "skipped"),
                    )
                    if p[k] or k == "tests"
                )
            status = job["status"]
            if job.get("stage"):
                status += " · " + job["stage"]
            seconds = job.get("seconds")
            stages = job.get("stages", {})
            sim = job.get("simulation", "—")
            values = [
                key,
                mode,
                status,
                job.get("python") or "—",
                job.get("numpy") or "—",
                sim,
                counts,
                f"{seconds:.1f}s" if seconds is not None else "—",
            ]
            lines.append("| " + " | ".join(map(cell, values)) + " |")
            label = cell(f"{key} / {mode}")
            if stages:
                timings.append(
                    "| "
                    + label
                    + " | "
                    + " | ".join(
                        (
                            f"{stages[k]:.2f}s"
                            if isinstance(stages.get(k), (int, float))
                            else "—"
                        )
                        for k in ("runtime install", "test dependencies", "pytest")
                    )
                    + " |"
                )
            if job.get("reproduce"):
                replay.extend(
                    [
                        f"**{label}**",
                        "",
                        "    "
                        + str(job["reproduce"]).replace("\n", " ").replace("\r", " "),
                        "",
                    ]
                )
    lines += [
        "",
        "Installation times exclude shared build, snapshot, hosted setup and uploads.",
        "",
    ]
    for key, pair in report["targets"].items():
        for mode, job in pair.items():
            failed = job.get("failures", [])
            if failed:
                lines += [f"**Failed tests · {cell(key)} / {mode}**", ""] + [
                    f"- `{cell(n)}`" for n in failed[:10]
                ]
                if len(failed) > 10:
                    lines.append("See JSON for the remaining failures.")
    if report["observations"]:
        lines += ["", "### Differences to investigate", ""] + [
            f"- {cell(n)}" for n in report["observations"]
        ]
    if timings:
        lines += [
            "",
            "### Selected stage times",
            "",
            "| Target / install | Runtime install | Test dependencies | pytest |",
            "|---|---:|---:|---:|",
            *timings,
        ]
    if replay:
        lines += [
            "",
            "<details><summary>Reproduce on the matching OS</summary>",
            "",
            "Use the recorded revision. For commands with `--wheel`, extract the distributions artifact into `dist/` first.",
            "Unpinned dependencies may change. Compare inventories in the original reports.",
            "",
            *replay,
            "</details>",
        ]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--github", action="store_true", help="Read workflow dependencies from CI_NEEDS"
    )
    args = parser.parse_args()
    options = {}
    if args.github:
        needs = json.loads(os.environ["CI_NEEDS"])
        matrix = needs["plan"].get("outputs", {}).get("matrix")
        try:
            plan = json.loads(matrix)["include"] if matrix else []
        except (ValueError, TypeError, KeyError):
            plan = []
        options.update(
            upstream={k: v["result"] for k, v in needs.items()},
            revision=os.environ["GITHUB_SHA"],
            digest=needs["build"].get("outputs", {}).get("sha256"),
            plan=plan,
        )
        if os.environ.get("DOWNLOAD_RESULT", "success") != "success":
            options["upstream"]["download"] = os.environ["DOWNLOAD_RESULT"]
    report = collect(args.reports, **options)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "combined.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    md = render(report)
    (args.output / "combined.md").write_text(md, encoding="utf-8")
    if args.github:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(
                md
                if len(md.encode()) < 950000
                else md.splitlines()[0]
                + "\nDownload the combined report for details.\n"
            )
    print("CI summary:", report["status"], args.output)
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
