"""Verify package provenance and dependency isolation inside the target venv.

The runner invokes this script after runtime installation and again after
installing Basic or Full dependencies. Keep imports compatible with the
oldest supported target and the NumPy-only runtime.
"""

import sys
from importlib.metadata import distributions
from pathlib import Path

import numpy

import nengo


def main(version, mode, root, pin, profile):
    """Fail if the interpreter, import location or packages violate the profile."""
    path = Path(nengo.__file__).resolve()
    print(sys.version, path, numpy.__version__)
    if version != "%d.%d" % sys.version_info[:2]:
        sys.exit("Unexpected Python version")
    if pin and numpy.__version__ != pin:
        sys.exit("Unexpected NumPy version")
    # Editable imports must come from the snapshot, wheel imports from the fresh venv.
    expected = Path(root) / "nengo" if mode == "source" else Path(sys.prefix)
    if expected.resolve() not in path.parents:
        sys.exit("Unexpected Nengo import location")
    installed = {dist.metadata["Name"].lower() for dist in distributions()}
    if profile == "runtime":
        # Python versions differ in which packaging tools they seed into a venv.
        extra = installed - {"nengo", "numpy", "pip", "setuptools", "wheel"}
    else:
        tools = {"pytest", "pytest-allclose", "pytest-rng", "pytest-plt", "matplotlib"}
        optional = {"scipy", "scikit-learn", "jupyter", "ipython"}
        required = tools if profile == "basic" else tools | optional
        missing = required - installed
        if missing:
            sys.exit("Missing dependencies in %s: %s" % (profile, sorted(missing)))
        extra = installed & optional if profile == "basic" else set()
    if extra:
        sys.exit("Unexpected dependencies in %s: %s" % (profile, sorted(extra)))


if __name__ == "__main__":
    main(*sys.argv[1:])
