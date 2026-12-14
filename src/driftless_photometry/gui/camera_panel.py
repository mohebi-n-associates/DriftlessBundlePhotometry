"""The camera settings panel: frame rate, exposure, gain, and the RWD timing preview.

The panel owns its controls and the rules between them: the exposure ceiling a frame
rate allows, the frame-rate cap an LED selection imposes (restoring the earlier rate when
the selection is left), and the RWD LED and camera timing drawn for the current values.
It reports edits through signals and never touches a camera; the window decides what an
edit means for preview and live view.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QSpinBox,
    QWidget,
)

from driftless_photometry.config import (
    CUSTOM_PROFILE,
    RWD_PROFILE,
    CameraConfig,
    SystemProfile,
    Wavelength,
)
from driftless_photometry.hardware.rwd_controller_protocol import trigger_period_s

from .slider_entry import SliderEntryLink
from .timing_diagram import TimingDiagram
from .timing_diagram import plan_for as timing_plan_for

MAX_GAIN_DB = 48.0
"""Gain range of the Alvium 1800 U-040m and the Thorlabs CS505MU."""
_DEFAULT_FRAME_RATE_RANGE_HZ = (1.0, 500.0)


class CameraSettingsPanel(QGroupBox):
    """Frame rate, exposure and gain for the active system's cameras."""

    timing_changed = Signal()
    """The frame rate or exposure changed, by the operator or by an LED-selection cap."""
    gain_changed = Signal(float, int)
    """A camera's gain changed: (gain in dB, camera 1 or 2)."""

    def __init__(self, wavelength_colors: Mapping[int, str]) -> None:
        super().__init__("Camera settings")
        self._profile: SystemProfile = CUSTOM_PROFILE
        self._leds: tuple[Wavelength, ...] = ()
        # Frame rate and exposure from before an LED selection's cap lowered them.
        self._frame_rate_cap_hz: int | None = None
        self._timing_before_cap: tuple[int, float] | None = None

        form = QFormLayout(self)
        self.fps_spin = QSpinBox()
        self.fps_spin.setSuffix(" Hz")
        self.fps_spin.setToolTip("Total trigger rate, shared by the enabled LEDs")
        self.exposure_spin = QDoubleSpinBox()
        self.exposure_spin.setDecimals(2)
        self.exposure_spin.setSingleStep(0.5)
        self.exposure_spin.setSuffix(" ms")
        self.exposure_max_button = QPushButton("Max")
        self.exposure_max_button.setToolTip("Use the longest exposure this frame rate allows")
        self.exposure_max_button.clicked.connect(self.set_maximum_exposure)
        exposure_row = QWidget()
        exposure_layout = QHBoxLayout(exposure_row)
        exposure_layout.setContentsMargins(0, 0, 0, 0)
        exposure_layout.addWidget(self.exposure_spin, stretch=1)
        exposure_layout.addWidget(self.exposure_max_button)
        self._gain_row, self.gain_slider, self.gain_spin = _gain_control()
        self._gain2_row, self.gain2_slider, self.gain2_spin = _gain_control()
        form.addRow("Frame rate", self.fps_spin)
        form.addRow("Exposure", exposure_row)
        form.addRow("Gain", self._gain_row)
        form.addRow("Gain, camera 2", self._gain2_row)
        self._form = form
        self.hint = QLabel()
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        form.addRow(self.hint)
        self.timing_diagram = TimingDiagram(wavelength_colors)
        form.addRow(self.timing_diagram)
        self.timing_summary = QLabel()
        self.timing_summary.setObjectName("hint")
        self.timing_summary.setWordWrap(True)
        form.addRow(self.timing_summary)
        self.fps_spin.valueChanged.connect(self._on_timing_edited)
        self.exposure_spin.valueChanged.connect(self._on_timing_edited)
        self.gain_spin.valueChanged.connect(self._on_gain1_edited)
        self.gain2_spin.valueChanged.connect(self._on_gain2_edited)

    @property
    def profile(self) -> SystemProfile:
        return self._profile

    @property
    def frame_rate_cap_hz(self) -> int | None:
        """The frame-rate ceiling the selected LEDs impose, if any."""

        return self._frame_rate_cap_hz

    def configure(self, profile: SystemProfile, leds: Iterable[Wavelength]) -> None:
        """Set the ranges of ``profile``'s cameras for the selected LEDs."""

        self._profile = profile
        self._leds = tuple(leds)
        # Each RWD camera images different wavelengths, so each has its own gain.
        two = profile.camera_count > 1
        self._form.setRowVisible(self._gain2_row, two)
        label = self._form.labelForField(self._gain_row)
        if isinstance(label, QLabel):
            label.setText("Gain, camera 1" if two else "Gain")
        blockers = [QSignalBlocker(w) for w in (self.fps_spin, self.exposure_spin)]
        low, high = self._frame_rate_range()
        self.fps_spin.setRange(int(low), int(high))
        minimum_us = profile.minimum_exposure_us or 10.0
        self.exposure_spin.setMinimum(minimum_us / 1000)
        self._frame_rate_cap_hz = None
        self._timing_before_cap = None
        del blockers
        self._apply_frame_rate_cap()

    def load(self, camera: CameraConfig) -> None:
        """Show a saved camera's timing and gains, then apply the LED cap."""

        widgets = (self.fps_spin, self.exposure_spin, self.gain_spin, self.gain2_spin)
        blockers = [QSignalBlocker(w) for w in widgets]
        # Load the saved rate in full; the LED selection's cap is applied afterwards.
        _low, high = self._frame_rate_range()
        self.fps_spin.setMaximum(int(high))
        self._frame_rate_cap_hz = None
        self._timing_before_cap = None
        self.fps_spin.setValue(round(camera.requested_fps))
        self._update_exposure_limits()
        self.exposure_spin.setValue(camera.exposure_us / 1000)
        self.gain_spin.setValue(camera.gain)
        self.gain2_spin.setValue(camera.gain_for(2))
        for spin, slider in (
            (self.gain_spin, self.gain_slider),
            (self.gain2_spin, self.gain2_slider),
        ):
            slider_blocker = QSignalBlocker(slider)
            slider.setValue(round(spin.value() * 10))
            del slider_blocker
        del blockers
        self._apply_frame_rate_cap()

    def set_leds(self, leds: Iterable[Wavelength]) -> None:
        """The operator changed the LED selection: re-apply its cap and redraw timing."""

        self._leds = tuple(leds)
        self._apply_frame_rate_cap()

    def camera_update(self, *, two_cameras: bool) -> dict[str, object]:
        """The ``CameraConfig`` fields these controls set."""

        return {
            "requested_fps": float(self.fps_spin.value()),
            "exposure_us": max(1, round(self.exposure_spin.value() * 1000)),
            "gain": float(self.gain_spin.value()),
            # None means "same as camera 1", so matching gains round-trip unchanged.
            "camera2_gain": (
                float(self.gain2_spin.value())
                if two_cameras and self.gain2_spin.value() != self.gain_spin.value()
                else None
            ),
        }

    def set_maximum_exposure(self, *_args: object) -> None:
        self.exposure_spin.setValue(self.exposure_spin.maximum())

    def _frame_rate_range(self) -> tuple[float, float]:
        return self._profile.frame_rate_range_hz or _DEFAULT_FRAME_RATE_RANGE_HZ

    def _on_timing_edited(self, *_args: object) -> None:
        self._update_exposure_limits()
        self.timing_changed.emit()

    def _on_gain1_edited(self, value: float) -> None:
        self.gain_changed.emit(value, 1)

    def _on_gain2_edited(self, value: float) -> None:
        self.gain_changed.emit(value, 2)

    def _apply_frame_rate_cap(self) -> None:
        """Hold the frame rate under the cap of the selected LEDs, restoring it after.

        RWD runs two LEDs at up to 80 Hz. Selecting two lowers a faster rate to the cap
        and remembers the rate and exposure; leaving that selection restores both
        unless the operator changed the rate in between.
        """

        cap = self._profile.maximum_frame_rate_hz(self._leds)
        _low, high = self._frame_rate_range()
        if cap is not None:
            cap_hz = int(cap)
            if self.fps_spin.value() > cap_hz and self._timing_before_cap is None:
                self._timing_before_cap = (self.fps_spin.value(), self.exposure_spin.value())
            self._frame_rate_cap_hz = cap_hz
            self.fps_spin.setMaximum(cap_hz)  # lowers a faster rate through valueChanged
        else:
            saved = self._timing_before_cap
            restore = saved is not None and self.fps_spin.value() == self._frame_rate_cap_hz
            self._frame_rate_cap_hz = None
            self._timing_before_cap = None
            self.fps_spin.setMaximum(int(high))
            if restore and saved is not None:
                fps, exposure_ms = saved
                self.fps_spin.setValue(fps)
                self._update_exposure_limits()
                self.exposure_spin.setValue(exposure_ms)
        self._update_exposure_limits()

    def _update_exposure_limits(self) -> None:
        fps = self.fps_spin.value()
        ceiling_us = self._profile.maximum_exposure_us(fps)
        maximum_ms = 1000.0 if ceiling_us is None else ceiling_us / 1000
        self.exposure_spin.setMaximum(maximum_ms)
        if ceiling_us is None:
            text = f"One frame every {1000 / fps:.2f} ms."
        else:
            text = (
                f"At {fps} Hz the exposure can be {self.exposure_spin.minimum():g} to "
                f"{maximum_ms:.2f} ms; the RWD manual recommends the maximum."
            )
        if self._frame_rate_cap_hz is not None:
            text += (
                f" With two LEDs the frame rate is held at {self._frame_rate_cap_hz} Hz or "
                "below; the earlier rate returns when one or three LEDs are selected."
            )
        self.hint.setText(
            text + " Raise the gain to find and focus the fiber face, then record at 0 dB."
        )
        self._update_timing_preview()

    def _update_timing_preview(self) -> None:
        """Draw the RWD LED and camera timing for the current settings (RWD only)."""

        rwd = self._profile.kind == RWD_PROFILE.kind
        self.timing_diagram.setVisible(rwd)
        self.timing_summary.setVisible(rwd)
        if not rwd:
            return
        plan = timing_plan_for(
            [int(w) for w in self._leds],
            trigger_period_s(self.fps_spin.value()),
            self.exposure_spin.value() / 1000,
            {int(w): RWD_PROFILE.camera_for(w) for w in RWD_PROFILE.wavelengths},
        )
        self.timing_diagram.set_plan(plan)
        self.timing_summary.setText(plan.summary())


def _gain_control() -> tuple[QWidget, QSlider, QDoubleSpinBox]:
    """A gain slider in 0.1 dB steps with its typed value beside it, kept in sync."""

    tip = (
        "Camera gain. Raise it to find and focus the fiber face; record at 0 dB, since "
        "gain does not improve the signal-to-noise ratio."
    )
    spin = QDoubleSpinBox()
    spin.setRange(0.0, MAX_GAIN_DB)
    spin.setDecimals(1)
    spin.setSingleStep(1.0)
    spin.setSuffix(" dB")
    spin.setMaximumWidth(90)
    spin.setToolTip(tip)
    slider = QSlider(Qt.Orientation.Horizontal)
    slider.setRange(0, round(MAX_GAIN_DB * 10))
    slider.setSingleStep(1)
    slider.setPageStep(10)
    slider.setToolTip(tip)
    SliderEntryLink(slider, spin)
    row = QWidget()
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(slider, stretch=1)
    layout.addWidget(spin)
    return row, slider, spin
