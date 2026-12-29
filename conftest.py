import pytest
from pytest_allclose import report_rmses

from nengo import Config, Network
from nengo.rc import rc


@pytest.fixture(autouse=True)
def check_context_balance():
    """Report context leaks on the test that left them behind."""
    before = [
        (owner, owner.context, tuple(owner.context)) for owner in (Network, Config)
    ]
    yield

    # The test's finalizers have run. Restore both stacks before reporting any
    # leaks so that later tests on this worker can still run independently.
    leaks = []
    for owner, stack, entries in before:
        name = f"{owner.__name__}.context"
        if getattr(owner, "context", None) is not stack:
            leaks.append(f"{name} stack replaced")
            owner.context = stack

        if len(stack) != len(entries):
            leaks.append(f"{name} depth {len(entries)} -> {len(stack)}")
        elif any(old is not new for old, new in zip(entries, stack)):
            leaks.append(f"{name} entries changed")
        else:
            continue

        stack.clear()
        for entry in entries:
            stack.append(entry)

    if leaks:
        pytest.fail(
            "Context leak after test cleanup - " + ", ".join(leaks), pytrace=False
        )


def pytest_runtest_setup(item):
    rc.reload_rc([])
    rc["decoder_cache"]["enabled"] = "False"
    rc["exceptions"]["simplified"] = "False"
    rc["nengo.Simulator"]["fail_fast"] = "True"
    rc["progress"]["progress_bar"] = "False"


def pytest_terminal_summary(terminalreporter):
    report_rmses(terminalreporter)
