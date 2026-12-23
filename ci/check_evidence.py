"""Index the files that will share one archive after the artifact wrapper is removed."""

import hashlib
import json
import sys
from pathlib import Path


def inventory(root):
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Unexpected symlink: {path}")
        if not path.is_file():
            continue
        # download-artifact creates one directory per temporary artifact.
        artifact, *parts = path.relative_to(root).parts
        if not parts or any(part.startswith(".") for part in parts):
            raise ValueError(f"Unexpected evidence path: {path}")
        key = "/".join(parts)
        if key in files:
            raise ValueError(f"Duplicate evidence path: {key}")
        with path.open("rb") as stream:
            files[key] = dict(
                artifact=artifact,
                bytes=path.stat().st_size,
                sha256=hashlib.file_digest(stream, "sha256").hexdigest(),
            )
    if not files:
        raise ValueError("No evidence to consolidate")
    return files


if __name__ == "__main__":
    files = inventory(Path(sys.argv[1]))
    report = Path(sys.argv[2])
    results = json.loads((report / "combined.json").read_text(encoding="utf-8"))
    if (
        results["upstream"].get("static") in ("success", "failure")
        and "static/status.json" not in files
    ):
        sys.exit("Static evidence missing. Retaining the individual uploads.")
    output = report / "evidence.json"
    output.write_text(json.dumps(files, indent=2) + "\n", encoding="utf-8")
    print(f"Indexed {len(files)} evidence files")
