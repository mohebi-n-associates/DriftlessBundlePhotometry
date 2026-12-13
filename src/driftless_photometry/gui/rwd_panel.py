"""The RWD hardware panel: devices, LED power and warm-up, controller port, TTL outputs.

The panel owns its widgets and what they show, and asks the main window to act through
signals. It never starts a thread or talks to hardware: the window runs the device
check, the power measurement and the output tests, and reports back through the
``show_*`` methods.
"""

from __future__ import annotations

from collections.abc import Iterator

from PySide6.QtCore import QSignalBlocker, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from driftless_photometry.config import RWDSourceConfig, RWDTTLOutputConfig

from .output_program import describe_program
from .slots import button_slot
from .warmup import WARMUP_COOLDOWN_S, LEDWarmup, format_minutes

SAFETY_WARNING = (
    "The RWD unit has no fail-safe: if DBF stops unexpectedly or its USB cable is "
    "unplugged, the LEDs stay on. DBF switches them off whenever it can; otherwise use "
    "the unit's power switch. Keep the fiber on its target or capped and never look "
    "into it."
)
AUTO_PORT = "Auto: the only FTDI port"
OUTPUT_PORTS = (1, 2, 3, 4)
_DEVICES = (
    ("controller", "Controller"),
    ("camera1", "Camera 1 (410/470 nm)"),
    ("camera2", "Camera 2 (560 nm)"),
)


def set_status_state(label: QLabel, state: str) -> None:
    """Restyle a status label: ``ok``, ``failed`` or ``unknown``."""

    label.setProperty("state", state)
    label.style().unpolish(label)
    label.style().polish(label)


