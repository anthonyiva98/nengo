"""Check the target interpreter, import location and installed dependencies."""

import sys
from importlib.metadata import distributions
from pathlib import Path

import nengo
import numpy


def main(version, mode, root, pin, profile):
    path = Path(nengo.__file__).resolve()
    print(sys.version, path, numpy.__version__)
    if version != "%d.%d" % sys.version_info[:2]:
        sys.exit("Unexpected Python version")
    if pin and numpy.__version__ != pin:
        sys.exit("Unexpected NumPy version")
    expected = Path(root) / "nengo" if mode == "source" else Path(sys.prefix)
    if expected.resolve() not in path.parents:
        sys.exit("Unexpected Nengo import location")
    installed = {dist.metadata["Name"].lower() for dist in distributions()}
    if profile == "runtime":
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
