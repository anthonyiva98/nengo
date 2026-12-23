"""Extract evidence from existing NengoBones output without changing job outcomes."""

import json
import re
from collections import Counter


def generated(lines):
    """Read the per-file headings, leaving the full diffs in generation.log."""
    issues = []
    for name, line in zip(lines, lines[1:]):
        if name.startswith(" ") or not name.endswith(":"):
            continue
        if line.startswith("  Content does not match"):
            issues.append((name[:-1], "Content mismatch"))
        elif line.strip() == "File not found":
            issues.append((name[:-1], "Missing file"))
    return issues


def finding(line):
    """Recognize common tool messages. Keep unknown formats in the raw log."""
    match = re.match(r"^(.+?):(\d+):(?:\d+:)?\s+([A-Z]+\d+):? (.+)", line)
    if match:
        path, number, code, message = match.groups()
        return f"{path}:{number}", code, message
    match = re.match(r"^ERROR: (.+) Imports are incorrectly sorted", line)
    if match:
        return match[1], "", "Import order or formatting"
    if line.startswith("would reformat "):
        return line.removeprefix("would reformat "), "", "Formatting"
    return None


def lint(lines):
    tool = "unknown"
    issues, failed = [], []
    for line in lines:
        if line.startswith("$ ") and line[2:].strip():
            tool = line.split()[1]
        elif match := re.fullmatch(r"COMMAND '(.+)' FAILED", line):
            failed.append(match[1])
        elif match := re.match(r"^\d+: ([A-Z]+\d+) (.+)", line):
            # NengoBones invokes gitlint outside its normal command wrapper.
            issues.append(("gitlint", "Commit message", match[1], match[2]))
        elif item := finding(line):
            issues.append((tool, *item))
    return issues, failed


def read_static(root, revision):
    paths = list(root.rglob("static/status.json"))
    if not paths:
        return None
    if len(paths) != 1:
        raise ValueError("Expected one static report")
    folder = paths[0].parent
    status = json.loads(paths[0].read_text(encoding="utf-8"))
    if revision and status["revision"] != revision:
        raise ValueError("Static report revision mismatch")
    missing = []

    def read(name):
        path = folder / name
        if not path.is_file():
            missing.append(name)
            return []
        text = path.read_text(encoding="utf-8", errors="replace")
        return re.sub(r"\x1b\[[0-9;]*m", "", text).splitlines()

    files = generated(read("generation.log"))
    issues, failed = lint(read("static.log"))
    return dict(
        generation=status["generation_and_check"],
        script=status["static_script"],
        generated=[dict(path=p, issue=m) for p, m in files],
        findings=[dict(tool=t, path=p, code=c, message=m) for t, p, c, m in issues],
        failed_commands=failed,
        missing_logs=missing,
    )


def render_static(data, compact, cell):
    if not data:
        return []
    counts = Counter(item["tool"] for item in data["findings"])
    lines = [
        "<details><summary>Static findings</summary>",
        "",
        f"Generation and file checks: **{cell(data['generation'])}** / "
        f"Static script: **{cell(data['script'])}**",
        "",
    ]
    for name in data["missing_logs"]:
        lines.append(f"- Unavailable: `{cell(name)}`. See the Static checks job.")
    for item in data["generated"]:
        lines.append(f"- `{cell(item['path'])}` - {cell(item['issue'])}")
    for tool, count in sorted(counts.items()):
        lines.append(f"- {cell(tool)} ({count})")
    for tool in sorted(set(data["failed_commands"]) - counts.keys()):
        lines.append(f"- {cell(tool)} failed. See static.log for details.")
    if not compact and data["findings"]:
        lines.extend(["", "| Tool | Location | Code | Finding |", "|---|---|---|---|"])
        for item in data["findings"]:
            values = [cell(item[k]) for k in ("tool", "path", "code", "message")]
            lines.append("| `" + "` | `".join(values) + "` |")
    lines.extend(
        [
            "",
            "See the static folder in the evidence archive for captured output and file diffs.",
            "",
            "</details>",
            "",
        ]
    )
    return lines
