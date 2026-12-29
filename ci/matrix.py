"""Plan compatibility jobs from matrix.toml using Python 3.11 or newer.

The runner imports this module. Invoke it directly to preview targets,
export a GitHub Actions matrix or refresh the compatibility tables.
"""

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

CI = Path(__file__).resolve().parent
PROFILES = ("runtime", "basic", "full")
STRATEGIES = ("reference", "numpy-floor", "latest", "latest-extras")
WORKFLOWS = ("pr", "health", "release", "dependencies")
SELECTIONS = WORKFLOWS + ("smoke", "quick", "extended", "all", "experimental")
SYSTEMS = ("linux", "windows", "macos")
TOOLS = ("pytest", "matplotlib", "scipy", "scikit-learn")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def version(value):
    require(
        isinstance(value, str) and re.fullmatch(r"\d+\.\d+\.\d+", value),
        f"Expected a three-part version, got {value!r}",
    )
    return tuple(map(int, value.split(".")))


def expand_pins(data):
    supported = data["python"]
    legacy = data["experimental"]
    require(
        not supported.keys() & legacy.keys(), "Experimental and regular rows overlap"
    )
    for py in [*supported, *legacy]:
        require(re.fullmatch(r"3\.\d+", py), f"Invalid interpreter {py}")
    for pin in legacy.values():
        version(pin)
    defaults = data["reference_tools"]
    require(set(defaults) == set(TOOLS), "Check reference tool names")
    for pin in defaults.values():
        version(pin)
    for py, overrides in supported.items():
        # Expand defaults here so planning and README generation use the same pins.
        pins = defaults | overrides
        require(
            set(pins) == {"min_numpy", "reference_numpy", *TOOLS},
            f"Check keys for {py}",
        )
        for pin in pins.values():
            version(pin)
        require(
            version(pins["min_numpy"]) <= version(pins["reference_numpy"]),
            f"Invalid NumPy range for {py}",
        )
        supported[py] = pins
    return supported


