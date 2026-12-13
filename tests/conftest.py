import faulthandler
import gc
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def isolate_operator_settings(monkeypatch, tmp_path) -> None:
    """Never let a test read or write the operator's real Documents settings."""

    monkeypatch.setenv("DBF_SETTINGS_DIR", str(tmp_path / "operator-settings"))


@pytest.fixture(autouse=True)
def cancel_stop_watchdog():
    """A stop watchdog's faulthandler timer is process-wide; never let it outlive a test."""

    yield
    faulthandler.cancel_dump_traceback_later()


@pytest.fixture(autouse=True)
def collect_garbage_between_tests():
    """Once a window is made, the app collects only on its GUI-thread timer, which runs
    only while Qt processes events; most tests never do. Collect on this thread (the GUI
    thread) after each test, so garbage does not pile up for the rest of the suite."""

    yield
    if not gc.isenabled():
        _collections[0] += 1
        gc.collect(2 if _collections[0] % 25 == 0 else 1)


_collections = [0]
