"""Check the actual build outputs before uploading or installing them."""

import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath


def check_dist(directory):
    """Require one sdist and wheel, each free of the repository CI directory."""
    (sdist,) = directory.glob("*.tar.gz")
    (wheel,) = directory.glob("*.whl")
    with tarfile.open(sdist) as archive:
        # A source archive wraps the project in a name-version directory.
        for member in archive:
            parts = PurePosixPath(member.name).parts
            if "ci" in parts[:2]:
                raise ValueError(f"{sdist.name} contains CI files: {member.name}")
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            if PurePosixPath(name).parts[:1] == ("ci",):
                raise ValueError(f"{wheel.name} contains CI files: {name}")
    print("Checked", wheel.name, sdist.name, flush=True)
    return wheel


if __name__ == "__main__":
    check_dist(Path(sys.argv[1]))
