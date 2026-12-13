import gc

from driftless_photometry.gui.background_io import flush_background_writes
from driftless_photometry.gui.gc_thread import (
    BURST_FACTOR,
    INTERVAL_MS,
    STALL_S,
    _MainThreadCollector,
    install_main_thread_gc,
    main_thread_collector,
)


def test_collection_runs_on_the_gui_thread_timer(qtbot, monkeypatch) -> None:
    install_main_thread_gc()
    assert not gc.isenabled()  # never on an arbitrary allocating thread
    assert install_main_thread_gc() is False  # installed once per application
    collector = main_thread_collector()
    assert isinstance(collector, _MainThreadCollector)
    threshold = gc.get_threshold()[0]

    collected = []
    monkeypatch.setattr(gc, "collect", lambda generation=2: collected.append(generation) or 0)
    monkeypatch.setattr(gc, "get_count", lambda: (threshold + 1, 10**6, 10**6))
    collector.collect()
    assert collected == [0, 1, 2]
    collected.clear()
    monkeypatch.setattr(gc, "get_count", lambda: (0, 0, 0))
    collector.collect()
    assert collected == []


def _collector(qtbot, monkeypatch):
    from PySide6.QtCore import QObject

    now = [100.0]
    parent = QObject()
    collector = _MainThreadCollector(parent, clock=lambda: now[0])
    collector._timer.stop()  # driven by hand below
    collected: list[int] = []
    monkeypatch.setattr(gc, "collect", lambda generation=2: collected.append(generation) or 0)
    return collector, now, collected, parent


def test_a_stalled_gui_thread_is_counted_and_everything_collected(qtbot, monkeypatch) -> None:
    collector, now, collected, _parent = _collector(qtbot, monkeypatch)
    monkeypatch.setattr(gc, "get_count", lambda: (5, 0, 0))  # below every threshold

    now[0] += INTERVAL_MS / 1000  # on time
    collector.collect()
    assert collected == [] and collector.stalls == 0

    now[0] += INTERVAL_MS / 1000 + STALL_S + 3.0  # the event loop was stuck
    collector.collect()
    assert collected == [2]
    assert collector.stalls == 1
    assert collector.longest_stall_s >= STALL_S + 3.0


def test_an_allocation_burst_collects_every_generation(qtbot, monkeypatch) -> None:
    collector, now, collected, _parent = _collector(qtbot, monkeypatch)
    burst = BURST_FACTOR * gc.get_threshold()[0] + 1
    monkeypatch.setattr(gc, "get_count", lambda: (burst, 0, 0))

    now[0] += INTERVAL_MS / 1000
    collector.collect()

    assert collected == [2]
    assert collector.stalls == 0


def test_a_long_stall_reaches_the_error_log(qtbot, tmp_path) -> None:
    from driftless_photometry.gui.error_log import error_log_path
    from driftless_photometry.gui.main_window import GUI_STALL_LOG_S, MainWindow

    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)
    collector = main_thread_collector()

    collector.stalled.emit(STALL_S + 0.5)  # short: not logged
    assert not error_log_path().exists()
    collector.stalled.emit(GUI_STALL_LOG_S + 2.0)

    flush_background_writes()  # the log is written off the GUI thread
    log = error_log_path().read_text(encoding="utf-8")
    assert "Window unresponsive" in log and f"{GUI_STALL_LOG_S + 2.0:.1f} s" in log
