"""Run pytest with read-only observations in the target interpreter (Python 3.8+)."""

import hashlib
import json
from pathlib import Path
import sys

import pytest


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class Observer:
    def __init__(self):
        self.cases = {}
        self.settings = {}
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
            "conftests": sorted(
                (
                    Path(name).relative_to(config.rootpath).as_posix()
                    if config.rootpath in Path(name).parents
                    else Path(name).name
                )
                for name, plugin in manager.list_name_plugin()
                if plugin is not None and name.endswith("conftest.py")
            ),
        }
        # Preserve parameter IDs and class names. Never change pytest's own nodeid.
        package = (
            Path(sys.modules["nengo"].__file__).resolve().parent
            if "nengo" in sys.modules
            else None
        )
        for item in session.items:
            path = item.path.resolve()
            key = item.nodeid
            if package and package in path.parents:
                key = (
                    path.relative_to(package).as_posix()
                    + "::"
                    + item.nodeid.partition("::")[2]
                )
            self.cases[item.nodeid] = dict(key=key, phases={})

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
        # Snapshot every effective rc option after setup, once per distinct state.
        rc = getattr(sys.modules.get("nengo"), "rc", None)
        if rc is None or item.nodeid not in self.cases:
            return
        try:
            settings = {s: dict(rc.items(s, raw=True)) for s in rc.sections()}
        except Exception as exc:
            self.errors.append(type(exc).__name__)
            return
        key = fingerprint(settings)
        self.settings[key] = settings
        self.cases[item.nodeid]["rc"] = key

    def pytest_runtest_logreport(self, report):
        if report.nodeid in self.cases:
            self.cases[report.nodeid]["phases"][report.when] = [
                report.outcome,
                report.duration,
            ]


if __name__ == "__main__":
    observer = Observer()
    status = pytest.main(sys.argv[2:], plugins=[observer])
    try:
        Path(sys.argv[1]).write_text(json.dumps(vars(observer)), encoding="utf-8")
    except OSError as exc:
        print("Could not save observations:", exc, file=sys.stderr)
    sys.exit(status)
