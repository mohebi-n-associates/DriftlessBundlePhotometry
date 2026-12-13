"""The RWD hardware panel stands alone: it shows state and asks; the window acts."""

from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtCore import QObject, Qt

from driftless_photometry.config import RWDSourceConfig, RWDTTLOutputConfig
from driftless_photometry.gui.rwd_panel import AUTO_PORT, RWDHardwarePanel
from driftless_photometry.gui.warmup import LEDWarmup


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Recorder(QObject):
    """Signal listeners as methods: lambda connections were dropped on macOS CI."""

    def __init__(self, panel: RWDHardwarePanel) -> None:
        super().__init__()
        self.calls: list[tuple[str, object]] = []
        panel.check_devices_requested.connect(self.check)
        panel.measure_power_requested.connect(self.power)
        panel.edit_output_requested.connect(self.edit)
        panel.test_output_requested.connect(self.test)
        panel.settings_changed.connect(self.settings)
        panel.outputs_changed.connect(self.outputs)
        panel.warmed_up.connect(self.warm)

    def check(self) -> None:
        self.calls.append(("check", None))

    def power(self) -> None:
        self.calls.append(("power", None))

    def edit(self, port: int) -> None:
        self.calls.append(("edit", port))

    def test(self, port: int) -> None:
        self.calls.append(("test", port))

    def settings(self) -> None:
        self.calls.append(("settings", None))

    def outputs(self) -> None:
        self.calls.append(("outputs", None))

    def warm(self) -> None:
        self.calls.append(("warm", None))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def _panel(qtbot) -> tuple[RWDHardwarePanel, LEDWarmup, _Clock]:
    clock = _Clock()
    warmup = LEDWarmup(clock=clock)
    panel = RWDHardwarePanel(warmup)
    qtbot.addWidget(panel)
    return panel, warmup, clock


def test_buttons_ask_the_window_and_carry_their_port(qtbot) -> None:
    panel, _warmup, _clock = _panel(qtbot)
    recorder = _Recorder(panel)

    qtbot.mouseClick(panel.check_devices_button, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(panel.measure_power_button, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(panel.output_test_buttons[3], Qt.MouseButton.LeftButton)

    assert recorder.calls == [("check", None), ("power", None), ("test", 3)]


def test_source_round_trips_and_reports_changes(qtbot) -> None:
    panel, _warmup, _clock = _panel(qtbot)
    recorder = _Recorder(panel)
    laser = RWDTTLOutputConfig(port=2, frequency_hz=20.0, pulse_width_ms=5, label="laser")

    panel.apply_source(
        RWDSourceConfig(
            controller_port="COM7", ttl_outputs=(laser,), allow_unvalidated_firmware=True
        )
    )

    assert panel.source() == RWDSourceConfig(
        controller_port="COM7", ttl_outputs=(laser,), allow_unvalidated_firmware=True
    )
    assert panel.output_summaries[2].text().startswith("laser: 20 Hz, 5 ms")
    assert "settings" in recorder.names() and recorder.names()[-1] == "outputs"

    recorder.calls.clear()
    panel.output_checks[2].setChecked(False)
    assert recorder.names() == ["settings", "outputs"]
    panel.set_port(None)
    assert panel.port() is None and panel.port_combo.currentText() == AUTO_PORT


def test_a_new_output_program_switches_its_output_on(qtbot) -> None:
    panel, _warmup, _clock = _panel(qtbot)
    recorder = _Recorder(panel)
    program = RWDTTLOutputConfig(port=4, frequency_hz=5.0, pulse_width_ms=20)

    panel.apply_output_program(program)

    assert panel.output_checks[4].isChecked()
    assert list(panel.enabled_outputs()) == [(4, program)]
    assert recorder.names()[-1] == "settings"


def test_busy_disables_every_hardware_task(qtbot) -> None:
    panel, _warmup, _clock = _panel(qtbot)
    buttons = [
        panel.check_devices_button,
        panel.measure_power_button,
        *panel.output_test_buttons.values(),
    ]

    panel.set_busy(True)
    assert not any(button.isEnabled() for button in buttons)
    panel.set_busy(False)
    assert all(button.isEnabled() for button in buttons)


def test_device_report_marks_each_device(qtbot) -> None:
    panel, _warmup, _clock = _panel(qtbot)
    device = SimpleNamespace
    report = SimpleNamespace(
        devices=(
            device(name="Controller", detail="R821 on COM3", ok=True, needed=True),
            device(name="Camera 1", detail="found", ok=True, needed=True),
            device(name="Camera 2", detail="missing", ok=False, needed=True),
        )
    )

    panel.show_devices_checking()
    assert panel.device_labels["camera1"].text().endswith("checking…")
    panel.show_device_report(report)

    assert panel.device_labels["controller"].text() == "✓ Controller: R821 on COM3"
    assert panel.device_labels["camera2"].text() == "✗ Camera 2: missing"
    assert panel.device_labels["camera2"].property("state") == "failed"


def test_warm_up_is_announced_once_while_the_leds_are_on(qtbot) -> None:
    panel, warmup, clock = _panel(qtbot)
    recorder = _Recorder(panel)
    assert panel.wants_warmup_reminder()

    warmup.leds_on()
    clock.now = warmup.required_s + 1
    panel.update_warmup()
    panel.update_warmup()

    assert recorder.names() == ["warm"]
    assert panel.warmup_label.text().startswith("✓ LEDs warmed up")
    assert not panel.wants_warmup_reminder()
