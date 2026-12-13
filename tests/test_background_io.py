"""Small file writes run off the GUI thread, in order, and are flushed before reading."""

from __future__ import annotations

import threading

from driftless_photometry.gui import error_log
from driftless_photometry.gui.background_io import (
    BackgroundWriter,
    flush_background_writes,
)
from driftless_photometry.gui.preferences import load_preference, save_preference
from driftless_photometry.gui.theme import load_theme, save_theme


def test_writes_run_on_another_thread_in_order() -> None:
    writer = BackgroundWriter()
    seen: list[tuple[int, str]] = []
    for index in range(20):
        writer.submit(lambda i=index: seen.append((i, threading.current_thread().name)))

    assert writer.flush(5.0)
    assert [i for i, _ in seen] == list(range(20))
    assert {name for _, name in seen} == {"dbf-background-writes"}


def test_a_slow_folder_does_not_block_the_caller() -> None:
    writer = BackgroundWriter()
    release = threading.Event()
    writer.submit(lambda: release.wait(5))

    # The caller returns at once; only an explicit flush waits for the write.
    assert writer.flush(0.05) is False
    release.set()
    assert writer.flush(5.0)


def test_a_failing_write_does_not_stop_later_ones() -> None:
    writer = BackgroundWriter()
    done: list[str] = []

    def fail() -> None:
        raise OSError("share disconnected")

    writer.submit(fail)
    writer.submit(lambda: done.append("later"))
    assert writer.flush(5.0) and done == ["later"]


def test_a_flush_with_nothing_submitted_returns_at_once() -> None:
    assert BackgroundWriter().flush(0.0)


def test_error_log_and_preferences_are_written_in_the_background(monkeypatch) -> None:
    calls: list[str] = []
    original = error_log.write_failure

    def write_failure(*args):
        calls.append(threading.current_thread().name)
        return original(*args)

    monkeypatch.setattr(error_log, "write_failure", write_failure)

    path = error_log.log_failure("Preview failed", "Traceback: no camera frame")
    save_preference("check_updates_at_startup", False)
    save_theme("light")

    # Reading flushes this session's own saves first.
    assert load_preference("check_updates_at_startup", True) is False
    assert load_theme() == "light"
    flush_background_writes()
    assert "no camera frame" in path.read_text(encoding="utf-8")
    assert calls == ["dbf-background-writes"]
