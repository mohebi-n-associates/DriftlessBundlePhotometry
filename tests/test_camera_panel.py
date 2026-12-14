"""The camera settings panel stands alone: its rules hold without the main window."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QObject

from driftless_photometry.config import CUSTOM_PROFILE, RWD_PROFILE, CameraConfig, Wavelength
from driftless_photometry.gui.camera_panel import CameraSettingsPanel

_ALL_RWD = (Wavelength.CONTROL_410, Wavelength.GREEN_470, Wavelength.RED_560)
_TWO_RWD = (Wavelength.CONTROL_410, Wavelength.GREEN_470)
_COLORS = {410: "#66c2ff", 470: "#4fd18b", 560: "#e05fa0"}


class _Recorder(QObject):
    """Signal listeners as methods: lambda connections were dropped on macOS CI."""

    def __init__(self, panel: CameraSettingsPanel) -> None:
        super().__init__()
        self.timing = 0
        self.gains: list[tuple[float, int]] = []
        panel.timing_changed.connect(self.on_timing)
        panel.gain_changed.connect(self.on_gain)

    def on_timing(self) -> None:
        self.timing += 1

    def on_gain(self, value: float, camera: int) -> None:
        self.gains.append((value, camera))


def _panel(qtbot, profile=RWD_PROFILE, leds=_ALL_RWD) -> CameraSettingsPanel:
    panel = CameraSettingsPanel(_COLORS)
    qtbot.addWidget(panel)
    panel.configure(profile, leds)
    panel.load(profile.default_camera)
    return panel


def test_rwd_exposure_ceiling_follows_the_frame_rate(qtbot) -> None:
    panel = _panel(qtbot)

    panel.fps_spin.setValue(50)
    panel.set_maximum_exposure()

    assert panel.exposure_spin.value() == pytest.approx(17.37)
    assert "17.37 ms" in panel.hint.text()
    assert panel.camera_update(two_cameras=True)["exposure_us"] == 17_370


def test_two_leds_cap_the_rate_and_leaving_them_restores_it(qtbot) -> None:
    panel = _panel(qtbot)
    recorder = _Recorder(panel)
    panel.fps_spin.setValue(120)
    panel.set_maximum_exposure()
    exposure_at_120 = panel.exposure_spin.value()

    panel.set_leds(_TWO_RWD)
    assert (panel.fps_spin.value(), panel.frame_rate_cap_hz) == (80, 80)
    assert "held at 80 Hz" in panel.hint.text()
    assert recorder.timing > 0  # the lowered rate is reported like an edit

    panel.set_leds(_ALL_RWD)
    assert (panel.fps_spin.value(), panel.fps_spin.maximum()) == (120, 120)
    assert panel.exposure_spin.value() == pytest.approx(exposure_at_120)
    assert panel.frame_rate_cap_hz is None


def test_a_rate_changed_under_the_cap_is_kept(qtbot) -> None:
    panel = _panel(qtbot)
    panel.fps_spin.setValue(120)
    panel.set_leds(_TWO_RWD)

    panel.fps_spin.setValue(40)
    panel.set_leds(_ALL_RWD)

    assert panel.fps_spin.value() == 40


def test_gains_report_their_camera_and_matching_gains_round_trip(qtbot) -> None:
    panel = _panel(qtbot)
    recorder = _Recorder(panel)

    panel.gain_slider.setValue(125)
    panel.gain2_spin.setValue(3.0)

    assert recorder.gains == [(12.5, 1), (3.0, 2)]
    assert panel.gain2_slider.value() == 30
    assert panel.camera_update(two_cameras=True)["camera2_gain"] == 3.0
    panel.gain2_spin.setValue(12.5)
    assert panel.camera_update(two_cameras=True)["camera2_gain"] is None
    assert panel.camera_update(two_cameras=False)["camera2_gain"] is None


def test_custom_system_has_one_gain_and_no_rwd_timing(qtbot) -> None:
    panel = _panel(qtbot, CUSTOM_PROFILE, ())

    assert panel.timing_diagram.isHidden() and panel.timing_summary.isHidden()
    assert panel.gain2_spin.isHidden() or not panel.gain2_spin.isVisibleTo(panel)
    assert (panel.fps_spin.minimum(), panel.fps_spin.maximum()) == (1, 1000)


def test_loading_a_camera_does_not_report_edits(qtbot) -> None:
    panel = _panel(qtbot)
    recorder = _Recorder(panel)
    camera = CameraConfig(requested_fps=30.0, exposure_us=5_000, gain=6.0)

    panel.load(camera)

    assert (panel.fps_spin.value(), panel.exposure_spin.value()) == (30, 5.0)
    assert panel.gain_slider.value() == 60
    assert recorder.gains == []
