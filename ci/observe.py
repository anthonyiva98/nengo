"""Run isolated source and wheel tests under equivalent pytest settings."""

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class Observer:
    def __init__(self):
        self.cases = {}
        self.environment = {}
        self.errors = []

    def pytest_collection_finish(self, session):
        try:
            self.collect(session)
        except Exception as exc:
            self.errors.append(type(exc).__name__)

    def collect(self, session):
        config = session.config
        manager = config.pluginmanager
        self.environment = {
            "pytest": pytest.__version__,
            "ini": config.inipath.name if config.inipath else None,
            "ini_hash": fingerprint(dict(config.inicfg)),
            "plugins": sorted(
                dist.project_name + "==" + dist.version
                for _, dist in manager.list_plugin_distinfo()
            ),
        }
        # Compare actual IDs, including parameters, just as pytest-rng sees them.
        for item in session.items:
            self.cases[item.nodeid] = dict(key=item.nodeid, phases={})

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_fixture_setup(self, fixturedef, request):
        # Observe values on creation, before a dependent fixture can consume RNG draws.
        outcome = yield
        case = self.cases.get(request.node.nodeid)
        if case is None or outcome.excinfo is not None:
            return
        try:
            self.capture_fixture(case, fixturedef.argname, outcome)
        except Exception as exc:
            self.errors.append(type(exc).__name__)

    def capture_fixture(self, case, name, outcome):
        if name == "seed":
            case["seed"] = int(outcome.get_result())
        elif name == "rng":
            rng = outcome.get_result()
            if hasattr(rng, "get_state"):
                kind, keys, pos, cached, value = rng.get_state()
                case["rng"] = fingerprint([kind, keys.tolist(), pos, cached, value])
            else:
                case["rng_type"] = type(rng).__name__

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_call(self, item):
        # Compare all rc options without persisting local paths or custom values.
        rc = getattr(sys.modules.get("nengo"), "rc", None)
        if rc is None or item.nodeid not in self.cases:
            return
        try:
            settings = {s: dict(rc.items(s, raw=True)) for s in rc.sections()}
        except Exception as exc:
            self.errors.append(type(exc).__name__)
            return
        self.cases[item.nodeid]["rc"] = fingerprint(settings)

    def pytest_runtest_logreport(self, report):
        if report.nodeid in self.cases:
            self.cases[report.nodeid]["phases"][report.when] = [
                report.outcome,
                report.duration,
            ]


def wheel_options(checkout):
    """Give pytest the same package-relative node IDs and setup hooks as source."""
    # Pytest compares collection paths lexically, including Windows short names.
    # Resolve aliases only for the provenance check, never for rootdir or --ignore.
    package = Path(importlib.util.find_spec("nengo").origin).absolute().parent
    parents = package.resolve().parents
    if Path(sys.prefix).resolve() not in parents or checkout in parents:
        raise RuntimeError("Expected Nengo from the isolated wheel environment")
    # Import this file alone. Adding the checkout to sys.path could mask wheel defects.
    spec = importlib.util.spec_from_file_location(
        "nengo_ci_setup", checkout / "conftest.py"
    )
    setup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup)
    options = ["--rootdir", str(package.parent)]
    # These modules require repository assets (setup.py and example notebooks).
    for module in ("test_setup.py", "test_examples.py"):
        options.extend(["--ignore", str(package / "tests" / module)])
    return options, setup


if __name__ == "__main__":
    observer = Observer()
    argv = sys.argv[4:]
    plugins = [observer]
    if sys.argv[2] == "wheel":
        options, setup = wheel_options(Path(sys.argv[3]).resolve())
        argv = options + argv
        plugins.append(setup)
    status = pytest.main(argv, plugins=plugins)
    try:
        Path(sys.argv[1]).write_text(json.dumps(vars(observer)), encoding="utf-8")
    except OSError as exc:
        print("Could not save observations:", exc, file=sys.stderr)
    sys.exit(status)
