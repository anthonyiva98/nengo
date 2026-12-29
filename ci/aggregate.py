"""Combine one run's installation reports into Markdown and JSON (Python 3.11+)."""

import argparse
import html
import json
import os
import re
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

from static_results import read_static, render_static

OS_NAMES = {"linux": "Linux", "windows": "Windows", "macos": "macOS"}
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


def diagnostic(text, stage):
    """Extract a bounded exception from the failed stage, never the whole log."""
    section = text.rsplit("Starting " + stage + "\n", 1)[-1]
    lines = section.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^\[.*?\] .*(?:failed|interrupted) \(", line):
            lines = lines[:i]
            break
    for i in reversed(range(len(lines))):
        if re.match(r"^(?:[\w.]+(?:Error|Exception|Failure)|ERROR):", lines[i]):
            excerpt = [lines[i]]
            # Plugin validation errors can describe the bad signature on subsequent lines.
            for more in lines[i + 1 : i + 4]:
                if not more.startswith(("hookimpl definition:", "Argument(s) ")):
                    break
                excerpt.append(more)
            message = "\n".join(excerpt)[:900]
            if re.search(
                r"(?i)://|password|token|secret|authorization|api[_-]?key", message
            ):
                return None
            return message
    return None


def read_log(folder, result):
    log = folder / "run.log"
    if log.is_file():
        # Older reports only record the deselected count in pytest's terminal output.
        text = log.read_text(encoding="utf-8", errors="replace")
        if result["stage"]:
            result["diagnostic"] = diagnostic(text, result["stage"])
        matches = re.findall(r"\b(\d+) deselected\b", text)
        if matches:
            result["deselected"] = int(matches[-1])


def case_excerpt(text, limit):
    """Keep both ends of long tracebacks and omit likely sensitive content."""
    text = (text or "").strip()
    if re.search(
        r"(?i)://|password|token|secret|authorization|api[_-]?key|private key|credential",
        text,
    ):
        return "[Content withheld. Check the original pytest.xml.]"
    if len(text) <= limit:
        return text
    return text[: limit // 3] + "\n[... truncated ...]\n" + text[-(limit // 2) :]


def read_cases(xml, result):
    """Count outcomes directly from cases, independently of suite totals."""
    names, failures, problems = [], [], []
    skipped = errors = 0
    for case in ET.parse(xml).iter("testcase"):
        name = case.get("classname", "") + "." + case.get("name", "")
        names.append(name)
        # Keep the XML association even for repeated parameterized IDs.
        for node in case:
            if node.tag not in ("error", "failure"):
                continue
            errors += int(node.tag == "error")
            failures.append(name)
            problems.append(
                dict(
                    test=name,
                    kind=node.tag,
                    message=case_excerpt(node.get("message"), 600),
                    traceback=case_excerpt(node.text, 3000),
                )
            )
        if case.find("skipped") is not None:
            skipped += 1
    result.update(cases=sorted(names), failures=failures)
    if problems:
        result["case_problems"] = problems
    return dict(
        tests=len(names),
        skipped=skipped,
        errors=errors,
        failures=len(failures) - errors,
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
        (s["status"] for s in job["stages"] if s["name"] == "simulation"), "-"
    )
    if Path(job["label"]).name != job["label"] or job["label"] in ("..", ".", ""):
        raise ValueError("Invalid job directory")
    # Pytest can fail during startup, before it writes any JUnit results.
    inventory = folder / "dependencies.txt"
    if not inventory.is_file():
        inventory = folder / "runtime.txt"
    if inventory.is_file():
        result["pins"] = sorted(
            line
            for line in inventory.read_text().splitlines()
            if "==" in line and not line.startswith(("#", "nengo=="))
        )
    read_log(folder, result)
    xml = folder / "pytest.xml"
    observed = read_cases(xml, result) if xml.is_file() else None
    if result["stage"] == "pytest" and not (counts or observed):
        result["stage"] = "pytest without test results"
    return result, observed


def verify_pass(entry, observed, profile, label, errors):
    """Exclude unsupported success claims from the installation pass count."""
    if entry["status"] != "passed":
        return
    if entry["simulation"] != "passed":
        errors.append(f"{label} has no successful runtime simulation.")
        entry.update(status="incomplete", stage="simulation evidence")
    if profile != "runtime" and (
        not entry.get("cases") or entry["failures"] or entry["pytest"] != observed
    ):
        errors.append(f"{label} has missing or inconsistent pytest evidence.")
        entry.update(status="incomplete", stage="pytest evidence")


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
            f"Examples: {next(iter(left), 'none')} - {next(iter(right), 'none')}"
        )


def index_cases(data):
    rows = {case["key"]: case for case in data["cases"].values()}
    if len(rows) != len(data["cases"]):
        raise ValueError("ambiguous test identity")
    return rows


def parity(pair, files):
    """Compare selected cases without changing the result of either installation."""
    # A failed pytest startup has no test identities to compare. Preserve
    # missing artifacts and genuinely disjoint collected suites as errors.
    if all(mode in pair for mode in MODES):
        blocked = [
            f"{mode}: {job['stage']}"
            for mode, job in pair.items()
            if job.get("status") == "failed"
            and not job.get("cases")
            and (job.get("stage") or "").startswith("pytest")
            and not (job.get("pytest") or {}).get("tests")
        ]
        if blocked:
            return dict(status="unavailable", reason=", ".join(blocked))
    if not any(path.is_file() for path in files.values()):
        return None  # Runtime-only and pre-instrumentation reports.
    if any(m not in files or not files[m].is_file() for m in MODES):
        return {"status": "unpaired"}
    try:
        source, wheel = (
            json.loads(files[m].read_text(encoding="utf-8")) for m in MODES
        )

        a, b = index_cases(source), index_cases(wheel)
        common = sorted(a.keys() & b.keys())
        result = dict(
            status="compared" if common else "no matching tests",
            matched=len(common),
            source_only=sorted(a.keys() - b.keys()),
            wheel_only=sorted(b.keys() - a.keys()),
            capture_errors={
                m: d.get("errors", []) for m, d in zip(MODES, (source, wheel))
            },
        )
        for field in ("seed", "rng", "rng_type", "rc"):
            result[field] = {
                "observed_both": sum(field in a[k] and field in b[k] for k in common),
                "different": [k for k in common if a[k].get(field) != b[k].get(field)],
            }

        def outcomes(case):
            return {phase: value[0] for phase, value in case["phases"].items()}

        result["outcomes"] = [k for k in common if outcomes(a[k]) != outcomes(b[k])]
        result["seconds"] = {
            k: [sum(v[1] for v in rows[k]["phases"].values()) for rows in (a, b)]
            for k in common
        }
        left, right = source["environment"], wheel["environment"]
        result["environment"] = {
            key: [left.get(key), right.get(key)]
            for key in sorted(left.keys() | right.keys())
            if left.get(key) != right.get(key)
        }
        if all("pins" in pair[m] for m in MODES):
            result["dependencies"] = sorted(
                set(pair["source"]["pins"]) ^ set(pair["wheel"]["pins"])
            )
        return result
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return {"status": "unreadable or ambiguous observations"}


def record_jobs(path, data, expected, rows, files, digest, errors):
    for job in data["jobs"]:
        key, mode = identity(job["target"]), job["mode"]
        if mode not in MODES or (key, mode) not in expected:
            raise ValueError(f"Unexpected target {key} - {mode}")
        pair = rows.setdefault(key, {})
        if mode in pair:
            raise ValueError(f"Duplicate {key} - {mode}. Select one run.")
        entry, observed = details(path.parent / job["label"], job)
        verify_pass(
            entry, observed, job["target"]["profile"], f"{key} - {mode}", errors
        )
        entry["policy"] = job["target"].get("policy", "")
        pair[mode] = entry
        files.setdefault(key, {})[mode] = (
            path.parent / job["label"] / "observations.json"
        )
        if mode == "wheel":
            entry["sha256"] = data.get("wheel_sha256")
            if digest and entry["sha256"] != digest:
                errors.append(f"{key} wheel digest differs from the build.")


def mark_missing(expected, rows, upstream, errors):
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


def compare_targets(rows, files, errors):
    comparisons, notes = {}, []
    for key, pair in sorted(rows.items()):
        result = parity(pair, files.get(key, {}))
        if result is not None:
            comparisons[key] = result
            if result["status"] == "no matching tests":
                errors.append(f"{key} has no shared test IDs. Cannot compare inputs.")
        notes.extend(f"{key} - {note}" for note in compare(pair))
    return comparisons, notes


def record_run_failure(path, data, run_errors):
    if data["status"] != "passed" and (
        data.get("failed_stage")
        or all(job["status"] == "passed" for job in data["jobs"])
    ):
        run_errors.append(
            f"{path.parent.name} {data['status']} during "
            + (data.get("failed_stage") or "run setup or cleanup")
        )


def static_evidence(root, revision, errors):
    try:
        return read_static(root, revision)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        errors.append(f"Cannot read static evidence: {exc}")
        return None


def collect(root, plan=None, upstream=None, revision=None, digest=None):
    """Compare observed jobs with the plan, including jobs that produced no files."""
    errors, rows, expected = [], {}, set()
    upstream = upstream or {}
    run_errors = []
    files = {}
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
            record_run_failure(path, data, run_errors)
            record_jobs(path, data, expected, rows, files, digest, errors)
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
    mark_missing(expected, rows, upstream, errors)
    comparisons, notes = compare_targets(rows, files, errors)
    static = static_evidence(root, revision, errors)
    jobs = [j for pair in rows.values() for j in pair.values()]
    passed = sum(j["status"] == "passed" for j in jobs)
    ok = (
        not errors
        and not run_errors
        and passed == len(expected)
        and all(v == "success" for v in upstream.values())
    )
    totals = Counter()
    for job in jobs:
        totals.update(job.get("pytest", {}))
    return dict(
        pytest=dict(totals),
        simulations=sum(job.get("simulation") == "passed" for job in jobs),
        status=(
            "passed"
            if ok
            else (
                "failed"
                if run_errors
                or "failure" in upstream.values()
                or any(j["status"] == "failed" for j in jobs)
                else "incomplete"
            )
        ),
        run_errors=run_errors,
        revision=revision,
        passed=passed,
        expected=len(expected),
        upstream=upstream,
        errors=errors,
        observations=notes,
        targets=rows,
        parity=comparisons,
        static=static,
    )


def cell(value):
    """Keep report text inside its table cell or inline code span."""
    return (
        html.escape(" ".join(str(value).splitlines()))
        .replace("|", "&#124;")
        .replace("`", "&#96;")
    )


def target_title(key):
    match = re.match(r"([^-]+)-py(\d+\.\d+)-([^-]+)", key)
    if not match:
        return cell(key)
    system, version, profile = match.groups()
    return f"{cell(OS_NAMES.get(system, system))} Python {version} - {cell(profile.capitalize())}"


def group_targets(report):
    groups = {}
    for key, pair in sorted(report["targets"].items()):
        match = target_parts(key)
        if match:
            system, major, minor, profile = match.groups()
            version = (int(major), int(minor))
        else:
            system, version, profile = key, (), "Other"
        label = OS_NAMES.get(system, system)
        versions = {}
        for mode, job in pair.items():
            pins = sorted(
                pin
                for pin in job.get("pins", [])
                if pin.lower().startswith(
                    (
                        "numpy==",
                        "pluggy==",
                        "pytest==",
                        "scipy==",
                        "scikit-learn==",
                        "matplotlib==",
                        "jupyter==",
                    )
                )
            )
            versions.setdefault(", ".join(pins) or "Unavailable", []).append(mode)
        deps = " - ".join(
            (f"{modes[0]}: " if len(versions) > 1 else "") + pins
            for pins, modes in versions.items()
        )
        policy = next((j["policy"] for j in pair.values() if j.get("policy")), "")
        if policy:
            deps = policy + " - " + deps
        groups.setdefault((version, profile, deps), []).append((label, pair))
    return groups


def failure_columns(rows, failures):
    # Align Windows path parameters with an existing slash spelling only
    # for display. Never collapse two distinct IDs in the same OS.
    names = set().union(*failures)
    display = {}
    for index, cases in enumerate(failures):
        for name in cases:
            alias = name
            if rows[index // 2][0] == "Windows":
                candidate = name.replace("\\\\", "/")
                if candidate in names and not any(
                    candidate in group
                    for group in failures[index // 2 * 2 : index // 2 * 2 + 2]
                ):
                    alias = candidate
            display.setdefault(alias, set()).add(index)
    return display


def installation_rows(rows, lines):
    columns, failures = [], []
    for label, pair in rows:
        statuses = []
        for mode in MODES:
            job = pair.get(mode, {})
            columns.append(f"{cell(label)} {mode.title()}")
            cases = set(job.get("failures", []))
            failures.append(cases)
            status = job.get("status", "-")
            if cases:
                status += f" ({len(cases)})"
            elif job.get("stage"):
                status += " - " + job["stage"]
            statuses.append(cell(status))
        source, wheel = failures[-2:]
        counts = "- | - | -"
        if all("failures" in pair.get(mode, {}) for mode in MODES):
            counts = (
                f"{len(source & wheel)} | {len(source - wheel)} | {len(wheel - source)}"
            )
        lines.append(
            f"| **{cell(label)}** | {statuses[0]} | {statuses[1]} | {counts} |"
        )
    lines.append("")
    return columns, failures


def version_tables(report):
    """Group matching environments, keeping dependency boundaries distinct."""
    groups = group_targets(report)

    lines = []
    previous = None
    for (version, profile, deps), rows in sorted(groups.items()):
        if version != previous:
            title = "Python %d.%d" % version if version else "Other targets"
            lines.extend([f"### {title}", ""])
            previous = version
        lines.extend(
            [
                f"**{cell(profile.capitalize())}** - {cell(deps)}",
                "",
                "| OS | Source | Wheel | Both failed | Source only | Wheel only |",
                "|---|---|---|---:|---:|---:|",
            ]
        )
        columns, failures = installation_rows(rows, lines)
        display = failure_columns(rows, failures)
        if display:
            lines.extend(
                [
                    f"<details><summary>Failed tests ({len(display)})</summary>",
                    "",
                    "X = failed or errored. - = no failure recorded, including skipped or unavailable tests.",
                    "",
                    "| Test case | " + " | ".join(columns) + " |",
                    "|---|" + ":---:|" * len(columns),
                ]
            )
            for name, indices in sorted(display.items()):
                marks = " | ".join(
                    "X" if i in indices else "-" for i in range(len(columns))
                )
                lines.append(f"| `{cell(name)}` | {marks} |")
            lines.extend(["", "</details>", ""])
    return lines


RUNTIME_COLUMNS = "OS | Python | Profile | NumPy | Policy | Install"


def runtime_columns(key, mode, job):
    """Show observed versions. A planned NumPy pin may never have installed."""
    match = target_parts(key)
    if match:
        system, major, minor, profile = match.groups()
        system = OS_NAMES.get(system, system)
        version = f"{major}.{minor}"
    else:
        # Preserve custom local IDs when no matrix dimensions are available.
        system, version, profile = key, "-", "-"
    return [
        system,
        job.get("python") or version,
        profile.capitalize(),
        job.get("numpy") or "-",
        job.get("policy") or "-",
        mode,
    ]


def runtime_details(report):
    lines = [
        "<details><summary>Runtime results and execution times</summary>",
        "",
        f"| {RUNTIME_COLUMNS} | Simulation | Runner time |",
        "|---|---|---|---|---|---|---|---:|",
    ]
    for key, pair in sorted(report["targets"].items()):
        for mode in MODES:
            if mode not in pair:
                continue
            job = pair[mode]
            seconds = job.get("seconds")
            duration = f"{seconds:.1f}s" if seconds is not None else "-"
            values = runtime_columns(key, mode, job)
            values.extend([job.get("simulation", "-"), duration])
            lines.append("| " + " | ".join(map(cell, values)) + " |")
    return lines + ["", "</details>", ""]


def group_failures(report):
    groups, replay = {}, []
    for key, pair in sorted(report["targets"].items()):
        for mode in MODES:
            if mode not in pair:
                continue
            job = pair[mode]
            if job["status"] == "passed":
                continue
            if job.get("case_problems") and job.get("stage") == "pytest":
                continue
            stage = job.get("stage") or "unknown stage"
            versions = [f"Python {job['python']}"] if job.get("python") else []
            versions.extend(
                p
                for p in job.get("pins", [])
                if p.startswith(("numpy==", "pytest==", "pluggy=="))
            )
            group = (
                key,
                job["status"],
                stage,
                job.get("diagnostic"),
                tuple(versions),
                tuple(job.get("failures", [])),
            )
            groups.setdefault(group, []).append(mode)
            if job.get("reproduce"):
                replay.extend(
                    [
                        f"**{cell(key)} - {mode}**",
                        "",
                        "    " + " ".join(str(job["reproduce"]).splitlines()),
                        "",
                    ]
                )
    return groups, replay


def append_failure_details(lines, groups):
    if groups:
        lines.extend(
            ["", "<details><summary>Failure details and target IDs</summary>", ""]
        )
    for (key, status, stage, diagnostic, versions, failed), modes in groups.items():
        lines.extend(
            [
                f"### {target_title(key)} - {cell(stage)} - {cell(status)} ({' + '.join(modes)})",
                "",
            ]
        )
        if diagnostic:
            lines.extend(["    " + line for line in diagnostic.splitlines()])
            lines.append("")
        if failed:
            lines.extend(f"- `{cell(name)}`" for name in failed[:10])
            if len(failed) > 10:
                lines.append("See combined.json for all failures.")
            lines.append("")
        lines.extend([f"Target `{cell(key)}`", ""])
        if versions:
            lines.extend([", ".join(cell(v) for v in versions), ""])
        if status == "failed":
            lines.extend(
                [
                    "See `run.log` in the affected installation report for the full error.",
                    "",
                ]
            )
    if groups:
        lines.extend(["</details>", ""])


def failure_key(item):
    """Normalize install prefixes only for grouping. Keep all original frames."""
    test, message = item["test"], item["message"]
    trace = item["traceback"].replace("\\", "/")
    package = test.partition(".")[0]
    frames = re.findall(r"^([^\n]+?\.py:\d+):(?:\s|$)", trace, re.M)
    prefix = package + "/"
    location = next(
        (
            prefix + path.rsplit("/" + prefix, 1)[-1]
            for frame in reversed(frames)
            if "/" + prefix in (path := "/" + frame.strip())
        ),
        None,
    )
    match = re.match(r"(?:[\w.]+\.)?([A-Z]\w*)(?::|$)", message)
    exception = match[1] if match else None
    if message.startswith("assert "):
        exception = "AssertionError"
    if not package or not location or not exception:
        return (test, item["kind"], message, False)
    return (location, item["kind"], exception, True)


def failure_groups(report):
    groups = {}
    for key, pair in sorted(report["targets"].items()):
        for mode, job in sorted(pair.items()):
            for item in job.get("case_problems", []):
                group = groups.setdefault(failure_key(item), {})
                group.setdefault((key, mode), []).append(item)
    return sorted(groups.items(), key=lambda g: (-sum(map(len, g[1].values())), g[0]))


def investigation(lines, records, report):
    """Keep tests, individual traces and the recorded command together."""
    for (key, mode), items in records.items():
        job = report["targets"][key][mode]
        title = f"{target_title(key)} - {cell(mode)} - NumPy {cell(job.get('numpy') or '-')}"
        lines.extend(
            [
                f"<details><summary>{title} ({len(items)})</summary>",
                "",
                f"Target `{cell(key)}`",
                "",
            ]
        )
        for item in items:
            lines.extend([f"**Test** `{cell(item['test'])}`", ""])
            for text in (item["message"], item["traceback"]):
                if text:
                    lines.extend("    " + line for line in text.splitlines())
                    lines.append("")
            if not item["message"] and not item["traceback"]:
                lines.extend(["See the original pytest.xml and run.log.", ""])
        if job.get("reproduce"):
            command = " ".join(job["reproduce"].splitlines())
            lines.extend(["**Replay this installation**", "", "    " + command, ""])
        lines.extend(["</details>", ""])


FAILURE_COUNTS = (
    "Each failed test or error counts as one occurrence. "
    "An installation is one OS, Python version and dependency configuration, "
    "tested from source or a wheel. Each installation counts once per group."
)


def case_diagnostics(report):
    groups = failure_groups(report)
    if not groups:
        return []
    lines = [
        "### Test failure groups",
        "",
        "Grouped by the last matching package frame and exception type. Shared locations can have different causes. Unrecognized failures retain their test IDs.",
        "",
        FAILURE_COUNTS,
        "",
        "| Group | Location or test | Exception or outcome | Failure occurrences | Affected installations |",
        "|---|---|---|---:|---:|",
    ]
    sections = []
    for number, ((location, kind, reason, matched), records) in enumerate(groups, 1):
        items = [item for batch in records.values() for item in batch]
        label = reason if matched else kind
        lines.append(
            f"| {number} | `{cell(location)}` | {cell(label)} | {len(items)} | {len(records)} |"
        )
        sections.extend(
            [
                f"<details><summary>{number}. {cell(location)} - {cell(label)}</summary>",
                "",
            ]
        )
        for message in dict.fromkeys(
            item["message"] for item in items if item["message"]
        ):
            sections.extend("    " + line for line in message.splitlines())
            sections.append("")
        counts = Counter(item["test"] for item in items)
        sections.extend(
            f"- `{cell(test)}` ({count})" for test, count in counts.most_common()
        )
        sections.append("")
        investigation(sections, records, report)
        sections.extend(["</details>", ""])
    return (
        lines
        + [
            "",
            "Expand a group, then an installation for the traceback and full replay command. Use the recorded commit and OS. Extract distributions into `dist/` for wheel checks.",
            "",
        ]
        + sections
    )


def compatibility_status(statuses):
    """Summarize a cell without changing the overall workflow result."""
    if not statuses:
        return "-"
    if statuses - {"passed", "failed"}:
        return "INCOMPLETE"
    if statuses == {"passed", "failed"}:
        return "**PARTIAL**"
    return "PASS" if "passed" in statuses else "**FAIL**"


def compatibility_table(rows):
    if not rows:
        return []
    systems = sorted({label for row in rows.values() for label, _ in row})
    columns = [(label, mode) for label in systems for mode in MODES]
    headers = [f"{cell(label)} {mode.title()}" for label, mode in columns]
    lines = [
        "### Compatibility overview",
        "",
        "| Python | " + " | ".join(headers) + " |",
        "|---|" + ":---:|" * len(headers),
    ]
    for version, row in sorted(rows.items()):
        python = "%d.%d" % version if version else "-"
        values = [compatibility_status(row.get(column)) for column in columns]
        lines.append(f"| {python} | " + " | ".join(values) + " |")
    lines.extend(
        [
            "",
            "PASS means all installations passed. PARTIAL means some passed and some failed. "
            "FAIL means all failed. INCOMPLETE means at least one result is unavailable. "
            "A dash means no installation was planned.",
            "",
        ]
    )
    return lines


def overview(report):
    """Collapse all planned profiles into one status per platform and mode."""
    rows = {}
    for (version, _, _), targets in group_targets(report).items():
        for label, pair in targets:
            row = rows.setdefault(version, {})
            for mode, job in pair.items():
                row.setdefault((label, mode), set()).add(job["status"])
    return compatibility_table(rows)


WORKFLOW_NAMES = {
    "pr": "PR Validation",
    "health": "Repository Health",
    "dependencies": "Dependency Compatibility",
    "release": "Release Candidate",
}


POLICIES = {
    "reference": "Use the selected reference versions for this target.",
    "numpy-floor": "Test the targeted NumPy minimum with reference pytest.",
    "latest-extras": "Keep reference pytest while pip resolves NumPy and extras.",
    "latest": "Let pip resolve compatible NumPy and test dependencies.",
}


def target_parts(key):
    """Return matrix dimensions when present. Local runs can use custom IDs."""
    return re.match(r"([^-]+)-py(\d+)\.(\d+)-([^-]+)", key)


def planned_scope(report):
    """Read the same target IDs used by the matrix and compatibility overview."""
    platforms, profiles, modes = {}, Counter(), Counter()
    for key, pair in report["targets"].items():
        match = target_parts(key)
        if not match:
            return [], None
        system, major, minor, profile = match.groups()
        platforms.setdefault(system, set()).add((int(major), int(minor)))
        profiles[profile] += len(pair)
        modes.update(pair.keys())
    if not platforms:
        return [], None
    lines = ["### What was planned", ""]
    for system, versions in sorted(platforms.items()):
        names = ", ".join("%d.%d" % v for v in sorted(versions))
        lines.append(f"- {cell(OS_NAMES.get(system, system))} - Python {names}")
    installs = []
    for mode, label in (("source", "editable source"), ("wheel", "wheel")):
        if modes[mode]:
            installs.append(f"{modes[mode]} {label}")
    lines.append(f"- {len(report['targets'])} configurations - " + ", ".join(installs))
    labels = {
        "runtime": "NumPy only",
        "basic": "Basic tests with limited optional dependencies",
        "full": "Full test dependencies",
    }
    for profile, count in sorted(profiles.items()):
        noun = "installation" if count == 1 else "installations"
        lines.append(f"- {cell(labels.get(profile, profile))} - {count} {noun}")
    lines += [
        "",
        "Each installation starts with a NumPy-only simulation. Basic and Full "
        "then install test dependencies and run pytest.",
        "",
    ]
    if set(profiles) - {"runtime", "basic", "full"}:
        return lines, None
    return lines, profiles["basic"] + profiles["full"]


def coverage_summary(report, selection):
    """One unit per installation, including missing reports in the plan."""
    heading, column = {
        "pr": ("PR checks by installation method", "Method"),
        "health": ("Repository health by test profile", "Profile"),
        "dependencies": ("Dependency policies", "Policy"),
    }[selection]
    rows = {}
    for key, pair in report["targets"].items():
        parts = target_parts(key)
        for mode, job in pair.items():
            if selection == "dependencies":
                label = job.get("policy") or "Unknown"
            elif selection == "health":
                label = parts[4].capitalize() if parts else "Unknown"
            else:
                label = "Editable source" if mode == "source" else mode.title()
            rows.setdefault(label, Counter())[job["status"]] += 1
    lines = [
        f"### {heading}",
        "",
        f"| {column} | Planned | Passed | Failed | Incomplete |",
        "|---|---:|---:|---:|---:|",
    ]
    for label, counts in sorted(rows.items()):
        total = sum(counts.values())
        passed, failed = counts["passed"], counts["failed"]
        lines.append(
            f"| {cell(label)} | {total} | {passed} | {failed} | "
            f"{total - passed - failed} |"
        )
    lines.extend(
        [
            "",
            "Counts are installations. Each must pass every check in its profile.",
            "",
        ]
    )
    if selection == "health":
        lines.extend(
            [
                "All profiles start with a simulation using only Nengo and NumPy.",
                "",
                "- **Runtime** stops after the installation checks and simulation.",
                "- **Basic** runs pytest with its plugins and Matplotlib, without "
                "installing Jupyter, SciPy or scikit-learn.",
                "- **Full** adds the test and optional dependencies, including "
                "Jupyter, SciPy and scikit-learn, before running pytest.",
                "",
            ]
        )
    if selection == "dependencies":
        lines.extend(
            f"- `{policy}` - {description}"
            for policy, description in POLICIES.items()
            if policy in rows
        )
        lines.append("")
    return lines


def disclosure(title, body):
    return [f"<details><summary>{title}</summary>", "", *body, "", "</details>", ""]


def health_summary(report):
    counts = Counter()
    for pair in report["targets"].values():
        statuses = tuple(pair.get(m, {}).get("status") for m in MODES)
        if all(s in ("passed", "failed") for s in statuses):
            counts[statuses] += 1
        else:
            counts["incomplete"] += 1
    return [
        "### Paired environments",
        "",
        "| Both passed | Both failed | Source failed only | Wheel failed only | Incomplete pairs |",
        "|---:|---:|---:|---:|---:|",
        f"| {counts['passed', 'passed']} | {counts['failed', 'failed']} | "
        f"{counts['failed', 'passed']} | {counts['passed', 'failed']} | {counts['incomplete']} |",
        "",
    ]


def stage_label(stage):
    return "pytest with test results" if stage == "pytest" else stage


def suite_counts(jobs):
    results = [job["pytest"] for job in jobs if job.get("pytest")]
    failed = sum(bool(r.get("failures") or r.get("errors")) for r in results)
    return len(results), failed


def upstream_checks(report):
    """Keep the workflow check names and status labels consistent."""
    checks = []
    for key, title in (
        ("plan", "Planning"),
        ("infrastructure", "CI checks"),
        ("build", "Source distribution and wheel"),
        ("static", "Static checks"),
    ):
        if key in report["upstream"]:
            outcome = report["upstream"][key]
            label = {"success": "PASS", "failure": "FAIL"}.get(outcome, outcome.upper())
            checks.append((title, label))
    return checks


def component_summary(report, jobs, planned):
    """Raw counts for the expanded test plan."""
    checks = upstream_checks(report)
    if report["expected"]:
        checks.append(
            (
                "NumPy-only smoke test",
                f"{report['simulations']} / {report['expected']} passed",
            )
        )
    received, failed = suite_counts(jobs)
    if planned or received:
        count = str(received) if planned is None else f"{received} / {planned}"
        checks.append(("pytest reports received", count))
    if received:
        checks.append(("Suites with failures or errors", f"{failed} / {received}"))
    stages = Counter(
        j.get("stage") or j["status"]
        for j in jobs
        if j["status"] != "passed" and j.get("stage") != "pytest"
    )
    for stage, count in stages.most_common():
        noun = "installation" if count == 1 else "installations"
        checks.append((stage, f"{count} affected {noun}"))
    return checks


def affected_environments(records):
    """List the platforms actually observed for this group."""
    platforms = {}
    for key, mode in records:
        match = re.match(r"([^-]+)-py(\d+)\.(\d+)-", key)
        if match:
            system, major, minor = match.groups()
            platform = OS_NAMES.get(system, system)
            platforms.setdefault((platform, mode), set()).add((int(major), int(minor)))
    lines = []
    for (platform, mode), versions in sorted(platforms.items()):
        names = ", ".join("%d.%d" % v for v in sorted(versions))
        lines.append(f"- {cell(platform)} {cell(mode)} - Python {names}")
    return ["**Affected environments**", "", *lines, ""] if lines else []


def failure_examples(report, groups):
    """Show one observed example per visible group, without inferring a cause."""
    lines = []
    for (location, _, _, _), records in groups:
        (key, mode), items = next(iter(records.items()))
        job = report["targets"][key][mode]
        item = items[0]
        lines.extend(
            [
                f"<details><summary>Debug example - {cell(location)}</summary>",
                "",
                *affected_environments(records),
                f"**Example** {target_title(key)} - {cell(mode)} - "
                f"NumPy {cell(job.get('numpy') or '-')}",
                "",
                f"**Test** `{cell(item['test'])}`",
                "",
                f"**Target** `{cell(key)}`",
                "",
            ]
        )
        for text, limit in ((item["message"], 400), (item["traceback"], 800)):
            excerpt = case_excerpt(text, limit)
            if excerpt:
                lines.extend("    " + line for line in excerpt.splitlines())
                lines.append("")
        lines.extend(["</details>", ""])
    return lines


# Bound expanded Markdown even when a dependency breaks collection widely.
SUMMARY_GROUPS = 50


def frequent_failures(report, groups):
    if not groups:
        counts = Counter(
            name
            for pair in report["targets"].values()
            for job in pair.values()
            for name in sorted(set(job.get("failures", [])))
        )
        if not counts:
            return []
        lines = [
            "### Most frequent failed tests",
            "",
            "| Test ID | Affected installations |",
            "|---|---:|",
        ]
        lines.extend(
            f"| `{cell(name)}` | {count} |"
            for name, count in counts.most_common(SUMMARY_GROUPS)
        )
        return lines + [
            "",
            f"Showing {min(SUMMARY_GROUPS, len(counts))} of {len(counts)} distinct JUnit IDs.",
            "",
        ]
    lines = [
        "### Where tests failed",
        "",
        FAILURE_COUNTS,
        "",
        "| Location or test | Exception or outcome | Failure occurrences | Affected installations |",
        "|---|---|---:|---:|",
    ]
    for (location, kind, reason, matched), records in groups[:SUMMARY_GROUPS]:
        lines.append(
            f"| `{cell(location)}` | {cell(reason if matched else kind)} | {sum(map(len, records.values()))} | {len(records)} |"
        )
    return lines + [
        "",
        f"Showing {min(SUMMARY_GROUPS, len(groups))} of {len(groups)} groups. "
        "Expand an example below for the test, environment and traceback. "
        "See `technical.md` for all occurrences.",
        "",
        *dependency_distribution(report, groups[:SUMMARY_GROUPS]),
        *failure_examples(report, groups[:SUMMARY_GROUPS]),
    ]


def startup_diagnostics(jobs):
    """Show recurring startup exceptions separately from collected tests."""
    issues = Counter()
    for job in jobs:
        if job.get("stage") == "pytest" or not job.get("diagnostic"):
            continue
        stage = job.get("stage") or "Unknown stage"
        issues[stage, job["diagnostic"].splitlines()[0]] += 1
    return [
        f"- {count} x {cell(stage)} `{cell(message[:180])}`"
        for (stage, message), count in issues.most_common(3)
    ] + [""]


def dependency_distribution(report, groups):
    """Show observations by policy without claiming that a version caused them."""
    if report.get("selection") != "dependencies":
        return []
    policies = {
        (key, mode): job.get("policy") or "Unknown"
        for key, pair in report["targets"].items()
        for mode, job in pair.items()
    }
    columns = sorted(set(policies.values()))
    lines = [
        "#### Affected installations by policy",
        "",
        "| Location | " + " | ".join(map(cell, columns)) + " |",
        "|---|" + "---:|" * len(columns),
    ]
    for (location, kind, reason, matched), records in groups:
        counts = Counter(policies[target] for target in records)
        values = [str(counts[name]) if counts[name] else "-" for name in columns]
        label = f"`{cell(location)}` ({cell(reason if matched else kind)})"
        lines.append(f"| {label} | " + " | ".join(values) + " |")
    return lines + [
        "",
        "A dash means no recorded failure. The test may have been skipped or absent.",
        "",
    ]


def static_note(data):
    """Summarize recorded findings without guessing why a check failed."""
    if not data:
        return "See the static job log."
    counts = Counter(item["tool"] for item in data["findings"])
    notes = []
    if data["generated"]:
        notes.append(f"Generated files ({len(data['generated'])})")
    notes.extend(f"{cell(k)} ({v})" for k, v in sorted(counts.items()))
    return ", ".join(notes) or "See static findings below."


def pytest_overview(jobs, planned):
    """A missing report is different from a reported test failure."""
    received, failed = suite_counts(jobs)
    stages = {job.get("stage") for job in jobs}
    if failed or stages.intersection({"pytest", "pytest without test results"}):
        status = "FAIL"
    elif "pytest evidence" in stages or planned != received:
        status = "INCOMPLETE"
    else:
        status = "PASS"
    if planned is None:
        count = f"{received} suites returned results. Planned count unknown."
    else:
        count = f"{received} of {planned} suites returned results."
    if received:
        count += f" **{failed}** reported failures or errors."
    if "pytest without test results" in stages:
        count += " pytest failed before producing results."
    if "pytest evidence" in stages:
        count += " Missing or inconsistent test evidence."
    return status, count


def overview_rows(report, jobs, planned):
    """Distinguish completed checks from unavailable evidence."""
    rows = []
    for title, status in upstream_checks(report):
        if title in ("Planning", "CI checks") and status == "PASS":
            continue
        note = ""
        if title == "Static checks" and status == "FAIL":
            note = static_note(report.get("static"))
        rows.append((title, status, note))
    expected = report.get("expected", 0)
    if expected:
        passed = report["simulations"]
        status = "PASS" if passed == expected else "INCOMPLETE"
        if any(j.get("simulation") == "failed" for j in jobs):
            status = "FAIL"
        rows.append(("NumPy-only smoke test", status, f"{passed} / {expected} passed"))
    if planned or any(
        j.get("pytest") or j.get("stage") in ("pytest", "pytest without test results")
        for j in jobs
    ):
        rows.append(("pytest", *pytest_overview(jobs, planned)))

    return rows


def blocker_rows(report, jobs):
    """Include setup failures without counting them as failed tests."""
    rows = []
    stages = Counter(
        j["stage"]
        for j in jobs
        if j.get("status") == "failed"
        and j.get("stage")
        not in (None, "simulation", "pytest", "pytest without test results")
    )
    for stage, count in stages.most_common():
        noun = "installation" if count == 1 else "installations"
        rows.append((stage, "FAIL", f"{count} affected {noun}"))
    for name in ("setup", "download"):
        state = report["upstream"].get(name)
        if state and state != "success":
            rows.append(
                (name.capitalize(), "FAIL" if state == "failure" else state.upper(), "")
            )
    return rows


def results_overview(report, groups, jobs, planned):
    """Show the same sections in all workflows, including incomplete evidence."""
    lines = [
        "### Results at a glance",
        "",
        "| Section | Result | Notes |",
        "|---|---|---|",
    ]
    rows = overview_rows(report, jobs, planned) + blocker_rows(report, jobs)
    if not rows:
        rows.append(("CI", "INCOMPLETE", "No check results available."))
    for title, status, note in rows:
        lines.append(f"| **{cell(title)}** | **{cell(status)}** | {note} |")
    totals = Counter(report["pytest"])
    if totals["tests"]:
        passed = totals["tests"] - sum(
            totals[key] for key in ("failures", "errors", "skipped")
        )
        passed_text = f"{passed:,}" if passed >= 0 else "Unknown"
        lines.extend(
            [
                "",
                "| Test executions | Passed | Failed | Errors | Skipped |",
                "|---:|---:|---:|---:|---:|",
                f"| {totals['tests']:,} | {passed_text} | {totals['failures']:,} | "
                f"{totals['errors']:,} | {totals['skipped']:,} |",
            ]
        )
    if groups:
        noun = "group" if len(groups) == 1 else "groups"
        lines.extend(["", f"**{len(groups)} failure {noun}** by location and outcome."])
    return lines + [""]


def workflow_focus(report, selection):
    if selection == "release":
        decision = {
            "passed": "All planned CI checks passed. Publication is a separate decision.",
            "failed": "Release blocked by failed checks.",
            "incomplete": "Release readiness unknown because evidence is incomplete.",
        }
        return [
            "### Release readiness",
            "",
            decision.get(report["status"], "Review the recorded checks."),
            "",
            *coverage_summary(report, "dependencies"),
            "No comparison with the published release.",
            "",
        ]
    if selection not in ("health", "pr", "dependencies"):
        return []
    lines = coverage_summary(report, selection)
    if selection == "pr":
        lines.extend(
            ["No PR base comparison. This run cannot identify regressions.", ""]
        )
    return lines


def report_identity(report):
    """Keep local reports independent of the environment rendering them."""
    revision = cell(report["revision"] or "unknown")[:12]
    line = f"Commit `{revision}`"
    if report.get("ref"):
        line += f" - Ref `{cell(report['ref'])}`"
    if report.get("run_url"):
        label = f"Run #{report['run_number']} - attempt {report['run_attempt']}"
        line += f" - [{label}]({report['run_url']})"
    return line


def executive_summary(report):
    """All workflows share the same navigation and evidence, with one focus area."""
    selection = report.get("selection")
    title = WORKFLOW_NAMES.get(selection, "Nengo CI")
    jobs = [job for pair in report["targets"].values() for job in pair.values()]
    scope, planned = planned_scope(report)
    groups = failure_groups(report)
    checks = component_summary(report, jobs, planned)
    lines = [
        f"## {title} - {cell(report['status'].upper())}",
        "",
        report_identity(report),
        "",
        *results_overview(report, groups, jobs, planned),
        *overview(report),
    ]
    append_issues(report, lines)
    lines.extend(startup_diagnostics(jobs))
    lines.extend(workflow_focus(report, selection))
    lines.extend(frequent_failures(report, groups))
    static = report.get("static")
    if static:
        lines.extend(render_static(static, True, cell))
    lines.extend(["### Run details", ""])
    if checks:
        scope.extend(["| Component | Result |", "|---|---|"])
        scope.extend(f"| {cell(k)} | {cell(v)} |" for k, v in checks)
        scope.append("")
    if selection in ("health", "release"):
        scope.extend(health_summary(report))
    if scope:
        lines.extend(disclosure("Test plan and CI checks", scope))
    lines.extend(runtime_details(report))
    lines.extend(
        [
            "See `technical.md` for all failures, versions and replay commands. "
            "The evidence archive contains the original logs.",
            "",
        ]
    )
    return lines


def append_issues(report, lines):
    unavailable = Counter(
        item["reason"]
        for item in report.get("parity", {}).values()
        if item["status"] == "unavailable"
    )
    for reason, count in unavailable.items():
        lines.extend(
            [
                f"Source/wheel comparison unavailable for {count} target(s) ({cell(reason)}).",
                "",
            ]
        )

    for job, status in report["upstream"].items():
        if (
            job != "static"
            and status != "success"
            and (
                job not in MODES
                or not any(
                    pair.get(job, {}).get("status") != "passed"
                    for pair in report["targets"].values()
                )
            )
        ):
            lines.append(
                f"- **{cell(job)}** {cell(status)} - inspect the GitHub job log."
            )
    for issue in report["errors"]:
        lines.append(f"- **Report error** `{cell(issue)}`")
    for issue in report.get("run_errors", []):
        lines.append(f"- **Run error** `{cell(issue)}`")


def technical_overview(report):
    lines = ["### Validation overview", "", "| Component | Result |", "|---|---|"]
    for key, status in report["upstream"].items():
        lines.append(f"| {cell(key.capitalize())} | {cell(status)} |")
    lines.append(
        f"| NumPy-only smoke test | {report['simulations']} / {report['expected']} passed |"
    )
    stages = Counter(
        job.get("stage") or job["status"]
        for pair in report["targets"].values()
        for job in pair.values()
        if job["status"] != "passed"
    )
    lines.append("")
    lines.extend(
        f"- {cell(stage_label(stage))}: {count} affected installation(s)"
        for stage, count in stages.most_common()
    )
    return lines + [""]


def comparison_table(report):
    rows = []
    for target, pair in sorted(report.get("parity", {}).items()):
        if pair["status"] != "compared":
            rows.append(
                f"| `{cell(target)}` | {cell(pair['status'])} | - | - | - | - | - |"
            )
            continue
        values = [
            pair["matched"],
            len(pair["source_only"]),
            len(pair["wheel_only"]),
            len(pair["outcomes"]),
        ]
        for field in ("seed", "rc"):
            obs = pair[field]
            values.append(f"{len(obs['different'])} / {obs['observed_both']}")
        rows.append(f"| `{cell(target)}` | " + " | ".join(map(str, values)) + " |")
    if not rows:
        return []
    return [
        "### Source and wheel comparison",
        "",
        "Seed and configuration columns show differences / cases observed in both modes. Differences include one-sided captures. See `parity` in combined.json for individual IDs.",
        "",
        "| Target | Matched | Source only | Wheel only | Outcome differences | Seed | Configuration |",
        "|---|---:|---:|---:|---:|---:|---:|",
        *rows,
        "",
    ]


def render_checks(report, lines):
    groups, replay = group_failures(report)
    lines.extend(technical_overview(report))
    append_issues(report, lines)
    lines.extend(case_diagnostics(report))
    append_failure_details(lines, groups)
    lines.extend(render_static(report.get("static"), False, cell))
    lines.extend(["### Compatibility by environment", ""])
    lines.extend(version_tables(report))
    lines.extend(comparison_table(report))
    if report["observations"]:
        lines.extend(["<details><summary>Source and wheel differences</summary>", ""])
        lines.extend(f"- {cell(note)}" for note in report["observations"])
        lines.extend(["", "</details>", ""])
    return replay


def summary_commands(report):
    commands = []
    for key, pair in sorted(report["targets"].items()):
        for mode, job in pair.items():
            if report["status"] != "passed" and job["status"] == "passed":
                continue
            if job.get("reproduce"):
                commands.extend(
                    [
                        f"**{cell(key)} - {cell(mode)}**",
                        "",
                        "    " + " ".join(job["reproduce"].splitlines()),
                        "",
                    ]
                )
    return commands


def render(report, *, compact=False):
    """Use the same evidence for the GitHub summary and downloadable report."""
    totals = report["pytest"]
    lines = [
        f"## Nengo CI - {cell(report['status'].upper())}",
        "",
        report_identity(report),
        "",
        f"**{report['passed']} / {report['expected']} installations passed** | "
        f"{totals.get('failures', 0)} pytest failures | {totals.get('errors', 0)} errors | "
        f"{totals.get('skipped', 0):,} skipped | {totals.get('tests', 0)} pytest results",
        "",
    ]
    if compact:
        lines = executive_summary(report)
        replay = summary_commands(report)
    else:
        replay = render_checks(report, lines)
        lines.extend(
            [
                "",
                "<details><summary>Runtime results and stage times</summary>",
                "",
                f"| {RUNTIME_COLUMNS} | Result | Simulation | pytest | Runner time |",
                "|---|---|---|---|---|---|---|---|---|---:|",
            ]
        )
        commands, timings = installation_details(report, lines)
        if report["status"] == "passed":
            replay = commands
        if timings:
            lines.extend(
                [
                    "",
                    f"| {RUNTIME_COLUMNS} | Runtime install | Test deps | pytest |",
                    "|---|---|---|---|---|---|---:|---:|---:|",
                    *timings,
                ]
            )
        lines.extend(
            [
                "",
                "Times exclude shared build, snapshot, hosted setup and uploads.",
                "",
                "</details>",
            ]
        )
    if replay:
        lines.extend(
            [
                "",
                (
                    "<details><summary>Reproduce checks</summary>"
                    if report["status"] == "passed"
                    else "<details><summary>Reproduce affected checks</summary>"
                ),
                "",
                "Use the same OS and commit. Latest resolves packages again, so check versions against dependencies.txt.",
                "Extract the distributions artifact into `dist/` for commands using `--wheel`.",
                "",
                *replay,
                "</details>",
            ]
        )
    return "\n".join(lines) + "\n"


def exit_code(report, hosted):
    """Upstream jobs own validation failures. The summary job owns reporting failures."""
    if hosted and "failure" in report["upstream"].values():
        return int(
            bool(report["errors"])
            or report["upstream"].get("download", "success") != "success"
            or any(
                job["status"] == "missing"
                for pair in report["targets"].values()
                for job in pair.values()
            )
        )
    return int(report["status"] != "passed")


def installation_details(report, lines):
    replay, timings = [], []
    for key, pair in sorted(report["targets"].items()):
        for mode in MODES:
            if mode not in pair:
                continue
            job = pair[mode]
            p = job.get("pytest")
            counts = "-"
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
                status += " - " + job["stage"]
            seconds = job.get("seconds")
            stages = job.get("stages", {})
            sim = job.get("simulation", "-")
            dimensions = runtime_columns(key, mode, job)
            values = [
                *dimensions,
                status,
                sim,
                counts,
                f"{seconds:.1f}s" if seconds is not None else "-",
            ]
            lines.append("| " + " | ".join(map(cell, values)) + " |")
            label = cell(f"{key} - {mode}")
            if stages:
                timings.append(
                    "| "
                    + " | ".join(map(cell, dimensions))
                    + " | "
                    + " | ".join(
                        (
                            f"{stages[k]:.2f}s"
                            if isinstance(stages.get(k), (int, float))
                            else "-"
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
    return replay, timings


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
        # Setup exports its individual job outcomes for the existing report.
        setup = needs.pop("setup")
        outputs = setup.get("outputs", {})
        for name in ("plan", "infrastructure", "build"):
            needs[name] = {"result": outputs.get(name) or "unknown"}
        if setup["result"] != "success":
            needs["setup"] = setup
        matrix = outputs.get("matrix")
        try:
            plan = json.loads(matrix)["include"] if matrix else []
        except (ValueError, TypeError, KeyError):
            plan = []
        options.update(
            upstream={k: v["result"] for k, v in needs.items()},
            revision=os.environ["GITHUB_SHA"],
            digest=outputs.get("sha256"),
            plan=plan,
        )
        if os.environ.get("DOWNLOAD_RESULT", "success") != "success":
            options["upstream"]["download"] = os.environ["DOWNLOAD_RESULT"]
    report = collect(args.reports, **options)
    if args.github:
        report["selection"] = os.environ.get("CI_SELECTION")
        report["ref"] = os.environ.get("GITHUB_REF_NAME")
        report["run_number"] = int(os.environ["GITHUB_RUN_NUMBER"])
        report["run_attempt"] = int(os.environ["GITHUB_RUN_ATTEMPT"])
        report["run_url"] = (
            f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}"
            f"/actions/runs/{os.environ['GITHUB_RUN_ID']}"
        )
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "combined.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    (args.output / "technical.md").write_text(render(report), encoding="utf-8")
    md = render(report, compact=True)
    (args.output / "summary.md").write_text(md, encoding="utf-8")
    if args.github:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write(
                md
                if len(md.encode()) < 950000
                else md.splitlines()[0]
                + "\nDownload the combined report for details.\n"
            )
    print("CI summary:", report["status"], args.output)
    return exit_code(report, args.github)


if __name__ == "__main__":
    raise SystemExit(main())