def _eyebrow(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("eyebrow")
    return label


class RWDHardwarePanel(QGroupBox):
    check_devices_requested = Signal()
    measure_power_requested = Signal()
    edit_output_requested = Signal(int)
    test_output_requested = Signal(int)
    settings_changed = Signal()
    """Something a passed preview validated changed: port, firmware, or outputs."""
    outputs_changed = Signal()
    """Which outputs are on, or their programs, changed."""
    warmed_up = Signal()
    """The LEDs, now on, have just finished warming up."""

    def __init__(self, warmup: LEDWarmup, parent: QWidget | None = None) -> None:
        super().__init__("RWD hardware", parent)
        self._warmup = warmup
        self._warmup_announced = False
        self.programs: dict[int, RWDTTLOutputConfig] = {
            port: RWDTTLOutputConfig(port=port, frequency_hz=10.0, pulse_width_ms=10)
            for port in OUTPUT_PORTS
        }
        layout = QVBoxLayout(self)
        self.safety_label = QLabel(SAFETY_WARNING)
        self.safety_label.setObjectName("safetyWarning")
        self.safety_label.setWordWrap(True)
        layout.addWidget(self.safety_label)

        layout.addWidget(_eyebrow("DEVICES"))
        self.device_labels: dict[str, QLabel] = {}
        for key, name in _DEVICES:
            label = QLabel(f"• {name}: not checked yet")
            label.setObjectName("deviceStatus")
            label.setProperty("state", "unknown")
            label.setWordWrap(True)
            layout.addWidget(label)
            self.device_labels[key] = label
        self.check_devices_button = QPushButton("Check devices")
        self.check_devices_button.setToolTip(
            "Connect to the controller and list the cameras; no LED is switched on"
        )
        self.check_devices_button.clicked.connect(self._request_device_check)
        layout.addWidget(self.check_devices_button)

        layout.addWidget(_eyebrow("LED POWER"))
        self.measure_power_button = QPushButton("Measure power")
        self.measure_power_button.setToolTip(
            "Light each enabled LED alone at its set power and read a Thorlabs PM100 or "
            "PM400 meter; point the fiber at the meter's sensor first"
        )
        self.measure_power_button.clicked.connect(self._request_power_measurement)
        layout.addWidget(self.measure_power_button)
        self.power_label = QLabel("Not measured yet")
        self.power_label.setObjectName("hint")
        self.power_label.setWordWrap(True)
        layout.addWidget(self.power_label)

        layout.addWidget(_eyebrow("LED WARM-UP"))
        self.warmup_label = QLabel()
        self.warmup_label.setObjectName("deviceStatus")
        self.warmup_label.setWordWrap(True)
        layout.addWidget(self.warmup_label)
        self.warmup_check = QCheckBox(
            f"Remind me before recording with less than "
            f"{format_minutes(self._warmup.required_s)} of warm-up"
        )
        self.warmup_check.setChecked(True)
        self.warmup_check.setToolTip(
            "RWD recommends running the LEDs for 5 minutes before recording so their "
            "output settles; Live view counts as warm-up"
        )
        layout.addWidget(self.warmup_check)
        self._warmup_timer = QTimer(self)
        self._warmup_timer.setInterval(1000)
        self._warmup_timer.timeout.connect(self.update_warmup)
        self._warmup_timer.start()
        self.update_warmup()

        form = QFormLayout()
        port_row = QWidget()
        port_layout = QHBoxLayout(port_row)
        port_layout.setContentsMargins(0, 0, 0, 0)
        self.port_combo = QComboBox()
        self.port_combo.setEditable(True)
        self.port_combo.setToolTip(
            "The COM port Windows created for the controller's FTDI USB bridge"
        )
        self.port_refresh = QPushButton("Refresh")
        self.port_refresh.clicked.connect(self.refresh_ports)
        port_layout.addWidget(self.port_combo, stretch=1)
        port_layout.addWidget(self.port_refresh)
        form.addRow("Controller port", port_row)
        self.allow_firmware_check = QCheckBox("Allow unvalidated controller firmware")
        self.allow_firmware_check.setToolTip(
            "DBF derives each frame's wavelength from rules measured on controller "
            "firmware 2.0.0. Tick this only to drive other firmware, and validate the rig "
            "with it before recording animals."
        )
        self.allow_firmware_check.toggled.connect(self._on_setting_changed)
        form.addRow("", self.allow_firmware_check)
        layout.addLayout(form)

        layout.addWidget(_eyebrow("TTL OUTPUT PULSE TRAINS"))
        outputs = QGridLayout()
        outputs.setColumnStretch(1, 1)
        self.output_checks: dict[int, QCheckBox] = {}
        self.output_summaries: dict[int, QLabel] = {}
        self.output_test_buttons: dict[int, QPushButton] = {}
        for row, port in enumerate(OUTPUT_PORTS):
            check = QCheckBox(f"Output {port}")
            summary = QLabel()
            summary.setObjectName("hint")
            summary.setWordWrap(True)
            edit_button = QPushButton("Edit…")
            edit_button.setToolTip("Set the pulse train, its trigger, timing, steps and repeats")
            edit_button.clicked.connect(button_slot(edit_button, self._request_edit, port))
            test_button = QPushButton("Test")
            test_button.setToolTip(
                "Drive this output's pulse train for 1 s with the LEDs off; anything "
                "connected to it, such as a laser, is driven too"
            )
            test_button.clicked.connect(button_slot(test_button, self._request_test, port))
            for column, widget in enumerate((check, summary, edit_button, test_button)):
                outputs.addWidget(widget, row, column)
            check.toggled.connect(self._on_output_toggled)
            self.output_checks[port] = check
            self.output_summaries[port] = summary
            self.output_test_buttons[port] = test_button
        layout.addLayout(outputs)
        self.refresh_output_summaries()

        self.status_label = QLabel(
            "Preview connects to the controller and cameras, switches the LEDs on for a "
            "few frames, and switches everything off again. Run it with the fiber on its "
            "target."
        )
        self.status_label.setObjectName("hint")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.refresh_ports()
        self.port_combo.currentTextChanged.connect(self._on_setting_changed)

    # Requests to the window (methods, not lambdas: see ``slots``).

    def _request_device_check(self) -> None:
        self.check_devices_requested.emit()

    def _request_power_measurement(self) -> None:
        self.measure_power_requested.emit()

    def _request_edit(self, port: int) -> None:
        self.edit_output_requested.emit(port)

    def _request_test(self, port: int) -> None:
        self.test_output_requested.emit(port)

    def _on_setting_changed(self, *_args: object) -> None:
        self.settings_changed.emit()

    def _on_output_toggled(self, _checked: bool) -> None:
        self.settings_changed.emit()
        self.outputs_changed.emit()

    # Settings.

    def refresh_ports(self) -> None:
        current = self.port()
        try:
            from driftless_photometry.hardware import candidate_rwd_ports

            ports = candidate_rwd_ports()
        except Exception:
            ports = ()
        blocker = QSignalBlocker(self.port_combo)
        self.port_combo.clear()
        self.port_combo.addItem(AUTO_PORT)
        for port in ports:
            self.port_combo.addItem(port)
        self.set_port(current)
        del blocker

    def port(self) -> str | None:
        text = self.port_combo.currentText().strip()
        return None if not text or text == AUTO_PORT else text

    def set_port(self, port: str | None) -> None:
        if port is None:
            self.port_combo.setCurrentIndex(0)
            return
        index = self.port_combo.findText(port)
        if index < 0:
            self.port_combo.addItem(port)
            index = self.port_combo.count() - 1
        self.port_combo.setCurrentIndex(index)

    def source(self) -> RWDSourceConfig:
        return RWDSourceConfig(
            controller_port=self.port(),
            ttl_outputs=tuple(output for _port, output in self.enabled_outputs()),
            allow_unvalidated_firmware=self.allow_firmware_check.isChecked(),
        )

    def apply_source(self, source: RWDSourceConfig) -> None:
        self.set_port(source.controller_port)
        self.allow_firmware_check.setChecked(source.allow_unvalidated_firmware)
        configured = {output.port: output for output in source.ttl_outputs}
        for port, check in self.output_checks.items():
            output = configured.get(port)
            check.setChecked(output is not None)
            if output is not None:
                self.programs[port] = output
        self.refresh_output_summaries()
        self.outputs_changed.emit()

    def apply_output_program(self, output: RWDTTLOutputConfig) -> None:
        self.programs[output.port] = output
        self.output_checks[output.port].setChecked(True)
        self.refresh_output_summaries()
        self.outputs_changed.emit()
        self.settings_changed.emit()

    def enabled_outputs(self) -> Iterator[tuple[int, RWDTTLOutputConfig]]:
        for port, check in self.output_checks.items():
            if check.isChecked():
                yield port, self.programs[port]

    def refresh_output_summaries(self) -> None:
        for port, summary in self.output_summaries.items():
            output = self.programs[port]
            name = f"{output.label}: " if output.label else ""
            summary.setText(name + describe_program(output))

    def set_busy(self, busy: bool) -> None:
        """Hardware tasks wait while any operation or hardware task runs."""

        for button in (
            *self.output_test_buttons.values(),
            self.measure_power_button,
            self.check_devices_button,
        ):
            button.setEnabled(not busy)

    # Results the window reports back.

    def show_devices_checking(self) -> None:
        self._mark_devices("checking…", "unknown")

    def show_device_check_failed(self) -> None:
        self._mark_devices("check failed", "failed")

    def _mark_devices(self, text: str, state: str) -> None:
        for label in self.device_labels.values():
            label.setText(label.text().split(":")[0] + f": {text}")
            set_status_state(label, state)

    def show_device_report(self, report) -> None:
        for (key, _name), device in zip(_DEVICES, report.devices, strict=True):
            mark = "✓" if device.ok else ("✗" if device.needed else "·")
            self.device_labels[key].setText(f"{mark} {device.name}: {device.detail}")
            set_status_state(
                self.device_labels[key],
                "ok" if device.ok else ("failed" if device.needed else "unknown"),
            )

    def show_power_readings(self, readings: tuple) -> None:
        self.power_label.setText(
            "\n".join(
                f"{reading.wavelength_nm} nm at {reading.set_percent:g} %: "
                f"{reading.power_mw:.3f} mW (± {reading.spread_mw:.3f})"
                for reading in readings
            )
            + "\nContinuous power at the fiber tip; interleaved recordings average less."
        )

    def show_power_status(self, text: str) -> None:
        self.power_label.setText(text)

    def wants_warmup_reminder(self) -> bool:
        return self.warmup_check.isChecked() and not self._warmup.is_warm

    def update_warmup(self) -> None:
        warm = self._warmup.warm_s()
        required = format_minutes(self._warmup.required_s)
        if self._warmup.is_warm:
            text, state = f"✓ LEDs warmed up (on for {format_minutes(warm)})", "ok"
            if self._warmup.leds_are_on and not self._warmup_announced:
                self._warmup_announced = True
                self.warmed_up.emit()
        elif self._warmup.leds_are_on:
            text, state = f"• Warming up: {format_minutes(warm)} of {required}", "unknown"
            self._warmup_announced = False
        elif warm > 0:
            text, state = (
                f"• Warm-up paused at {format_minutes(warm)} of {required}; it restarts "
                f"after {format_minutes(WARMUP_COOLDOWN_S)} off",
                "unknown",
            )
        else:
            text, state = f"• LEDs cold; run Live view for {required} before recording", "unknown"
        if self.warmup_label.text() != text:
            self.warmup_label.setText(text)
            set_status_state(self.warmup_label, state)
