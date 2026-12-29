import sys
from types import SimpleNamespace

import pytest

from nengo.utils.ipython import check_ipy_version


def test_check_ipy_version_missing(monkeypatch):
    # Force the import to fail even if another test already imported IPython.
    monkeypatch.setitem(sys.modules, "IPython", None)
    assert not check_ipy_version((5, 0))


@pytest.mark.parametrize(
    "version, expected", [((4, 9), False), ((5, 0), True), ((5, 1), True)]
)
def test_check_ipy_version(monkeypatch, version, expected):
    monkeypatch.setitem(sys.modules, "IPython", SimpleNamespace(version_info=version))
    assert check_ipy_version((5, 0)) is expected


def test_check_ipy_version_installed():
    ipython = pytest.importorskip("IPython")
    major, minor = ipython.version_info[:2]
    assert check_ipy_version((major, minor))
    assert not check_ipy_version((major + 1, 0))
