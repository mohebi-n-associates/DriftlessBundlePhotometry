"""GUI application bootstrap."""

from __future__ import annotations

import sys
import traceback
import weakref
from pathlib import Path
from typing import cast

from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication

from .branding import logo_path
from .main_window import MainWindow


def run_gui(
    *,
    output_directory: Path,
    default_duration_s: float = 5.0,
    default_fibers: int = 3,
    default_raw: bool = False,
    demo: bool = False,
) -> int:
    _set_windows_app_id()
    app = cast(QApplication, QApplication.instance() or QApplication(sys.argv))
    app.setApplicationName("Driftless Bundle Photometry")
    app.setApplicationDisplayName("Driftless Bundle Photometry")
    with logo_path() as icon_path:
        # Load the pixels now; the path may be temporary when running from a zip/bundle.
        icon = QIcon(QPixmap(str(icon_path)))
    app.setWindowIcon(icon)
    window = MainWindow(
        output_directory=output_directory,
        default_duration_s=default_duration_s,
        default_fibers=default_fibers,
        default_raw=default_raw,
        default_system="rwd",
        auto_check_devices=True,
        demo_only=demo,
        check_updates_at_startup=True,
        confirm_close_while_recording=True,
    )
    window.show()
    install_error_hook(window)
    return app.exec()


def install_error_hook(window: MainWindow) -> None:
    """Log uncaught exceptions to ``logs/dbf-errors.log`` and say so in the window.

    The packaged app has no console, so an exception raised inside a Qt slot was
    printed to nowhere and the operator saw only a display that stopped updating.
    The window is held weakly so the hook never keeps it alive.
    """

    window_ref = weakref.ref(window)
    previous = sys.excepthook

    def hook(exc_type, exc_value, exc_traceback) -> None:
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
        target = window_ref()
        if target is not None:
            target._log_failure("Unexpected error", text)
            target.statusBar().showMessage(
                f"Unexpected error: {exc_value!s:.120} (details in logs/dbf-errors.log)"
            )
        previous(exc_type, exc_value, exc_traceback)

    sys.excepthook = hook


WINDOWS_APP_ID = "DriftlessBundlePhotometry.DBF"
"""Windows taskbar identity. Without one, Windows groups DBF under python.exe and shows
Python's icon instead of the window icon."""


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WINDOWS_APP_ID)
    except (AttributeError, OSError):
        pass  # the taskbar falls back to the interpreter's icon; nothing else changes