def load(path=CI / "matrix.toml"):
    """Validate the configuration and check each default plan for conflicts."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    supported = expand_pins(data)
    for name, allowed in (
        ("platforms", SYSTEMS),
        ("quick", supported),
        ("extended", supported),
    ):
        values = data[name]
        require(
            isinstance(values, list)
            and values
            and len(set(values)) == len(values)
            and set(values) <= set(allowed),
            f"Invalid or duplicate {name} values",
        )
    require(
        "linux" in data["platforms"] and data["reference"] in supported,
        "Invalid reference target",
    )
    for item in data["boundary"]:
        require(
            item["python"] in supported
            and item["profile"] in PROFILES
            and item["reason"],
            "Invalid boundary",
        )
        if item["numpy"] != "min_numpy":
            floor = supported[item["python"]]["min_numpy"]
            require(
                version(item["numpy"]) >= version(floor), "Boundary below NumPy floor"
            )
    for rule in data.get("constraint", []):
        require(
            rule["python"] in supported
            and rule["os"] in data["platforms"]
            and rule["profile"] in PROFILES
            and rule["reason"]
            and re.fullmatch("[a-z0-9]+(-[a-z0-9]+)*", rule["package"]),
            "Invalid constraint",
        )
        version(rule["version"])
    for selection in SELECTIONS:
        plan(data, selection)
    return data


def target(data, py, system, profile, strategy="reference", numpy=None, reason="base"):
    """Resolve one profile into package pins, including platform constraints."""
    require(
        system in data["platforms"] and profile in PROFILES and strategy in STRATEGIES,
        "Invalid target",
    )
    require(py in data["python"], f"Python {py} is experimental or undefined")
    pins = data["python"][py]
    # An explicit NumPy pin takes precedence. Latest lets pip resolve it.
    chosen = (
        numpy
        or {
            "numpy-floor": pins["min_numpy"],
            "latest-extras": None,
            "reference": pins["reference_numpy"],
            "latest": None,
        }[strategy]
    )
    constraints = {}
    if chosen:
        version(chosen)
        constraints["numpy"] = chosen
    # Keep the test driver stable while probing the floor or optional packages.
    if strategy in ("numpy-floor", "latest-extras") and profile != "runtime":
        constraints["pytest"] = pins["pytest"]
    if strategy == "reference" and profile != "runtime":
        for name in (TOOLS if profile == "full" else TOOLS[:2]):
            constraints[name] = pins[name]
    for rule in data.get("constraint", []):
        if (py, system, profile) == (rule["python"], rule["os"], rule["profile"]):
            name = rule["package"]
            require(
                constraints.setdefault(name, rule["version"]) == rule["version"],
                f"Conflicting {name} constraint",
            )
    return dict(python=py, os=system, profile=profile, pins=constraints, reason=reason)


def workflow_plan(data, selection):
    """Reuse the existing rows. A release includes dependency checks exactly once."""

    def hosted(name, strategy="reference"):
        return [
            row
            for row in plan(data, name, strategy)
            if row["os"] in ("linux", "windows")
        ]

    if selection == "pr":
        return hosted("quick")
    reference = hosted("all")
    if selection == "health":
        return [
            row
            for row in reference
            if row["os"] == "linux" or row["python"] in data["quick"]
        ]
    # Fixed boundaries are already in the release reference plan.
    discovery = [
        row
        for strategy in ("numpy-floor", "latest")
        for row in hosted("quick", strategy)
    ]
    # Pair discovery with a known pytest on the reference interpreter.
    discovery.extend(
        row
        for row in hosted("all", "latest-extras")
        if row["os"] == "linux"
        and row["python"] == data["reference"]
        and not row.get("boundary")
    )
    if selection == "release":
        rows = reference + discovery
    else:
        rows = [row for row in reference if row.get("boundary")] + discovery
    require(len({row["job"] for row in rows}) == len(rows), "Duplicate workflow job")
    return rows


def plan(data, selection, strategy="reference"):
    """Expand one selection into the same job records for local and hosted runs."""
    if selection in WORKFLOWS:
        require(
            strategy == "reference", "Workflow selections define their own versions"
        )
        return workflow_plan(data, selection)
    if selection == "smoke":
        rows = [
            r
            for r in plan(data, "all", strategy)
            if r["python"] == data["reference"]
            and r["profile"] == "full"
            and r["reason"] == "base"
        ]
        require(
            [row["os"] for row in rows] == data["platforms"],
            "Expected one reference target per platform",
        )
        return rows
    if selection == "experimental":
        return [
            dict(
                python=py,
                os="linux",
                profile="runtime",
                pins={"numpy": np},
                reason="Blocked by Requires-Python"
                + (" and NumPy floor" if py == "3.5" else ""),
                blocked=True,
            )
            for py, np in data["experimental"].items()
        ]
    versions = data["python"] if selection == "all" else data[selection]
    rows = [
        target(data, py, system, "full", strategy)
        for py in versions
        for system in data["platforms"]
    ]
    rows.append(
        target(
            data,
            data["reference"],
            "linux",
            "basic",
            strategy,
            reason="Optional dependency fallback",
        )
    )
    if selection in ("extended", "all"):
        for item in data["boundary"]:
            py = item["python"]
            # A boundary can name a per-Python field or give an exact version.
            pin = data["python"][py].get(item["numpy"], item["numpy"])
            row = target(
                data, py, "linux", item["profile"], "reference", pin, item["reason"]
            )
            row["boundary"] = True
            rows.append(row)
    seen = set()
    unique = []
    for row in rows:
        key = (
            row["python"],
            row["os"],
            row["profile"],
            tuple(sorted(row["pins"].items())),
        )
        if key in seen and strategy != "reference":
            continue
        require(key not in seen, f"Duplicate target {key}")
        seen.add(key)
        numpy = row["pins"].get("numpy", "latest")
        # Boundary rows retain reference tool pins even in discovery plans.
        suffix = strategy
        if row.get("boundary"):
            suffix = "reference"
        row["policy"] = suffix
        row["job"] = (
            f"{row['os']}-py{row['python']}-{row['profile']}-np{numpy}-{suffix}"
        )
        unique.append(row)
    require(len({r["job"] for r in unique}) == len(unique), "Ambiguous job IDs")
    return unique


def table(header, rows):
    def line(values):
        return "| " + " | ".join(str(v).replace("|", "\\|") for v in values) + " |"

    return "\n".join(
        [line(header), line(["---"] * len(header)), *(line(row) for row in rows)]
    )


def summary(data):
    rows = [
        [py, "Blocked runtime", "—", np, "—", "—", "—", "—"]
        for py, np in data["experimental"].items()
    ]
    for py, pins in data["python"].items():
        rows.append(
            [
                py,
                "Full",
                *(
                    pins[k]
                    for k in (
                        "min_numpy",
                        "reference_numpy",
                        *TOOLS,
                    )
                ),
            ]
        )
    sections = [
        table(
            [
                "Python",
                "Target",
                "NumPy floor",
                "NumPy ref",
                "pytest",
                "Matplotlib",
                "SciPy",
                "scikit-learn",
            ],
            rows,
        )
    ]
    counts = []
    for name in WORKFLOWS:
        rows = plan(data, name)
        versions = [py for py in data["python"] if any(r["python"] == py for r in rows)]
        counts.append([name, ", ".join(versions), len(rows), 2 * len(rows)])
    for name in ("smoke", "quick", "extended", "all"):
        total = len(plan(data, name))
        versions = {"smoke": [data["reference"]], "all": data["python"]}.get(
            name, data.get(name)
        )
        counts.append([name, ", ".join(versions), total, 2 * total])
    sections.append(
        table(["Selection", "Python versions", "Jobs", "Installations"], counts)
    )
    sections.append(
        table(
            ["Linux check", "Python", "Profile", "NumPy"],
            [
                [r["reason"], r["python"], r["profile"], r["pins"]["numpy"]]
                for r in plan(data, "all")
                if r["reason"] != "base"
            ],
        )
    )
    return "\n\n".join(sections)


def docs(data, update, path=CI / "README.md"):
    """Check or replace only the marked compatibility tables in the README."""
    start, end = "<!-- matrix:start -->", "<!-- matrix:end -->"
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    require(
        text.count(start) == text.count(end) == 1
        and text.index(start) < text.index(end),
        "Invalid README markers",
    )
    nl = "\r\n" if "\r\n" in text else "\n"
    new = (
        text.split(start)[0]
        + start
        + nl * 2
        + summary(data).replace("\n", nl)
        + nl * 2
        + end
        + text.split(end)[1]
    )
    if new != text:
        require(update, "Stale README. Run py -3.13 ci/matrix.py --update-docs")
        path.write_bytes(new.encode("utf-8"))


def main():
    """Print the selected jobs or perform a documentation operation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", choices=SELECTIONS, default="quick")
    parser.add_argument("--versions", choices=STRATEGIES, default="reference")
    parser.add_argument(
        "--format", choices=["table", "markdown", "json"], default="table"
    )
    parser.add_argument(
        "--os", choices=SYSTEMS, action="append", help="Repeat to include multiple OSes"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check-docs", action="store_true")
    group.add_argument("--update-docs", action="store_true")
    args = parser.parse_args()
    data = load()
    if args.check_docs or args.update_docs:
        docs(data, args.update_docs)
        print("Matrix and README agree.")
        return
    rows = [
        r
        for r in plan(data, args.selection, args.versions)
        if not args.os or r["os"] in args.os
    ]
    require(rows, "No matching targets")
    if args.format == "json":
        require(
            not any(r.get("blocked") for r in rows),
            "Experimental targets are preview only",
        )
        print(json.dumps({"include": rows}, separators=(",", ":")))
    elif args.format == "markdown":
        print(
            table(
                ["Job", "OS", "Python", "Profile", "Pins", "Purpose"],
                [
                    [
                        r.get("job", "blocked"),
                        r["os"],
                        r["python"],
                        r["profile"],
                        str(r["pins"]),
                        r["reason"],
                    ]
                    for r in rows
                ],
            )
        )
    else:
        for r in rows:
            print(
                r.get("job", "blocked"),
                r["os"].ljust(8),
                r["python"].ljust(5),
                r["profile"].ljust(8),
                r["reason"],
                r["pins"],
            )
        print(len(rows), "targets")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError) as exc:
        sys.exit(f"Matrix error: {exc}")
