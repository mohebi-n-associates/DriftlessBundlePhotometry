"""Small file writes off the GUI thread, one at a time and in order.

The error log and the display preferences live in the operator's Documents folder,
which is often on OneDrive or a network share; a write there can block for seconds.
The window hands such writes to one background thread instead, so a slow folder never
freezes the display. Writes run in the order submitted, and pending ones finish before
the process exits. Each task must not raise; one that does is skipped.
"""

from __future__ import annotations

import atexit
import contextlib
import queue
import threading
from collections.abc import Callable

FLUSH_TIMEOUT_S = 5.0


class BackgroundWriter:
    def __init__(self) -> None:
        self._queue: queue.Queue[Callable[[], object]] = queue.Queue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def submit(self, task: Callable[[], object]) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._run, name="dbf-background-writes", daemon=True
                )
                self._thread.start()
        self._queue.put(task)

    def flush(self, timeout_s: float = FLUSH_TIMEOUT_S) -> bool:
        """Wait until every write submitted so far has run; False on timeout."""

        with self._lock:
            idle = self._thread is None
        if idle:
            return True
        done = threading.Event()
        self.submit(done.set)
        return done.wait(timeout_s)

    def _run(self) -> None:
        while True:
            task = self._queue.get()
            with contextlib.suppress(Exception):
                task()


_writer = BackgroundWriter()


def write_in_background(task: Callable[[], object]) -> None:
    """Run a small file write on the background writer thread."""

    _writer.submit(task)


def flush_background_writes(timeout_s: float = FLUSH_TIMEOUT_S) -> bool:
    """Wait for pending writes, as before reading what they wrote; False on timeout."""

    return _writer.flush(timeout_s)


atexit.register(flush_background_writes)
