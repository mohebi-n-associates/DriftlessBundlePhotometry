"""Checking for a newer DBF release, and telling the operator.

The check runs on its own thread and reports back on the GUI thread. At startup it is
quiet unless an update exists, and never interrupts a running operation with a window;
the Check for updates… button always answers. The operator can switch the startup
check off from the answer's window.
"""

from __future__ import annotations

import threading
import weakref
from collections.abc import Callable
from contextlib import suppress
from types import MethodType

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QLabel, QMessageBox, QPushButton, QWidget

from driftless_photometry.updates import (
    RELEASES_URL,
    UPGRADE_COMMAND,
    UpdateCheck,
    check_for_update,
)

from .preferences import CHECK_UPDATES_AT_STARTUP, load_preference, save_preference

UPDATE_CHECK_DELAY_MS = 3000
"""Startup update check runs this long after the window opens, off the GUI thread."""


class _UpdateRelay(QObject):
    """Carries an update check's result from its thread to the GUI thread (queued)."""

    checked = Signal(object, bool)


def _run_update_check(relay: _UpdateRelay, manual: bool) -> None:
    result = check_for_update()
    # RuntimeError: the window closed while the check ran.
    with suppress(RuntimeError):
        relay.checked.emit(result, manual)


def _weak(function: Callable) -> Callable[[], Callable | None]:
    return weakref.WeakMethod(function) if isinstance(function, MethodType) else (lambda: function)


class UpdatePrompt(QObject):
    """Runs update checks for one window and shows their answers."""

    def __init__(
        self,
        window: QWidget,
        *,
        button: QPushButton,
        badge: QLabel,
        busy: Callable[[], bool],
        status: Callable[[str], None],
    ) -> None:
        super().__init__(window)
        self._window = window
        self._button = button
        self._badge = badge
        self._busy = _weak(busy)
        self._status = _weak(status)
        self._relay = _UpdateRelay(self)
        self._relay.checked.connect(self._on_checked)
        self._running = False
        self._download_button: QPushButton | None = None
        self.box: QMessageBox | None = None
        self.startup_checkbox: QCheckBox | None = None
        self.last_check: UpdateCheck | None = None

    def check_at_startup(self) -> None:
        """Check once, shortly after the window opens, if the operator has not opted out."""

        if load_preference(CHECK_UPDATES_AT_STARTUP, True):
            QTimer.singleShot(UPDATE_CHECK_DELAY_MS, self._check_quietly)

    def check(self) -> None:
        """Look for a newer release now and always report the answer."""

        self._start(manual=True)

    def _check_quietly(self) -> None:
        self._start(manual=False)

    def _start(self, *, manual: bool) -> None:
        if self._running:
            return
        self._running = True
        self._button.setEnabled(False)
        self._button.setText("Checking for updates…")
        relay = self._relay  # the thread holds the relay only, never the window
        threading.Thread(
            target=_run_update_check, args=(relay, manual), name="dbf-update-check", daemon=True
        ).start()

    def _on_checked(self, result: UpdateCheck, manual: bool) -> None:
        self._running = False
        self._button.setEnabled(True)
        self._button.setText("Check for updates…")
        self.last_check = result
        if result.update_available:
            self._badge.setText(f"v{result.current} · update {result.latest}")
            self._badge.setToolTip(
                f"DBF {result.latest} is available; you have {result.current}. "
                "Use Check for updates… for the download."
            )
        if not manual:
            if not result.update_available:
                return  # quiet at startup: up to date, or offline
            busy = self._busy()
            if busy is not None and busy():
                # Never interrupt an operation with a window; the badge says it.
                status = self._status()
                if status is not None:
                    status(f"DBF {result.latest} is available (you have {result.current})")
                return
        self._show(result)

    def _show(self, result: UpdateCheck) -> None:
        if self.box is not None:
            self.box.close()
        box = QMessageBox(self._window)
        box.setModal(False)
        box.setWindowTitle("Software update")
        self._download_button = None
        if result.update_available:
            box.setIcon(QMessageBox.Icon.Information)
            box.setText(f"DBF {result.latest} is available. You have {result.current}.")
            box.setInformativeText(
                "On the acquisition PC, download and run the new Windows installer from "
                "the release page; your settings and recordings are kept. With a Python "
                f"installation, run:\n{UPGRADE_COMMAND}\nSee What's new for the changes. "
                "Do not update during a recording."
            )
            self._download_button = box.addButton(
                "Open download page", QMessageBox.ButtonRole.ActionRole
            )
        elif result.latest is not None:
            box.setIcon(QMessageBox.Icon.Information)
            box.setText(f"DBF {result.current} is up to date.")
            box.setInformativeText(f"The latest release is {result.latest}.")
        else:
            box.setIcon(QMessageBox.Icon.Warning)
            box.setText("DBF could not check for updates.")
            box.setInformativeText(
                "The release list could not be reached (no internet connection, or a "
                f"proxy or firewall). Details: {result.error}"
            )
        box.addButton(QMessageBox.StandardButton.Close)
        # Parented to the box and kept: PySide does not take ownership in setCheckBox,
        # so a temporary checkbox would be deleted under the dialog.
        checkbox = QCheckBox("Don't check for updates when DBF starts", box)
        checkbox.setChecked(not load_preference(CHECK_UPDATES_AT_STARTUP, True))
        box.setCheckBox(checkbox)
        self.startup_checkbox = checkbox
        box.buttonClicked.connect(self._on_button)
        box.finished.connect(self._on_finished)
        self.box = box
        box.show()

    def _on_button(self, button) -> None:
        if button is not None and button is self._download_button:
            QDesktopServices.openUrl(QUrl(RELEASES_URL))

    def _on_finished(self, _result: int) -> None:
        if self.box is None or self.startup_checkbox is None:
            return
        save_preference(CHECK_UPDATES_AT_STARTUP, not self.startup_checkbox.isChecked())
        self.box = None
