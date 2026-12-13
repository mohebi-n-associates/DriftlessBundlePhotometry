"""The operator-visible error log, ``logs/dbf-errors.log`` in the settings folder."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

from driftless_photometry.settings import settings_root

from .background_io import write_in_background

ERROR_LOG_NAME = "dbf-errors.log"
ERROR_LOG_MAX_BYTES = 5_000_000
"""Past this size the log moves to ``dbf-errors.log.1`` (replacing an older one)."""


def error_log_path() -> Path:
    return settings_root() / "logs" / ERROR_LOG_NAME


def log_failure(title: str, traceback_text: str) -> Path:
    """Append one failure with its full traceback, off the calling thread.

    Returns the log it goes to. The time is taken now; the write happens on the
    background writer, so a slow Documents folder never freezes the window.
    """

    path = error_log_path()
    stamp = datetime.now(UTC).astimezone().isoformat(timespec="seconds")
    write_in_background(lambda: write_failure(path, stamp, title, traceback_text))
    return path


def write_failure(path: Path, stamp: str, title: str, traceback_text: str) -> Path | None:
    """Append one failure now; return the log, or None if unwritable.

    Never raises: a failure to log must not hide the failure being logged.
    """

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > ERROR_LOG_MAX_BYTES:
            os.replace(path, path.with_name(ERROR_LOG_NAME + ".1"))
        with path.open("a", encoding="utf-8") as log:
            log.write(f"=== {stamp} {title}\n{traceback_text.rstrip()}\n\n")
    except OSError:
        return None
    return path
