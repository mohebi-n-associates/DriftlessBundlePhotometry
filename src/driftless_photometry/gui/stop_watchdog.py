"""Diagnose a stop that never reaches saving.

On 2026-11-28 a recording's stop froze after the hardware had stopped and every
frame was on disk, but before saving began; the window waited for three days and
the cause could not be read from the running process. When armed at a stop, this
watchdog asks ``faulthandler`` to write every thread's stack to a file if the stop
is still pending after a timeout. ``faulthandler`` dumps from its own native thread,
so it works even when the freeze is inside a C extension that holds the GIL, such
as a camera SDK. A stop that reaches saving in time disarms it and the file is
removed.

It is armed for every stop, not only the operator's: also when a preview or recording
reaches its time limit and stops by itself, and while saving, where each step of
progress re-arms it, so a writer that stops making progress is dumped too. Dump files
have unique names, and only the newest ``KEEP_DUMPS`` are kept.
"""

from __future__ import annotations

import contextlib
import faulthandler
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import IO

STOP_WATCHDOG_S = 60.0
"""Seconds from a stop request to saving (or the end of a preview) before a dump."""

SAVING_WATCHDOG_S = 15 * 60.0
"""Seconds saving may go without progress (one ROI file's step) before a dump."""

KEEP_DUMPS = 20
"""Dump files kept in the log folder; older ones are deleted when a new one starts."""

_PREFIX = "stop-watchdog-"


class StopWatchdog:
    """One process-wide stop watchdog; ``faulthandler`` allows a single timer."""

    def __init__(self, log_dir: Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self._log_dir = log_dir
        self._clock = clock or (lambda: datetime.now(UTC).astimezone())
        self._file: IO[str] | None = None
        self._path: Path | None = None
        self._armed_at: datetime | None = None
        self._timeout_s = 0.0

    @property
    def armed(self) -> bool:
        return self._file is not None

    @property
    def path(self) -> Path | None:
        """The dump file while armed, or the kept file after an overdue stop."""

        return self._path

    def arm(
        self,
        operation: str,
        timeout_s: float = STOP_WATCHDOG_S,
        *,
        detail: str = "",
        headline: str | None = None,
        waiting_for: str = "the stop had not reached saving",
    ) -> Path | None:
        """Start the timer; return the dump file, or None if it could not be created."""

        self.disarm(keep=False)
        now = self._clock()
        headline = headline or f"Stop of {operation} requested."
        try:
            self._log_dir.mkdir(parents=True, exist_ok=True)
            self._remove_old_dumps()
            path, handle = self._create(now)
            handle.write(
                f"=== {now.isoformat(timespec='seconds')} {headline}\n"
                f"If {waiting_for} after {timeout_s:g} s, every thread's "
                "stack follows (most recent call first).\n"
            )
            if detail:
                handle.write(detail.rstrip() + "\n")
            handle.flush()
            faulthandler.dump_traceback_later(timeout_s, repeat=False, file=handle, exit=False)
        except (OSError, ValueError, RuntimeError):
            return None
        self._file, self._path, self._armed_at, self._timeout_s = handle, path, now, timeout_s
        return path

    def _create(self, now: datetime) -> tuple[Path, IO[str]]:
        """A new dump file: re-arming within a second must not reuse a kept dump."""

        stem = f"{_PREFIX}{now:%Y%m%d-%H%M%S}"
        for attempt in range(1, 1000):
            path = self._log_dir / (f"{stem}.txt" if attempt == 1 else f"{stem}-{attempt}.txt")
            try:
                return path, path.open("x", encoding="utf-8")
            except FileExistsError:
                continue
        raise OSError(f"no free stop-watchdog file name for {stem}")

    def _remove_old_dumps(self) -> None:
        dumps = sorted(self._log_dir.glob(f"{_PREFIX}*.txt"), key=_modified)
        for path in dumps[: max(0, len(dumps) - (KEEP_DUMPS - 1))]:
            with contextlib.suppress(OSError):
                path.unlink()

    def disarm(self, *, keep: bool) -> Path | None:
        """Cancel the timer; delete the file unless ``keep``. Returns a kept file."""

        if self._file is None:
            return self._path if keep else None
        faulthandler.cancel_dump_traceback_later()
        handle, path = self._file, self._path
        self._file = None
        try:
            if keep:
                handle.write(f"=== {self._clock().isoformat(timespec='seconds')} watchdog closed\n")
            handle.close()
        except OSError:
            pass
        if keep:
            return path
        if path is not None:
            with contextlib.suppress(OSError):
                path.unlink()
        self._path = None
        return None


def _modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0
