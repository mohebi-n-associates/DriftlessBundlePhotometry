"""Run Python's cycle collector on the GUI thread only.

Automatic collection runs on whichever thread happens to allocate when a threshold is
crossed, such as an acquisition worker loading a spool for NWB writing. If it then
frees a cycle holding Qt objects (an earlier window, its widgets, their handlers), Qt
destroys them off the GUI thread, which can deadlock or crash. CI showed exactly that:
a recording's worker in ``load_session_spool`` while the GUI thread never returned.

``install_main_thread_gc`` disables automatic collection and collects on a GUI-thread
timer instead, with the same per-generation thresholds (the approach of pyqtgraph's
``GarbageCollector``, written as a QObject so its timer connection is a QObject method).

Nothing can be collected while the GUI thread is stalled, and garbage from every
thread (the NWB writer's included) waits for it. So the collector notices a stall, by
its timer firing late, and then collects every generation at once rather than one
threshold at a time; ``stalls`` and ``longest_stall_s`` record what it saw. It also
collects every generation when a burst of allocations far outruns the thresholds,
instead of waiting for the oldest generation's count to catch up.
"""

from __future__ import annotations

import gc
import time
from collections.abc import Callable

from PySide6.QtCore import QCoreApplication, QObject, QTimer, Signal

INTERVAL_MS = 250
STALL_S = 2.0
"""A timer this late means the GUI thread was stalled; garbage piled up meanwhile."""
BURST_FACTOR = 50
"""Young objects past this many times the threshold collect every generation."""


class _MainThreadCollector(QObject):
    stalled = Signal(float)
    """The GUI thread was stalled this many seconds (emitted once it runs again)."""

    def __init__(self, parent: QObject, *, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(parent)
        self._thresholds = gc.get_threshold()
        self._clock = clock
        self._last_s = clock()
        self.stalls = 0
        self.longest_stall_s = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(INTERVAL_MS)
        self._timer.timeout.connect(self.collect)
        gc.disable()
        self._timer.start()

    def collect(self) -> None:
        """Collect each generation whose count passed its threshold, as gc would.

        After a stall, or a burst of allocations, collect every generation at once.
        """

        now = self._clock()
        late_s = now - self._last_s - INTERVAL_MS / 1000
        self._last_s = now
        count0, count1, count2 = gc.get_count()
        if late_s >= STALL_S:
            self.stalls += 1
            self.longest_stall_s = max(self.longest_stall_s, late_s)
            gc.collect(2)
            self.stalled.emit(late_s)
            return
        if count0 > BURST_FACTOR * self._thresholds[0]:
            gc.collect(2)
            return
        if count0 > self._thresholds[0]:
            gc.collect(0)
            if count1 > self._thresholds[1]:
                gc.collect(1)
                if count2 > self._thresholds[2]:
                    gc.collect(2)


def main_thread_collector() -> _MainThreadCollector | None:
    """The installed collector, if any."""

    app = QCoreApplication.instance()
    return None if app is None else app.findChild(_MainThreadCollector)


def install_main_thread_gc() -> bool:
    """Collect only on the GUI thread from now on; True if this call installed it.

    Call from the GUI thread once a QApplication exists. Later calls do nothing.
    """

    app = QCoreApplication.instance()
    if app is None:
        raise RuntimeError("install_main_thread_gc needs a running QApplication")
    if app.findChild(_MainThreadCollector) is not None:
        return False
    _MainThreadCollector(app)
    return True
