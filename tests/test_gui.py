import threading
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QAbstractSpinBox, QMessageBox
from rwd_bench import Bench, rwd_config

from driftless_photometry import __version__
from driftless_photometry.acquisition import AcquisitionProgress
from driftless_photometry.config import (
    CUSTOM_PROFILE,
    RWD_PROFILE,
    RWDSourceConfig,
    RWDTTLOutputConfig,
    SessionConfig,
    TraceDisplayConfig,
    Wavelength,
    demo_config,
)
from driftless_photometry.diagnostics import (
    FinalizationProgress,
    FinalizationStage,
)
from driftless_photometry.domain import TraceSample
from driftless_photometry.gui.background_io import flush_background_writes
from driftless_photometry.gui.display_mailbox import DisplayMailbox
from driftless_photometry.gui.main_window import MainWindow
from driftless_photometry.hardware.rwd_controller_protocol import RWDLed
from driftless_photometry.settings import load_default_settings, save_default_settings
from tools.release import project_version

WAIT_MS = 60_000
"""Upper bound for waits on worker threads; shared CI runners can be very slow, and a
passing wait returns as soon as its condition holds (0.4.17's CI failed at 15 s)."""


def run_preview_until_checked(window, qtbot, *, timeout: int = 15_000) -> None:
    """Start the open-ended preview, let every wavelength show twice, then stop it."""

    window.start_preview()
    wanted = 2 * len(window._build_config().enabled_channels) + 2
    qtbot.waitUntil(
        lambda: sum(window._camera_images_shown.values()) >= wanted or window._thread is None,
        timeout=timeout,
    )
    window.stop_recording()
    qtbot.waitUntil(lambda: window._thread is None, timeout=timeout)


def test_gui_runs_simulator_without_blocking_and_writes_nwb(qtbot, tmp_path: Path) -> None:
    window = MainWindow(
        output_directory=tmp_path,
        default_duration_s=0.1,
        default_fibers=2,
        default_raw=False,
    )
    qtbot.addWidget(window)
    window.show()
    assert not window.start_button.isEnabled()
    assert window.preview_button.isEnabled()
    qtbot.mouseClick(window.preview_button, Qt.MouseButton.LeftButton)
    assert not window.preview_button.isEnabled() and window.stop_button.isEnabled()
    qtbot.waitUntil(lambda: sum(window._camera_images_shown.values()) >= 8, timeout=WAIT_MS)
    qtbot.mouseClick(window.stop_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(
        lambda: (
            (window.last_preview is not None or window.last_error is not None)
            and window._thread is None
        ),
        timeout=WAIT_MS,
    )
    assert window.preview_button.isEnabled()
    assert window.last_error is None
    assert window.last_preview is not None
    assert window.start_button.isEnabled()
    assert window.preview_status.property("state") == "passed"
    assert not list(tmp_path.glob("*.nwb"))
    qtbot.mouseClick(window.start_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(
        lambda: (
            (window.last_result is not None or window.last_error is not None)
            and window._thread is None
        ),
        timeout=WAIT_MS,
    )
    assert window.last_error is None
    assert window.last_result is not None
    assert len(window.last_result.reports) == 2
    assert all(report.path.exists() for report in window.last_result.reports)
    assert window.last_result.report.frame_count == 3
    assert not window.start_button.isEnabled()
    assert window.preview_button.isEnabled()
    assert not window.stop_button.isEnabled()
    assert window.system_status.text() == "COMPLETE"
    assert window.system_status.property("state") == "complete"
    assert window.progress_bar.value() == 1000
    for wavelength in CUSTOM_PROFILE.wavelengths:
        assert window.wavelength_image_items[wavelength].image.shape == (256, 256)
        assert window.wavelength_frame_labels[wavelength].text().startswith("Frame ")


@pytest.mark.parametrize("operation_state", ["recording", "draining"])
def test_gui_close_requests_safe_stop_and_waits_for_worker(
    qtbot,
    tmp_path: Path,
    operation_state: str,
) -> None:
    class RunningThread:
        def isRunning(self) -> bool:
            return True

    class StopTrackingWorker:
        def __init__(self) -> None:
            self.stop_requested = False

        def request_stop(self) -> None:
            self.stop_requested = True

    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)
    worker = StopTrackingWorker()
    window._thread = RunningThread()
    window._worker = worker
    window._operation_kind = "recording"
    if operation_state == "draining":
        window._on_state("draining")
    event = QCloseEvent()

    window.closeEvent(event)

    assert event.isAccepted() is False
    assert window._close_pending is True
    assert worker.stop_requested is True
    assert window.stop_button.isEnabled() is False
    window._thread = None
    window._worker = None
    window._close_pending = False


def test_gui_failure_while_closing_cancels_the_close_and_is_shown(
    qtbot, tmp_path: Path, monkeypatch
) -> None:
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "exec", lambda box: shown.append(box.text()) or 0)
    monkeypatch.setattr(
        QMessageBox, "critical", staticmethod(lambda _parent, title, _text: shown.append(title))
    )
    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)

    window._close_pending = True  # the operator closed the window during a recording
    window._on_failed("Traceback (most recent call last):\nOSError: [Errno 28] disk full")

    assert shown == ["OSError: [Errno 28] disk full"]
    assert window._close_pending is False  # the window stays open to be read
    assert "close the window again" in window.statusBar().currentMessage()

    window._close_pending = True
    window._on_device_check_failed("Traceback\nRuntimeError: port busy")
    assert shown[-1] == "Device check failed"
    assert window._close_pending is False


@pytest.mark.parametrize("answer", ["No", "Yes"])
def test_gui_asks_before_a_close_stops_a_recording(
    qtbot, tmp_path: Path, monkeypatch, answer: str
) -> None:
    class RunningThread:
        def isRunning(self) -> bool:
            return True

    class StopTrackingWorker:
        stop_requested = False

        def request_stop(self) -> None:
            self.stop_requested = True

    asked: list[str] = []

    def question(_parent, title, _text, _buttons, _default):
        asked.append(title)
        return getattr(QMessageBox.StandardButton, answer)

    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    window = MainWindow(output_directory=tmp_path, confirm_close_while_recording=True)
    qtbot.addWidget(window)
    worker = StopTrackingWorker()
    window._thread, window._worker, window._operation_kind = RunningThread(), worker, "recording"
    event = QCloseEvent()

    window.closeEvent(event)

    assert asked == ["Stop the recording?"]
    assert event.isAccepted() is False
    assert worker.stop_requested is (answer == "Yes")
    assert window._close_pending is (answer == "Yes")
    window._thread = window._worker = None
    window._close_pending = False


def test_gui_presents_structured_finalization_progress(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)

    window._on_finalization_progress(
        FinalizationProgress(
            stage=FinalizationStage.VALIDATING,
            completed_roi_files=1,
            total_roi_files=3,
            fiber_id="fiber_02",
        )
    )

    assert "Validating partial NWB for fiber_02" in window.live_status.text()
    assert "1/3 ROI files complete" in window.statusBar().currentMessage()


def test_gui_roi_count_rebuilds_calibration_circles(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=3)
    qtbot.addWidget(window)
    assert len(window._roi_items) == 3
    window.fibers_group.fiber_count_spin.setValue(9)
    assert len(window._roi_items) == 9
    assert "Fiber 9" in window.fibers_group.summary.text()


def test_gui_uses_driftless_workflow_structure_and_state_styling(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)
    window.show()

    assert window.size().width() <= 1366
    assert window.size().height() <= 768
    assert window.minimumWidth() <= 960
    assert window.minimumHeight() <= 600
    assert window.tabs.count() == 3
    assert window.tabs.tabText(0) == "Acquire"
    assert window.tabs.tabText(1) == "Camera & fiber ROIs"
    assert window.tabs.tabText(2) == "Live wavelength images"
    assert len(window.trace_plots) == 3
    assert window.system_status.text() == "READY"
    assert window.system_status.property("state") == "ready"
    assert window.backend_badge.text() == "Simulator"
    assert window.backend_badge.property("hardware") is False
    assert window.version_badge.text() == f"v{__version__}"
    # The installed metadata matches pyproject (a stale install would not).
    assert __version__ == project_version(Path(__file__).resolve().parents[1])
    assert not window.windowIcon().isNull()
    assert not window._logo_pixmap.isNull()
    assert window.start_button.objectName() == "record"
    assert window.preview_button.objectName() == "preview"
    assert window.stop_button.objectName() == "attention"
    assert "QPushButton#attention:disabled" in window.styleSheet()
    assert "QScrollBar::handle:vertical" in window.styleSheet()


def test_gui_offers_only_custom_and_rwd_systems(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window.show()

    systems = [window.source_combo.itemData(i) for i in range(window.source_combo.count())]
    assert systems == ["custom", "rwd"]
    assert window.source_combo.currentData() == "custom"
    assert not window.rwd_group.isVisible()
    assert window.preview_button.isEnabled()
    assert not window.start_button.isEnabled()

    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))

    assert window.rwd_group.isVisible()
    assert window.backend_badge.text() == "RWD hardware"
    assert window.preview_button.isEnabled()
    assert not window.start_button.isEnabled()
    assert "no fail-safe" in window.rwd_group.safety_label.text()
    assert "power switch" in window.rwd_group.safety_label.text()
    assert window.rwd_group.safety_label.isVisible()
    assert window.tabs.isTabVisible(2)
    assert not window.camera_calibration_group.isHidden()
    assert not window.calibration_panel_cam2.isHidden()
    assert window.calibration_panel_titles[1].text() == "CAMERA 1 — 410/470 NM"

    window.source_combo.setCurrentIndex(window.source_combo.findData("custom"))

    assert not window.rwd_group.isVisible()
    assert window.preview_button.isEnabled()
    assert window.backend_badge.text() == "Simulator"
    assert window.calibration_panel_cam2.isHidden()
    assert window.calibration_panel_titles[1].text() == "CAMERA"


def test_gui_round_trips_rwd_port_and_ttl_outputs(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    source = RWDSourceConfig(
        controller_port="COM7",
        ttl_outputs=(RWDTTLOutputConfig(port=2, frequency_hz=12.5, pulse_width_ms=30),),
    )
    expected = demo_config(tmp_path, fiber_count=2, system="rwd").model_copy(
        update={"source": source}
    )

    window._apply_configuration(expected)
    restored = window._build_config()

    assert window.source_combo.currentData() == "rwd"
    assert restored.source == source
    window.rwd_group.output_checks[2].setChecked(False)
    window.rwd_group.port_combo.setCurrentIndex(0)
    assert window._build_config().source == RWDSourceConfig()


def test_gui_edits_tests_and_fires_ttl_output_programs(qtbot, tmp_path: Path, monkeypatch) -> None:
    from driftless_photometry.gui.output_program import OutputProgramDialog

    tested = []

    def tester(config, port):
        tested.append((port, config.source.ttl_outputs))
        return f"Output {port} drove pulses"

    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    window = MainWindow(output_directory=tmp_path, default_fibers=1, output_tester=tester)
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))

    dialog = OutputProgramDialog(
        window.rwd_group.programs[2],
        fibers=[("fiber_01", "Fiber 1")],
        wavelengths=[Wavelength.GREEN_470],
    )
    dialog.label_edit.setText("laser")
    dialog.trigger_combo.setCurrentIndex(dialog.trigger_combo.findData("manual"))
    assert not dialog.continuous_check.isEnabled()
    dialog.train_spin.setValue(2.0)
    dialog.cycles_spin.setValue(3)
    dialog.gap_spin.setValue(1.0)
    dialog._add_step(None)
    program = dialog.output()
    assert (program.trigger, program.cycles, len(program.steps)) == ("manual", 3, 1)
    dialog.trigger_combo.setCurrentIndex(dialog.trigger_combo.findData("dff_threshold"))
    assert not dialog.dff_group.isHidden()
    dialog.dff_threshold_spin.setValue(8.0)
    assert dialog.output().dff_trigger.threshold_percent == 8.0

    window.apply_output_program(program)
    assert (
        "laser: 10 Hz, 10 ms · manual · 10 s program" in window.rwd_group.output_summaries[2].text()
    )
    assert window._build_config().source.ttl_outputs == (program,)
    assert list(window.output_fire_buttons) == [2]
    assert not window.output_fire_buttons[2].isEnabled()

    window.start_output_test(2)
    qtbot.waitUntil(lambda: window._device_thread is None, timeout=WAIT_MS)
    assert tested == [(2, (program,))]
    assert window.last_output_test == "Output 2 drove pulses"

    window.source_combo.setCurrentIndex(window.source_combo.findData("custom"))
    assert window.output_fire_buttons == {}


@pytest.mark.parametrize(
    "column, text, message",
    [
        (1, "10.9", "whole number for its pulse width"),  # was programmed as 10 ms
        (4, "2.9", "whole number for its cycles"),  # was 2 cycles
        (1, "inf", "finite number"),  # raised OverflowError out of the dialog
        (0, "abc", "needs a number for its frequency"),
    ],
)
def test_output_program_steps_refuse_values_they_would_change(
    qtbot, column: int, text: str, message: str
) -> None:
    from driftless_photometry.config import RWDTTLOutputConfig
    from driftless_photometry.gui.output_program import OutputProgramDialog

    dialog = OutputProgramDialog(
        RWDTTLOutputConfig(port=1, frequency_hz=10.0, pulse_width_ms=10),
        fibers=[("fiber_01", "Fiber 1")],
        wavelengths=[Wavelength.GREEN_470],
    )
    qtbot.addWidget(dialog)
    dialog.trigger_combo.setCurrentIndex(dialog.trigger_combo.findData("manual"))
    dialog.train_spin.setValue(2.0)
    dialog._add_step(None)
    dialog.steps_table.item(0, column).setText(text)

    dialog._accept()

    assert dialog.result_output is None
    assert message in dialog.error_label.text()


def test_gui_places_camera2_circles_separately(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window.show()
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    assert len(window._roi_items_cam2) == 2
    before = window._build_config().rois[0]

    plot1 = window.calibration_plot.getPlotItem().items
    plot2 = window.calibration_plot_cam2.getPlotItem().items
    assert all(item in plot1 and item not in plot2 for item in window._roi_items)
    assert all(item in plot2 and item not in plot1 for item in window._roi_items_cam2)
    window._roi_items_cam2[0].setPos(
        [before.center_x_px - before.radius_px + 40, before.center_y_px - before.radius_px]
    )

    after = window._build_config().rois[0]
    assert (after.center_x_px, after.center_y_px) == (before.center_x_px, before.center_y_px)
    assert after.camera2_center_x_px == pytest.approx(before.center_x_px + 40)
    assert after.camera2_center_y_px == pytest.approx(before.center_y_px)
    assert "camera 2: x" in window.fibers_group.summary.text()

    window.source_combo.setCurrentIndex(window.source_combo.findData("custom"))
    assert window._roi_items_cam2 == []
    assert not window.calibration_plot_cam2.getPlotItem().items[1:]


def test_gui_previews_and_records_rwd_hardware(qtbot, tmp_path: Path) -> None:
    benches = []

    def rig_factory(config):
        bench = Bench(config)
        benches.append(bench)
        return bench.rig

    window = MainWindow(output_directory=tmp_path, default_fibers=1, rig_factory=rig_factory)
    qtbot.addWidget(window)
    window.show()
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    window.duration_spin.setValue(1.0)

    run_preview_until_checked(window, qtbot)
    assert window.last_error is None, window.last_error
    assert window.last_preview is not None
    assert window.start_button.isEnabled()
    benches[-1].assert_all_off()

    window.rwd_group.warmup_check.setChecked(False)  # the warm-up reminder has its own test
    from driftless_photometry.power import KeepAwake

    states: list[int] = []
    window._keep_awake = KeepAwake(set_state=lambda flags: states.append(flags) or 1)
    window.start_recording()
    assert window._keep_awake.held  # Windows may not sleep while recording or saving
    qtbot.waitUntil(lambda: window._thread is None, timeout=30_000)
    assert not window._keep_awake.held and states == [0x80000001, 0x80000000]
    assert window.last_error is None, window.last_error
    assert window.last_result is not None
    assert window.last_result.report.frame_count == 20
    benches[-1].assert_all_off()
    for wavelength in RWD_PROFILE.wavelengths:
        assert window.wavelength_frame_labels[wavelength].text().startswith("Frame ")
    np.testing.assert_array_equal(window._image_item.image, window._last_camera_images[1])
    np.testing.assert_array_equal(window._image_item_cam2.image, window._last_camera_images[2])


def test_gui_display_smoothing_is_time_based_and_does_not_change_raw_buffer(
    qtbot,
    tmp_path: Path,
) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    config = demo_config(tmp_path, fiber_count=1)
    window._prepare_trace_curves(config)
    key = (Wavelength.GREEN_470, 0)
    window._traces.load(key, [0.0, 0.1, 0.2], [0.0, 10.0, 20.0])
    window._trace_first_s = 0.0
    window._trace_latest_s = 0.2

    window.trace_smoothing_spin.setValue(0.15)
    window._refresh_trace_wavelength(Wavelength.GREEN_470)

    _, displayed = window._curves[key].getData()
    np.testing.assert_allclose(displayed, [0.0, 5.0, 15.0])
    assert list(window._traces[key].values) == [0.0, 10.0, 20.0]


def test_gui_smoothing_reaches_control_fit_dff(qtbot, tmp_path: Path) -> None:
    # Regression: in dF/F with a fitted control, only the signal was smoothed, so the
    # control's sample-to-sample noise went straight through F0 into the display.
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=1))
    times = np.arange(200, dtype=np.float64) / 10.0
    slow = 100.0 + 5.0 * np.sin(2 * np.pi * 0.05 * times)
    noise = np.where(np.arange(len(times)) % 2 == 0, 2.0, -2.0)
    control_key = (Wavelength.CONTROL_405, 0)
    signal_key = (Wavelength.GREEN_470, 0)
    window._traces.load(control_key, times, slow + noise)
    window._traces.load(signal_key, times, 2.0 * slow)
    window._trace_first_s, window._trace_latest_s = 0.0, float(times[-1])
    window._set_trace_horizon(None)
    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData("dff_fit"))

    def jitter(window_s: float) -> float:
        window.trace_smoothing_spin.setValue(window_s)
        window._refresh_trace_wavelength(Wavelength.GREEN_470)
        _, shown = window._curves[signal_key].getData()
        shown = np.asarray(shown, dtype=float)
        return float(np.std(np.diff(shown[np.isfinite(shown)][20:])))

    raw, smoothed = jitter(0.0), jitter(1.0)
    assert raw > 1.0
    assert smoothed < 0.1 * raw


def test_gui_fibers_can_share_an_animal_picked_from_an_extendable_dropdown(
    qtbot, tmp_path: Path
) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window._demo_only = False  # demo mode never writes the default settings
    save_default_settings(window._build_config())
    first, second = window.fibers_group.editors

    first.animal_id_edit.setText("mouse-7")
    first.animal_id_edit.commit()  # what Enter does
    first.brain_region_edit.setText("DMS")
    first.brain_region_edit.commit()

    # Every ROI is offered the added values, and the second fiber picks the same animal.
    assert "mouse-7" in second.animal_id_edit.choices()
    assert "DMS" in second.brain_region_edit.choices()
    second.animal_id_edit.setCurrentIndex(second.animal_id_edit.findText("mouse-7"))
    config = window._build_config()
    assert [roi.animal_id for roi in config.rois] == ["mouse-7", "mouse-7"]
    saved = load_default_settings()
    assert saved is not None
    assert "mouse-7" in saved.roi_choices.animal_ids
    assert "DMS" in saved.roi_choices.brain_regions

    # An invalid animal ID is not added.
    first.animal_id_edit.setText("bad id")
    first.animal_id_edit.commit()
    assert "bad id" not in first.animal_id_edit.choices()
    first.animal_id_edit.setText("mouse-7")

    # Removing a value takes it out of every ROI's list and the defaults, but leaves
    # the ROIs that use it alone.
    second.animal_id_edit.remove_choice("mouse-7")
    assert "mouse-7" not in first.animal_id_edit.choices()
    assert second.animal_id_edit.text() == "mouse-7"
    saved = load_default_settings()
    assert saved is not None and "mouse-7" not in saved.roi_choices.animal_ids
    assert "mouse-7" not in window._build_config().roi_choices.animal_ids


def test_gui_setting_change_invalidates_passed_preview(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)
    config = window._build_config()
    window._preview_signature = window._configuration_signature(config)
    window._set_busy_controls(False)

    assert window.start_button.isEnabled()
    window.channel_voltages[Wavelength.GREEN_470].setValue(125)

    assert window._preview_signature is None
    assert not window.start_button.isEnabled()
    assert window.preview_status.property("state") == "required"


def test_gui_removes_stepper_buttons_from_every_spin_box(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)

    spin_boxes = window.findChildren(QAbstractSpinBox)
    assert spin_boxes
    assert all(
        spin_box.buttonSymbols() == QAbstractSpinBox.ButtonSymbols.NoButtons
        for spin_box in spin_boxes
    )


def test_gui_loads_complete_default_settings_at_startup(qtbot, tmp_path: Path) -> None:
    base = demo_config(tmp_path / "loaded-output", fiber_count=2, raw_capture=True)
    rois = (
        base.rois[0].model_copy(
            update={
                "animal_id": "mouse-A",
                "brain_region": "NAc shell",
                "sensor_type": "dLight1.3b",
                "center_x_px": 45.0,
                "center_y_px": 55.0,
                "radius_px": 9.0,
            }
        ),
        base.rois[1].model_copy(
            update={
                "enabled": False,
                "animal_id": "mouse-B",
                "brain_region": "DMS",
                "sensor_type": "GRAB-DA2m",
                "center_x_px": 175.0,
                "center_y_px": 145.0,
                "radius_px": 11.0,
            }
        ),
    )
    channels = tuple(
        channel.model_copy(
            update={
                "enabled": channel.wavelength_nm is not Wavelength.RED_565,
                "voltage_v": {
                    Wavelength.CONTROL_405: 1.05,
                    Wavelength.GREEN_470: 1.25,
                    Wavelength.RED_565: 1.45,
                }[channel.wavelength_nm],
            }
        )
        for channel in base.channels
    )
    payload = base.model_dump()
    payload.update(
        session_description="Restored cohort protocol",
        experimenter="A. Researcher",
        recording_duration_s=42.0,
        lab="Neural Dynamics",
        institution="Example University",
        rois=rois,
        channels=channels,
        display=TraceDisplayConfig(
            horizon_s=600.0,
            visible_wavelengths=(Wavelength.CONTROL_405,),
            mode="dff",
            dff_baseline_s=15.0,
        ),
    )
    expected = SessionConfig.model_validate(payload)
    save_default_settings(expected)

    window = MainWindow(output_directory=tmp_path / "ignored", default_fibers=1)
    qtbot.addWidget(window)
    restored = window._build_config()

    assert window.save_settings_button.text() == "Save JSON…"
    assert window.load_settings_button.text() == "Load JSON…"
    assert window.load_nwb_settings_button.text() == "Load NWB…"
    assert window.default_settings_button.text() == "Set as default"
    assert window.fibers_group.fiber_count_spin.value() == 2
    assert window.fibers_group.editors[0].animal_id_edit.text() == "mouse-A"
    assert window.fibers_group.editors[1].brain_region_edit.text() == "DMS"
    assert not window.fibers_group.editors[1].enabled_check.isChecked()
    assert window.trace_mode_combo.currentData() == "dff"
    assert window._trace_horizon_s == 600.0
    assert not window.trace_wavelength_checks[Wavelength.GREEN_470].isChecked()
    unchanged = {"session_id", "session_start_time", "roi_choices"}
    assert restored.model_dump(exclude=unchanged) == expected.model_dump(exclude=unchanged)
    # The values the ROIs use become dropdown choices.
    assert restored.roi_choices.animal_ids == ("mouse-A", "mouse-B")
    assert window.fibers_group.editors[0].animal_id_edit.choices() == ("mouse-A", "mouse-B")


def test_gui_overview_tracks_channel_and_fiber_configuration(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=3)
    qtbot.addWidget(window)

    assert window.channels_summary.value_label.text() == "3"
    assert window.fibers_summary.value_label.text() == "3/3"
    next(iter(window.channel_checks.values())).setChecked(False)
    window.fibers_group.fiber_count_spin.setValue(5)

    assert window.channels_summary.value_label.text() == "2"
    assert window.fibers_summary.value_label.text() == "5/5"
    assert window.format_summary.value_label.text() == "5"
    assert len(window.trace_plots) == 5


def test_gui_enables_and_disables_each_roi_independently(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=3)
    qtbot.addWidget(window)

    second = window.fibers_group.editors[1]
    second.enabled_check.setChecked(False)
    config = window._build_config()

    assert [roi.enabled for roi in config.rois] == [True, False, True]
    assert config.enabled_rois == (config.rois[0], config.rois[2])
    assert window.fibers_group.tabs.tabText(1) == "ROI 2 (off)"
    assert window._roi_items[1].opacity() == 0.25
    assert "Fiber 2 (disabled)" in window.fibers_group.summary.text()
    assert window.fibers_summary.value_label.text() == "2/3"
    assert window.format_summary.value_label.text() == "2"
    assert len(window.trace_plots) == 2


def test_gui_uses_voltage_sliders_and_per_roi_subject_metadata(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)

    slider = next(iter(window.channel_voltages.values()))
    assert slider.orientation() == Qt.Orientation.Horizontal
    assert slider.minimum() == 0
    assert slider.maximum() == 500
    slider.setValue(175)
    assert next(iter(window.channel_intensity_entries.values())).text() == "1.75 V"

    assert window.fibers_group.tabs.count() == 2
    first = window.fibers_group.editors[0]
    second = window.fibers_group.editors[1]
    first.animal_id_edit.setText("mouse-A")
    first.brain_region_edit.setText("NAc shell")
    first.sensor_type_edit.setText("dLight1.3b")
    second.animal_id_edit.setText("mouse-B")
    second.brain_region_edit.setText("DMS")
    second.sensor_type_edit.setText("GRAB-DA2m")

    config = window._build_config()
    assert config.experimenter == window.experimenter_edit.text()
    assert config.channels[0].voltage_v == 1.75
    assert config.rois[0].animal_id == "mouse-A"
    assert config.rois[0].brain_region == "NAc shell"
    assert config.rois[0].sensor_type == "dLight1.3b"
    assert config.rois[1].animal_id == "mouse-B"


def test_gui_overlays_wavelengths_per_roi_with_visibility_controls(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    config = demo_config(tmp_path, fiber_count=2)
    window._prepare_trace_curves(config)

    assert len(window.trace_plots) == 2
    assert len(window._curves) == 6
    assert all(len(plot.vb.addedItems) >= 3 for plot in window.trace_plots.values())
    assert "animal-01" in window.trace_plots[0].titleLabel.text

    window.trace_wavelength_checks[Wavelength.GREEN_470].setChecked(False)
    assert all(
        not window._curves[(Wavelength.GREEN_470, roi_index)].isVisible() for roi_index in range(2)
    )
    assert all(
        window._curves[(Wavelength.CONTROL_405, roi_index)].isVisible() for roi_index in range(2)
    )


def test_gui_dff_normalizes_each_roi_and_wavelength_independently(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    config = demo_config(tmp_path, fiber_count=1)
    window._prepare_trace_curves(config)
    times = np.asarray([0.0, 1.0, 2.0], dtype=np.float64)
    baselines = {
        Wavelength.CONTROL_405: 100.0,
        Wavelength.GREEN_470: 1_000.0,
        Wavelength.RED_565: 10_000.0,
    }
    for wavelength, baseline in baselines.items():
        window._traces.load((wavelength, 0), times, [baseline, baseline, baseline * 1.1])
    window._trace_first_s = 0.0
    window._trace_latest_s = 2.0
    window.trace_baseline_spin.setValue(0.5)
    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData("dff"))

    assert window.trace_baseline_spin.isEnabled()
    for wavelength in CUSTOM_PROFILE.wavelengths:
        _, displayed = window._curves[(wavelength, 0)].getData()
        np.testing.assert_allclose(displayed, [0.0, 0.0, 10.0], atol=1e-5)

    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData("absolute"))
    assert not window.trace_baseline_spin.isEnabled()
    _, absolute = window._curves[(Wavelength.RED_565, 0)].getData()
    np.testing.assert_allclose(absolute, [10_000.0, 10_000.0, 11_000.0])


def test_gui_shows_the_rwd_profile_when_rwd_is_selected(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window.show()
    custom_camera = window._session_template.camera

    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))

    assert list(window.channel_checks) == list(RWD_PROFILE.wavelengths)
    slider = window.channel_voltages[Wavelength.GREEN_470]
    assert slider.maximum() == 1000
    assert window.channel_intensity_entries[Wavelength.GREEN_470].text() == "5.0 %"
    slider.setValue(125)
    assert window.channel_intensity_entries[Wavelength.GREEN_470].text() == "12.5 %"
    camera = window._session_template.camera
    assert (camera.width_px, camera.height_px) == (728, 544)
    for wavelength, group in window.wavelength_image_groups.items():
        assert group.isHidden() is (wavelength not in RWD_PROFILE.wavelengths)
    for wavelength_nm, check in window.trace_wavelength_checks.items():
        assert check.isVisible() is (wavelength_nm in (410, 470, 560))

    config = window._build_config()
    assert config.source == RWDSourceConfig()
    assert [channel.wavelength_nm for channel in config.channels] == list(RWD_PROFILE.wavelengths)
    green = config.channels[1]
    assert (green.voltage_v, green.power_percent) == (None, 12.5)
    assert all(roi.has_camera2_geometry for roi in config.rois)
    assert set(config.display.visible_wavelengths) <= {410, 470, 560}

    window.source_combo.setCurrentIndex(window.source_combo.findData("custom"))

    assert list(window.channel_checks) == list(CUSTOM_PROFILE.wavelengths)
    assert window._session_template.camera == custom_camera
    config = window._build_config()
    assert config.source != RWDSourceConfig()
    assert all(channel.power_percent is None for channel in config.channels)
    assert not any(roi.has_camera2_geometry for roi in config.rois)


def test_gui_round_trips_rwd_settings_with_camera2_circles(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    original = demo_config(tmp_path, fiber_count=2, system="rwd")
    payload = original.model_dump()
    payload["channels"][0]["power_percent"] = 7.5
    payload["channels"][2]["enabled"] = False
    payload["rois"][1].update(
        camera2_center_x_px=400.0, camera2_center_y_px=300.0, camera2_radius_px=30.0
    )
    original = SessionConfig.model_validate(payload)

    window._apply_configuration(original)

    assert window.source_combo.currentData() == "rwd"
    assert window.channel_intensity_entries[Wavelength.CONTROL_410].text() == "7.5 %"
    rebuilt = window._build_config()
    assert [channel.enabled for channel in rebuilt.channels] == [True, True, False]
    assert rebuilt.channels[0].power_percent == 7.5
    assert rebuilt.camera.model_dump(exclude={"raw_capture"}) == original.camera.model_dump(
        exclude={"raw_capture"}
    )
    assert (
        rebuilt.rois[1].camera2_center_x_px,
        rebuilt.rois[1].camera2_center_y_px,
        rebuilt.rois[1].camera2_radius_px,
    ) == (400.0, 300.0, 30.0)


def test_gui_live_view_streams_both_cameras_and_stops_the_hardware(qtbot, tmp_path: Path) -> None:
    benches = []

    def rig_factory(config):
        bench = Bench(config)
        benches.append(bench)
        return bench.rig

    window = MainWindow(output_directory=tmp_path, default_fibers=1, rig_factory=rig_factory)
    qtbot.addWidget(window)
    window.show()
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))

    window.tabs.setCurrentIndex(1)
    assert window.live_button.window() is window
    assert window.tabs.widget(1).isAncestorOf(window.live_button)
    qtbot.mouseClick(window.live_button, Qt.MouseButton.LeftButton)
    assert window.tabs.currentIndex() == 1
    assert window.live_button.isEnabled()
    assert window.live_button.text() == "Stop live view"
    assert window.stop_button.isEnabled() and not window.preview_button.isEnabled()
    qtbot.waitUntil(lambda: {1, 2} <= set(window._last_camera_images), timeout=WAIT_MS)
    assert benches[-1].board.state.light_on
    qtbot.mouseClick(window.live_button, Qt.MouseButton.LeftButton)  # stops it
    qtbot.waitUntil(lambda: window._thread is None, timeout=WAIT_MS)

    assert window.last_error is None, window.last_error
    benches[-1].assert_all_off()
    assert window.live_button.isEnabled()
    assert window.live_button.text() == "Live view"
    assert "Live view stopped" in window.live_status.text()
    assert not list(tmp_path.glob("*.nwb"))
    assert not list(tmp_path.glob("*.photometry-spool"))
    np.testing.assert_array_equal(window._image_item_cam2.image, window._last_camera_images[2])
    np.testing.assert_array_equal(window._image_item.image, window._last_camera_images[1])


def test_gui_auto_contrast_is_display_only(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    image = np.full((40, 40), 10, dtype=np.uint16)
    image[10:20, 10:20] = 200

    assert window.auto_contrast_check.isChecked()
    low, high = window._display_levels(image)
    assert low == 10 and 150 < high <= 200
    window.auto_contrast_check.setChecked(False)
    assert window._display_levels(image) == (0.0, 4095.0)
    assert image.max() == 200


def test_gui_camera_controls_follow_the_system_and_round_trip(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    custom = window._session_template.camera
    camera_panel = window.camera_settings_group
    assert camera_panel.fps_spin.value() == round(custom.requested_fps)
    assert camera_panel.exposure_spin.value() == pytest.approx(custom.exposure_us / 1000)

    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    assert (camera_panel.fps_spin.minimum(), camera_panel.fps_spin.maximum()) == (10, 120)
    assert camera_panel.fps_spin.value() == 20
    assert camera_panel.exposure_spin.maximum() == pytest.approx(47.37)
    assert camera_panel.exposure_spin.minimum() == pytest.approx(0.5)
    camera_panel.fps_spin.setValue(50)
    assert camera_panel.exposure_spin.maximum() == pytest.approx(17.37)
    camera_panel.exposure_max_button.click()
    camera_panel.gain_spin.setValue(12.5)
    assert "17.37 ms" in camera_panel.hint.text()

    config = window._build_config()
    assert config.camera.requested_fps == 50.0
    assert config.camera.exposure_us == 17_370
    assert config.camera.gain == 12.5

    window.source_combo.setCurrentIndex(window.source_combo.findData("custom"))
    assert camera_panel.fps_spin.value() == round(custom.requested_fps)
    window._apply_configuration(config)
    assert (camera_panel.fps_spin.value(), camera_panel.gain_spin.value()) == (50, 12.5)
    assert window._build_config().camera == config.camera


def test_gui_live_view_applies_gain_live_and_restarts_for_timing(qtbot, tmp_path: Path) -> None:
    benches = []

    def rig_factory(config):
        bench = Bench(config)
        benches.append(bench)
        return bench.rig

    window = MainWindow(output_directory=tmp_path, default_fibers=1, rig_factory=rig_factory)
    qtbot.addWidget(window)
    window.show()
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    window.start_live_view()
    qtbot.waitUntil(lambda: bool(window._last_camera_images), timeout=WAIT_MS)
    camera_panel = window.camera_settings_group
    assert camera_panel.isEnabled()

    camera_panel.gain_spin.setValue(20.0)
    qtbot.waitUntil(
        lambda: benches[-1].cameras is not None and benches[-1].cameras.gain_db == 20.0,
        timeout=WAIT_MS,
    )
    assert len(benches) == 1

    camera_panel.fps_spin.setValue(25)
    qtbot.waitUntil(lambda: len(benches) == 2 and window._thread is not None, timeout=WAIT_MS)
    benches[0].assert_all_off()
    qtbot.waitUntil(lambda: bool(benches[1].board.runs), timeout=WAIT_MS)
    assert benches[1].board.runs[0].frame_rate_hz == 25
    window.stop_recording()
    qtbot.waitUntil(lambda: window._thread is None, timeout=WAIT_MS)
    benches[1].assert_all_off()
    assert window.last_error is None, window.last_error


def test_gui_device_check_shows_each_device(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.hardware.rwd_devices import DeviceStatus, RWDDeviceReport

    calls = []

    def checker(config):
        calls.append(config)
        return RWDDeviceReport(
            DeviceStatus("Controller", True, "R821 on COM3, firmware 2.0.0, build 37619"),
            (
                DeviceStatus("Camera 1 (410/470 nm)", True, "1800 U-040m, serial 0721G"),
                DeviceStatus("Camera 2 (560 nm)", False, "no camera with DeviceUserID 2"),
            ),
        )

    window = MainWindow(output_directory=tmp_path, default_fibers=1, device_checker=checker)
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    assert calls == []  # tests never auto-check real hardware

    window.start_device_check()
    qtbot.waitUntil(lambda: window._device_thread is None, timeout=WAIT_MS)

    assert len(calls) == 1
    assert (
        window.rwd_group.device_labels["controller"].text().startswith("✓ Controller: R821 on COM3")
    )
    assert window.rwd_group.device_labels["camera2"].property("state") == "failed"
    assert window.last_device_report is not None and not window.last_device_report.ok
    assert window.live_button.isEnabled()


def test_gui_checks_devices_automatically_in_the_application(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.hardware.rwd_devices import DeviceStatus, RWDDeviceReport

    calls = []
    ok = DeviceStatus("x", True, "ok")

    def checker(config):
        calls.append(config)
        return RWDDeviceReport(ok, (ok, ok))

    window = MainWindow(
        output_directory=tmp_path, default_fibers=1, device_checker=checker, auto_check_devices=True
    )
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    qtbot.waitUntil(lambda: len(calls) == 1 and window._device_thread is None, timeout=WAIT_MS)
    window.source_combo.setCurrentIndex(window.source_combo.findData("custom"))
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    qtbot.waitUntil(lambda: len(calls) == 2 and window._device_thread is None, timeout=WAIT_MS)


def test_gui_roi_diameters_can_be_typed_per_camera(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    editor = window.fibers_group.editors[0]
    before = window._build_config().rois[0]
    assert editor.diameter_spins[1].value() == pytest.approx(2 * before.radius_px)
    assert (editor.diameter_spins[1].minimum(), editor.diameter_spins[1].maximum()) == (40, 544)

    editor.diameter_spins[1].setValue(80.0)
    editor.diameter_spins[2].setValue(120.0)

    after = window._build_config().rois[0]
    assert after.radius_px == pytest.approx(40.0)
    assert (after.center_x_px, after.center_y_px) == pytest.approx(
        (before.center_x_px, before.center_y_px)
    )
    assert after.camera2_radius_px == pytest.approx(60.0)

    # Dragging a circle smaller than OFRS's 40 px minimum snaps back to it.
    circle = window._roi_items[0]
    circle.setSize([20, 20])
    assert editor.diameter_spins[1].value() == pytest.approx(40.0)
    assert window._build_config().rois[0].radius_px == pytest.approx(20.0)

    window.source_combo.setCurrentIndex(window.source_combo.findData("custom"))
    assert editor.diameter_spins[1].maximum() == 256


def test_gui_live_view_warms_up_the_leds_before_recording(
    qtbot, tmp_path: Path, monkeypatch
) -> None:
    clock = [0.0]
    asked: list[str] = []

    def question(_parent, _title, text, *_args):
        asked.append(text)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", question)
    window = MainWindow(
        output_directory=tmp_path,
        default_fibers=1,
        rig_factory=lambda config: Bench(config).rig,
        clock=lambda: clock[0],
    )
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    assert "LEDs cold" in window.rwd_group.warmup_label.text()

    # Cold LEDs: the reminder appears and "No" leaves recording unstarted.
    window._preview_signature = window._configuration_signature(window._build_config())
    window.start_recording()
    assert window._thread is None
    assert "have been on for 0:00" in asked[-1]

    window.start_live_view()
    qtbot.waitUntil(lambda: window._warmup.leds_are_on, timeout=WAIT_MS)
    clock[0] += 120
    window._update_warmup_label()
    assert "Warming up: 2:00 of 5:00" in window.rwd_group.warmup_label.text()
    clock[0] += 180
    window._update_warmup_label()
    assert window.rwd_group.warmup_label.text().startswith("✓ LEDs warmed up")
    window.stop_recording()
    qtbot.waitUntil(lambda: window._thread is None, timeout=WAIT_MS)
    assert not window._warmup.leds_are_on

    clock[0] += 60  # a preview's worth of gap keeps the warm-up
    asked.clear()
    assert window._confirm_warmup() and not asked
    clock[0] += 200
    assert not window._confirm_warmup() and asked
    window.rwd_group.warmup_check.setChecked(False)
    assert window._confirm_warmup()


def test_gui_simulator_runs_do_not_count_as_led_warm_up(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window.start_live_view()
    qtbot.waitUntil(lambda: bool(window._last_camera_images), timeout=WAIT_MS)
    assert not window._warmup.leds_are_on
    window.stop_recording()
    qtbot.waitUntil(lambda: window._thread is None, timeout=WAIT_MS)


def test_gui_start_and_stop_options_round_trip_without_a_new_preview(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    assert window.start_delay_spin.isHidden() and window.stop_ttl_line_combo.isHidden()
    window._preview_signature = window._configuration_signature(window._build_config())

    window.start_mode_combo.setCurrentIndex(window.start_mode_combo.findData("ttl"))
    window.start_ttl_line_combo.setCurrentIndex(2)
    window.start_ttl_edge_combo.setCurrentIndex(1)
    window.stop_mode_combo.setCurrentIndex(window.stop_mode_combo.findData("ttl"))
    window.stop_ttl_line_combo.setCurrentIndex(1)
    assert not window.start_ttl_line_combo.isHidden() and window.start_delay_spin.isHidden()
    assert window._duration_label.text() == "Maximum length"

    config = window._build_config()
    assert config.recording.model_dump() == {
        "start": "ttl",
        "start_delay_s": 10.0,
        "start_ttl_line": 3,
        "start_ttl_edge": "falling",
        "stop": "ttl",
        "stop_ttl_line": 2,
        "stop_ttl_edge": "rising",
        "excitation": "continuous",
        "excitation_on_s": 60.0,
        "excitation_off_s": 240.0,
    }
    assert window._preview_signature == window._configuration_signature(config)

    assert window.excitation_on_spin.isHidden()
    window.excitation_mode_combo.setCurrentIndex(1)
    window.excitation_on_spin.setValue(30)
    assert not window.excitation_off_spin.isHidden()
    sequential = window._build_config().recording
    assert (sequential.excitation, sequential.excitation_on_s) == ("sequential", 30.0)
    window.excitation_mode_combo.setCurrentIndex(0)
    window.stop_mode_combo.setCurrentIndex(window.stop_mode_combo.findData("manual"))
    assert window.duration_spin.isEnabled()
    assert window._duration_label.text() == "Expected length"
    assert window._build_config().recording_limit_s == 24 * 60 * 60

    window._apply_configuration(config)
    assert window._build_config().recording == config.recording
    assert window.duration_spin.isEnabled()


def test_gui_cancels_a_recording_still_waiting_to_start(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1, default_duration_s=1.0)
    qtbot.addWidget(window)
    run_preview_until_checked(window, qtbot)
    window.start_mode_combo.setCurrentIndex(window.start_mode_combo.findData("delayed"))
    window.start_delay_spin.setValue(60.0)
    assert window.start_button.isEnabled()

    window.start_recording()
    qtbot.waitUntil(
        lambda: "Waiting for a 60 s delay" in window.live_status.text(), timeout=WAIT_MS
    )
    window.stop_recording()
    qtbot.waitUntil(lambda: window._thread is None, timeout=WAIT_MS)

    assert window.last_error is None
    assert window.last_result is None
    assert "nothing was recorded" in window.live_status.text()
    assert window.start_button.isEnabled()  # the passed preview still counts
    assert not list(tmp_path.rglob("*.nwb"))
    assert not list(tmp_path.rglob("*.photometry-spool"))


def test_gui_records_markers_and_named_ttl_events_and_draws_them(qtbot, tmp_path: Path) -> None:
    import pyqtgraph as pg
    from pynwb import NWBHDF5IO

    window = MainWindow(output_directory=tmp_path, default_fibers=1, default_duration_s=2.5)
    qtbot.addWidget(window)
    window.events_group.marker_name_edits["1"].setText("Tone")
    check, line, low, high, name = window.events_group.ttl_event_rows[0]
    check.setChecked(True)
    line.setCurrentIndex(line.findData(1))
    low.setValue(50)
    high.setValue(150)
    name.setText("Lever")
    assert list(window.marker_buttons) == ["1"]
    assert not window.marker_buttons["1"].isEnabled()
    run_preview_until_checked(window, qtbot)

    window.start_recording()
    qtbot.waitUntil(lambda: window._trace_latest_s is not None, timeout=WAIT_MS)
    assert window.marker_buttons["1"].isEnabled()
    window.mark_event("1", "key")
    qtbot.mouseClick(window.marker_buttons["1"], Qt.MouseButton.LeftButton)
    window.mark_event("7", "key")  # no marker on key 7
    qtbot.waitUntil(lambda: window._thread is None, timeout=30_000)

    assert window.last_error is None, window.last_error
    with NWBHDF5IO(window.last_result.report.path, mode="r", load_namespaces=True) as io:
        marks = io.read().events["event_marks"].to_dataframe()
    operator = marks[marks["source"] != "ttl"]
    assert sorted(operator["source"]) == ["button", "key"]
    assert set(operator["event_name"]) == {"Tone"}
    ttl = marks[marks["source"] == "ttl"]
    assert ttl["timestamp"].round(6).tolist() == [0.0, 1.0, 2.0]
    assert set(ttl["event_name"]) == {"Lever"}
    assert "pulse of 100 ms" in ttl["detail"].iloc[0]
    # Event marks, not the thinner TTL edge lines drawn beside them.
    drawn = [
        item
        for item in window.trace_plots[0].items
        if isinstance(item, pg.InfiniteLine) and item.pen.widthF() != 1
    ]
    assert len(drawn) == len(window._event_marks_shown) >= 4
    assert not window.marker_buttons["1"].isEnabled()


def test_gui_event_settings_round_trip(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    _check, label, edges = window.events_group.ttl_input_rows[3]
    label.setText("lick")
    edges.setCurrentIndex(edges.findData("rising"))
    window.events_group.ttl_input_rows[4][0].setChecked(False)
    window.events_group.marker_name_edits["2"].setText("Shock")
    rule = window.events_group.ttl_event_rows[1]
    rule[0].setChecked(True)
    rule[1].setCurrentIndex(rule[1].findData(2))
    rule[4].setText("Reward")

    config = window._build_config()

    assert [(t.line, t.label, t.edges.value) for t in config.ttl_inputs] == [
        (1, "behavior_1", "both"),
        (2, "behavior_2", "both"),
        (3, "lick", "rising"),
    ]
    assert [(m.key, m.name) for m in config.event_markers] == [("2", "Shock")]
    assert [(r.line, r.name) for r in config.ttl_events] == [(2, "Reward")]
    window._apply_configuration(demo_config(tmp_path, fiber_count=1))
    assert window._build_config().event_markers == ()
    window._apply_configuration(config)
    rebuilt = window._build_config()
    assert (rebuilt.ttl_inputs, rebuilt.event_markers, rebuilt.ttl_events) == (
        config.ttl_inputs,
        config.event_markers,
        config.ttl_events,
    )
    assert list(window.marker_buttons) == ["2"]


def test_gui_dff_control_fit_takes_f0_from_the_fitted_control(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=1))
    times = np.arange(0.0, 10.0, 0.1)
    control = 100.0 + 5.0 * np.sin(times)
    window._traces.load((405, 0), times, control)
    signal_times = times + 0.03
    # Signal = 3 x control + 20, plus a 10 % transient over the last second.
    signal = 3.0 * (100.0 + 5.0 * np.sin(signal_times)) + 20.0
    signal[-10:] *= 1.1
    window._traces.load((470, 0), signal_times, signal)
    window._trace_first_s = 0.0
    window._trace_latest_s = float(signal_times[-1])
    window._set_trace_horizon(None)

    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData("dff_fit"))

    assert "control hidden" in window.trace_baseline_hint.text()
    _, displayed = window._curves[(470, 0)].getData()
    assert np.nanmax(np.abs(displayed[:50])) < 2.0
    assert np.nanmedian(displayed[-10:]) > 7.0
    assert not window._curves[(405, 0)].isVisible() and window._curves[(470, 0)].isVisible()
    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData("dff_rolling"))
    assert window._curves[(405, 0)].isVisible()
    assert "preceding window" in window.trace_baseline_hint.text()
    _, rolling = window._curves[(470, 0)].getData()
    assert np.isfinite(rolling).all()
    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData("dff_fit"))
    assert window._build_config().display.mode == "dff_fit"


def test_control_fit_hides_the_control_on_curves_built_later(qtbot, tmp_path: Path) -> None:
    # Saved defaults can select control-fit dF/F before a preview builds its curves.
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData("dff_fit"))

    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=2))

    for index in range(2):
        assert not window._curves[(405, index)].isVisible()
        assert window._curves[(470, index)].isVisible()


def _fill_traces(window, swings: dict[int, tuple[float, float]], rows: int) -> None:
    """Give each wavelength a baseline level and a relative sine swing."""
    times = np.arange(0.0, 10.0, 0.1)
    for wavelength, (level, swing) in swings.items():
        for index in range(rows):
            values = level * (1 + swing * np.sin(times))
            window._traces.load((wavelength, index), times + 0.01 * index, values)
    window._trace_first_s = 0.0
    window._trace_latest_s = float(times[-1])
    window._set_trace_horizon(None)


def _set_mode(window, mode: str) -> None:
    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData(mode))


def test_red_traces_get_their_own_right_axis_in_dff_only(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=2))
    # 470 swings by 1 % and 565 by 50 %: on one dF/F axis 470 would look flat.
    _fill_traces(window, {405: (90.0, 0.01), 470: (100.0, 0.01), 565: (3000.0, 0.5)}, rows=2)

    _set_mode(window, "absolute")  # one unit, so one shared axis
    for row in range(2):
        plot = window.trace_plots[row]
        assert all(window._curves[(nm, row)].getViewBox() is plot.vb for nm in (405, 470, 565))
        assert not plot.getAxis("right").isVisible()
    assert "565 nm" in window.trace_plots[0].legend.items[2][1].text

    _set_mode(window, "dff")
    for row in range(2):
        plot = window.trace_plots[row]
        secondary = window.trace_secondary_views[row]
        assert window._curves[(405, row)].getViewBox() is plot.vb
        assert window._curves[(470, row)].getViewBox() is plot.vb
        assert window._curves[(565, row)].getViewBox() is secondary
        right = plot.getAxis("right")
        assert right.isVisible() and right.linkedView() is secondary
        assert right.textPen().color().name() == "#e05fa0"
        assert secondary.zValue() < plot.vb.zValue()  # mouse gestures reach the main view
        plot.vb.updateAutoRange()
        secondary.updateAutoRange()
        left_low, left_high = plot.vb.viewRange()[1]
        right_low, right_high = secondary.viewRange()[1]
        assert left_high - left_low < 10  # 470 fills the left axis
        assert right_high - right_low > 50  # 565 fills its own

    window.trace_wavelength_checks[565].setChecked(False)
    assert not window.trace_plots[0].getAxis("right").isVisible()
    window.trace_wavelength_checks[565].setChecked(True)
    assert window.trace_plots[0].getAxis("right").isVisible()

    window._apply_theme("light")
    assert window.trace_plots[0].getAxis("right").textPen().color().name() == "#e05fa0"

    _set_mode(window, "absolute")
    assert window._curves[(565, 0)].getViewBox() is window.trace_plots[0].vb
    assert not window.trace_plots[0].getAxis("right").isVisible()


def test_vertical_zoom_takes_the_same_slice_of_the_right_axis(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=1))
    main, secondary = window.trace_view_boxes[0], window.trace_secondary_views[0]
    main.setYRange(0.0, 100.0, padding=0.0)
    secondary.setYRange(1000.0, 2000.0, padding=0.0)

    main.zoom_y(25.0, 75.0)

    assert np.allclose(main.viewRange()[1], (25.0, 75.0))
    assert np.allclose(secondary.viewRange()[1], (1250.0, 1750.0))
    window._reset_trace_zoom()
    assert secondary.autoRangeEnabled()[1]


def test_rows_without_a_red_wavelength_hide_the_right_axis(qtbot, tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1)
    channels = tuple(
        channel.model_copy(update={"enabled": int(channel.wavelength_nm) != 565})
        for channel in config.channels
    )
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window._prepare_trace_curves(config.model_copy(update={"channels": channels}))

    assert not window.trace_plots[0].getAxis("right").isVisible()


def test_gui_measures_led_power_after_asking(qtbot, tmp_path: Path, monkeypatch) -> None:
    from driftless_photometry.hardware.rwd_devices import LEDPowerReading

    events = []

    class Meter:
        def close(self):
            events.append("closed")

    def measurer(config, meter):
        events.append([int(c.wavelength_nm) for c in config.enabled_channels])
        return (LEDPowerReading(470, 5.0, 0.123, 0.001, 10),)

    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(QMessageBox, "question", lambda *args: next(answers))
    window = MainWindow(
        output_directory=tmp_path,
        default_fibers=1,
        power_meter_factory=Meter,
        power_measurer=measurer,
    )
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))

    window.start_power_measurement()  # "No"
    assert window._device_thread is None and not events
    window.start_power_measurement()
    qtbot.waitUntil(lambda: window._device_thread is None, timeout=WAIT_MS)

    assert events == [[410, 470, 560], "closed"]
    assert "470 nm at 5 %: 0.123 mW" in window.rwd_group.power_label.text()
    assert window.last_power_readings[0].power_mw == 0.123
    assert window._warmup.warm_s() >= 0 and not window._warmup.leds_are_on


def test_gui_scrolls_settings_and_traces_separately(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=4)
    qtbot.addWidget(window)
    window.resize(1400, 900)
    window.show()
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=4))

    assert window.tabs.widget(0) is not window.controls_scroll
    assert window.controls_scroll.isAncestorOf(window.source_combo)
    assert window.trace_scroll.isAncestorOf(window.trace_workspace)
    assert window.trace_workspace.height() == 4 * 230
    assert window.trace_scroll.viewport().height() < window.trace_workspace.height()
    assert window.height() <= 900

    camera_panel = window.camera_settings_group
    camera_panel.gain_slider.setValue(125)
    assert camera_panel.gain_spin.value() == 12.5
    camera_panel.gain_spin.setValue(3.0)
    assert camera_panel.gain_slider.value() == 30


def test_gui_preview_runs_until_stopped_and_takes_led_power_changes(qtbot, tmp_path: Path) -> None:
    benches = []

    def rig_factory(config):
        bench = Bench(config)
        benches.append(bench)
        return bench.rig

    window = MainWindow(output_directory=tmp_path, default_fibers=1, rig_factory=rig_factory)
    qtbot.addWidget(window)
    window.show()
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    slider = window.channel_voltages[Wavelength.GREEN_470]

    window.start_preview()
    qtbot.waitUntil(lambda: sum(window._camera_images_shown.values()) >= 10, timeout=WAIT_MS)
    assert window._thread is not None  # still running: no fixed length
    assert slider.isEnabled() and not window.channel_checks[Wavelength.GREEN_470].isEnabled()
    slider.setValue(200)  # 20 %
    # The simulated rig floods the event queue, which can starve the 600 ms debounce,
    # so send at once once it is armed.
    assert window._power_timer.isActive()
    window._power_timer.stop()
    window._send_led_powers()
    qtbot.waitUntil(
        lambda: any(run.led_value[RWDLed.LED_470] == 2000 for run in benches[-1].board.runs),
        timeout=WAIT_MS,
    )
    seen = sum(window._camera_images_shown.values())
    qtbot.waitUntil(lambda: sum(window._camera_images_shown.values()) >= seen + 6, timeout=WAIT_MS)
    # Dragging follows the slider live (throttled) and sends once more on release; the
    # board keeps one LED cycle, so nothing restarts.
    runs = len(benches[-1].board.runs)
    slider.setSliderDown(True)
    for value in (220, 250, 280, 300):
        slider.setValue(value)
    assert window._power_timer.isActive()
    slider.setSliderDown(False)  # released: sent at once
    qtbot.waitUntil(
        lambda: benches[-1].board.state.led_value[RWDLed.LED_470] == 3000, timeout=WAIT_MS
    )
    assert len(benches[-1].board.runs) == runs
    seen = sum(window._camera_images_shown.values())
    qtbot.waitUntil(lambda: sum(window._camera_images_shown.values()) >= seen + 6, timeout=WAIT_MS)
    window.stop_recording()
    qtbot.waitUntil(lambda: window._thread is None, timeout=WAIT_MS)

    assert window.last_error is None, window.last_error
    assert dict(window.last_preview.final_power_percent)[Wavelength.GREEN_470] == 30.0
    assert window.start_button.isEnabled()  # it ended on the current powers
    assert window.channel_checks[Wavelength.GREEN_470].isEnabled()
    benches[-1].assert_all_off()

    slider.setValue(350)  # a different power needs a new preview
    assert not window.start_button.isEnabled()


def test_gui_starts_on_rwd_when_the_application_default_is_rwd(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1, default_system="rwd")
    qtbot.addWidget(window)

    assert window.source_combo.currentData() == "rwd"
    assert isinstance(window._build_config().source, RWDSourceConfig)


def test_gui_logs_failures_to_the_settings_folder(qtbot, tmp_path: Path, monkeypatch) -> None:
    from driftless_photometry.settings import settings_root

    monkeypatch.setattr(QMessageBox, "critical", lambda *args: None)
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)

    window._on_preview_failed("Traceback: no camera frame within 2 s")

    flush_background_writes()  # the log is written off the GUI thread
    log = (settings_root() / "logs" / "dbf-errors.log").read_text(encoding="utf-8")
    assert "Preview failed" in log and "no camera frame within 2 s" in log


def test_gui_keeps_event_settings_the_panel_cannot_show(qtbot, tmp_path: Path) -> None:
    payload = demo_config(tmp_path, fiber_count=1).model_dump()
    payload["event_markers"] = [{"key": "2", "name": "Tone"}, {"key": "7", "name": "Shock"}]
    payload["ttl_events"] = [
        {"line": 1, "min_width_ms": 10 * i, "max_width_ms": 10 * i + 5, "name": f"E{i}"}
        for i in range(6)
    ]
    config = SessionConfig.model_validate(payload)
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)

    window._apply_configuration(config)
    rebuilt = window._build_config()

    assert [(m.key, m.name) for m in rebuilt.event_markers] == [("2", "Tone"), ("7", "Shock")]
    assert [rule.name for rule in rebuilt.ttl_events] == [f"E{i}" for i in range(6)]
    assert "keys 7" in window.events_group.extra_label.text()
    assert "2 more named TTL event(s)" in window.events_group.extra_label.text()


def test_gui_trace_axis_shows_plain_pixel_intensity(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=1))
    axis = window.trace_plots[0].getAxis("left")

    assert axis.labelText == "Mean pixel intensity" and axis.labelUnits == "counts"
    assert not axis.autoSIPrefix
    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData("dff"))
    assert axis.labelText == "dF/F" and not axis.autoSIPrefix


def test_gui_sets_a_separate_gain_for_rwd_camera_2(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("custom"))
    assert window._build_config().camera.camera2_gain is None

    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    camera_panel = window.camera_settings_group
    camera_panel.gain_slider.setValue(118)
    camera_panel.gain2_slider.setValue(20)
    camera = window._build_config().camera
    assert (camera.gain, camera.camera2_gain) == (11.8, 2.0)

    window._load_camera_controls(camera.model_copy(update={"camera2_gain": 4.5}))
    assert camera_panel.gain2_spin.value() == 4.5 and camera_panel.gain2_slider.value() == 45


def test_gui_sets_its_own_windows_taskbar_identity(monkeypatch) -> None:
    import sys

    from driftless_photometry.gui import app

    calls = []
    shell = type("Shell", (), {"SetCurrentProcessExplicitAppUserModelID": calls.append})
    fake_ctypes = type("CTypes", (), {"windll": type("WinDLL", (), {"shell32": shell})})
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "ctypes", fake_ctypes)

    app._set_windows_app_id()

    assert calls == [app.WINDOWS_APP_ID]


def test_gui_live_view_draws_traces_and_roi_readouts(qtbot, tmp_path: Path) -> None:
    benches = []

    def rig_factory(config):
        bench = Bench(config)
        benches.append(bench)
        return bench.rig

    window = MainWindow(output_directory=tmp_path, default_fibers=1, rig_factory=rig_factory)
    qtbot.addWidget(window)
    window.show()
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))

    window.start_live_view()
    qtbot.waitUntil(
        lambda: all(len(window._traces[(w, 0)].times) >= 2 for w in (410, 470, 560)),
        timeout=WAIT_MS,
    )
    readout = window.calibration_readouts[1].text()
    assert readout.startswith("Fiber 1: ") and readout.endswith("counts @ 470 nm")
    assert window._readout_wavelength(1) == 470
    assert "@ 560 nm" in window.calibration_readouts[2].text()
    fiber = window._current_live_rois()[0].fiber_id
    for wavelength in (410, 470, 560):
        label, name = window._wavelength_roi_value_labels[(wavelength, fiber)]
        qtbot.waitUntil(lambda label=label, name=name: label.toPlainText() != name, timeout=WAIT_MS)
        assert label.toPlainText().startswith(f"{name} · ")
    _, values = window._curves[(470, 0)].getData()
    assert values is not None and len(values) >= 1

    # Moving a circle changes what the traces measure straight away.
    before = window._current_live_rois()
    circle = window._roi_items[0]
    circle.setPos([circle.pos()[0] + 30, circle.pos()[1]])
    assert window._current_live_rois() != before
    window.stop_recording()
    qtbot.waitUntil(lambda: window._thread is None, timeout=WAIT_MS)
    benches[-1].assert_all_off()


def test_gui_draws_ttl_edges_with_toggles_and_keeps_per_roi_notes(qtbot, tmp_path: Path) -> None:
    from pynwb import NWBHDF5IO

    window = MainWindow(output_directory=tmp_path, default_fibers=2, default_duration_s=2.5)
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("custom"))
    run_preview_until_checked(window, qtbot)

    window.start_recording()
    qtbot.waitUntil(lambda: window._trace_latest_s is not None, timeout=WAIT_MS)
    assert window.note_edit.isEnabled()
    assert all(check.isChecked() for check in window.note_roi_checks.values())
    window.note_roi_checks["fiber_01"].setChecked(False)  # only ROI 2
    window.note_edit.setText("fiber 2 bumped")
    window.add_note()
    window.note_roi_checks["fiber_01"].setChecked(True)  # both ROIs
    window.note_edit.setText("saline injection")
    window.add_note()
    qtbot.waitUntil(lambda: window._thread is None, timeout=30_000)
    assert window.last_error is None, window.last_error
    assert not window.note_edit.isEnabled()

    assert window._ttl_edges_shown
    assert any(len(item.positions) for (row, _l), item in window._ttl_items.items() if row == 0)
    window.ttl_line_checks[1].setChecked(False)
    assert all(not item.isVisible() for (_r, line), item in window._ttl_items.items() if line == 1)
    window.ttl_marker_check.setChecked(False)
    assert all(not item.isVisible() for item in window._ttl_items.values())
    history = window.notes_history.toPlainText()
    assert "ROI 2 · fiber 2 bumped" in history
    assert "ROI 1, ROI 2 · saline injection" in history

    paths = [report.path for report in window.last_result.reports]
    tables = []
    for path in paths:
        with NWBHDF5IO(path, mode="r", load_namespaces=True) as io:
            marks = io.read().events["event_marks"].to_dataframe()
        tables.append(marks[marks["source"] == "note"][["event_name", "fiber_id"]].values.tolist())
    assert tables[0] == [["saline injection", "fiber_01"]]
    assert sorted(map(tuple, tables[1])) == [
        ("fiber 2 bumped", "fiber_02"),
        ("saline injection", "fiber_02"),
    ]


def test_gui_assigns_ttl_inputs_to_rois(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    assert window.events_group.ttl_roi_buttons[1].text() == "All ROIs"

    window.events_group.toggle_input_roi(1, "fiber_02", True)
    assert window.events_group.ttl_roi_buttons[1].text() == "ROI 2"
    config = window._build_config()
    assert next(t for t in config.ttl_inputs if t.line == 1).fiber_ids == ("fiber_02",)
    assert config.ttl_lines_for("fiber_01") == {2, 3, 4}

    window.events_group.set_input_rois(1, ())
    window._apply_configuration(config)
    assert window.events_group.ttl_roi_buttons[1].text() == "ROI 2"
    assert window._build_config().ttl_inputs == config.ttl_inputs


def test_gui_rows_menu_shows_only_checked_roi_traces(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=6)
    qtbot.addWidget(window)
    window.resize(1400, 900)
    window.show()
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=6))
    assert window.trace_workspace.height() == 6 * 230
    assert len(window.trace_row_actions) == 6
    assert window.trace_rows_button.text() == "All ROIs"

    window.trace_rows_menu.actions()[1].trigger()  # Select none
    assert not any(plot.isVisible() for plot in window.trace_plots.values())
    assert window.trace_rows_button.text() == "None"
    window.trace_row_actions[3].setChecked(True)  # ROI 4 alone fills the trace area
    qtbot.waitUntil(
        lambda: window.trace_plots[3].height() >= window.trace_scroll.viewport().height() - 30,
        timeout=WAIT_MS,
    )
    assert [plot.isVisible() for plot in window.trace_plots.values()] == [
        False,
        False,
        False,
        True,
        False,
        False,
    ]
    viewport = window.trace_scroll.viewport().height()
    assert window.trace_workspace.height() >= viewport - 4
    assert window.trace_plots[3].height() >= viewport - 30 > 230
    assert window.trace_plots[3].getAxis("bottom").labelText.startswith("Session time")
    assert window.trace_plots[3].getAxis("bottom").label.isVisible()
    assert window.trace_rows_button.text() == "ROI 4"

    window.trace_row_actions[1].setChecked(True)  # two rows share the area
    qtbot.waitUntil(
        lambda: abs(window.trace_plots[1].height() - window.trace_plots[3].height()) < 30,
        timeout=WAIT_MS,
    )
    assert window.trace_rows_button.text() == "ROI 2, ROI 4"
    assert window.trace_plots[1].isVisible() and window.trace_plots[3].isVisible()
    assert window.trace_workspace.height() >= max(2 * 230, viewport - 4)
    assert abs(window.trace_plots[1].height() - window.trace_plots[3].height()) < 30
    assert not window.trace_plots[1].getAxis("bottom").label.isVisible()  # only the bottom row

    window.trace_rows_menu.actions()[0].trigger()  # Select all
    qtbot.waitUntil(
        lambda: all(plot.isVisible() for plot in window.trace_plots.values()), timeout=WAIT_MS
    )
    assert all(plot.isVisible() for plot in window.trace_plots.values())
    assert all(action.isChecked() for action in window.trace_row_actions.values())
    assert window.trace_workspace.height() == 6 * 230

    window.trace_row_actions[0].setChecked(False)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=6))  # next run keeps it
    assert not window.trace_row_actions[0].isChecked()
    assert not window.trace_plots[0].isVisible()
    assert window.trace_rows_button.text() == "5 of 6 ROIs"


def test_gui_names_each_roi_beside_its_circle(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=3)
    qtbot.addWidget(window)
    circles = window._roi_items + window._roi_items_cam2
    assert len(window._roi_labels) == len(circles)
    names = [label.toPlainText() for _plot, label in window._roi_labels]
    assert names[:3] == ["ROI 1 - Fiber 1", "ROI 2 - Fiber 2", "ROI 3 - Fiber 3"]

    window.fibers_group.editors[1].label_edit.setText("NAc left")
    assert window._roi_labels[1][1].toPlainText() == "ROI 2 - NAc left"

    circle = window._roi_items[0]
    circle.setPos((200.0, 150.0))  # dragging moves the label with it
    x, y, radius = window._circle_geometry(circle)
    label = window._roi_labels[0][1]
    assert label.pos().x() == pytest.approx(x)
    assert label.pos().y() == pytest.approx(y - radius - 2)

    window.fibers_group.editors[2].enabled_check.setChecked(False)
    assert window._roi_labels[2][1].opacity() == pytest.approx(0.25)

    shown = [w for w in window.wavelength_image_plots if w in window._active_profile.wavelengths]
    texts = [
        item for _plot, item in window._wavelength_roi_overlays if hasattr(item, "toPlainText")
    ]
    assert len(texts) == 3 * len(shown)
    assert "ROI 2 - NAc left" in {item.toPlainText() for item in texts}


@pytest.mark.parametrize("kind", ["preview", "recording"])
def test_gui_rows_ticked_back_after_none_fill_the_trace_area(qtbot, tmp_path: Path, kind) -> None:
    # Ticking rows back keeps the workspace height, so no resize re-lays them out.
    window = MainWindow(output_directory=tmp_path, default_fibers=5)
    qtbot.addWidget(window)
    window.resize(2000, 1400)
    window.show()
    window._operation_kind = kind
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=5))
    window.trace_rows_menu.actions()[1].trigger()  # Select none
    viewport = window.trace_scroll.viewport().height()
    assert viewport > 230
    window.trace_row_actions[0].setChecked(True)
    qtbot.waitUntil(lambda: window.trace_plots[0].height() >= viewport - 40, timeout=WAIT_MS)
    window.trace_row_actions[1].setChecked(True)
    qtbot.waitUntil(
        lambda: min(window.trace_plots[row].height() for row in (0, 1)) > viewport / 2 - 60,
        timeout=WAIT_MS,
    )
    heights = [window.trace_plots[row].height() for row in (0, 1)]
    assert sum(heights) >= viewport - 40
    assert min(heights) > viewport / 2 - 60


def test_gui_locks_roi_circles_and_applies_one_diameter_to_all(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=3)
    qtbot.addWidget(window)
    first = window._roi_items[0]
    x, y, _r = window._circle_geometry(window._roi_items[2])
    first.setSize([60.0, 60.0])
    window.fibers_group.editors[0].apply_diameter_button.click()
    for circle in window._roi_items:
        assert window._circle_geometry(circle)[2] == pytest.approx(30.0)
    assert window._circle_geometry(window._roi_items[2])[:2] == pytest.approx((x, y))
    assert window.fibers_group.editors[2].diameter_spins[1].value() == pytest.approx(60.0)

    window.fibers_group.roi_lock_check.setChecked(True)
    assert not any(circle.translatable for circle in window._roi_items)
    assert not any(h.isVisible() for c in window._roi_items for h in c.getHandles())
    assert not window.fibers_group.editors[1].diameter_spins[1].isEnabled()
    assert not window.fibers_group.editors[1].apply_diameter_button.isEnabled()
    assert not window.fibers_group.fiber_count_spin.isEnabled()  # the ROI count is locked too
    window.fibers_group.fiber_count_spin.setValue(4)  # loaded settings still rebuild locked circles
    assert len(window._roi_items) == 4
    assert not any(circle.translatable for circle in window._roi_items)

    window.fibers_group.roi_lock_check.setChecked(False)
    assert all(circle.translatable for circle in window._roi_items)
    assert window.fibers_group.editors[3].diameter_spins[1].isEnabled()
    assert window.fibers_group.fiber_count_spin.isEnabled()


def test_gui_roi_count_stays_locked_through_a_preview(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window.fibers_group.roi_lock_check.setChecked(True)
    window._set_busy_controls(True)
    window._set_busy_controls(False)
    assert not window.fibers_group.fiber_count_spin.isEnabled()


def test_gui_camera_and_fiber_tab_is_not_scrollable(qtbot, tmp_path: Path) -> None:
    from PySide6.QtWidgets import QScrollArea

    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    index = next(i for i in range(window.tabs.count()) if "fiber ROIs" in window.tabs.tabText(i))
    page = window.tabs.widget(index)
    assert not isinstance(page, QScrollArea)
    assert window.fibers_group.fiber_count_spin.window() is window
    assert not any(
        isinstance(parent, QScrollArea)
        for parent in _ancestors(window.camera_calibration_group, page)
    )


def _ancestors(widget, stop):
    parent = widget.parentWidget()
    while parent is not None and parent is not stop:
        yield parent
        parent = parent.parentWidget()


def test_gui_bleach_runs_the_leds_for_a_set_time_then_logs_it(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.gui.bleach import BleachDialog, BleachPlan, led_duty_fraction

    benches = []

    def rig_factory(config):
        bench = Bench(config)
        benches.append(bench)
        return bench.rig

    window = MainWindow(output_directory=tmp_path, default_fibers=1, rig_factory=rig_factory)
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    assert window._preparation_events() == ()

    dialog = BleachDialog(window, wavelengths_nm=(410, 470), duty_fraction=0.3, uses_percent=True)
    assert not dialog.start_button.isEnabled()  # safety confirmation first
    dialog.safety_check.setChecked(True)
    assert dialog.start_button.isEnabled() and dialog.plan().duration_s == 600.0
    assert led_duty_fraction(47_370, 20, 3) == pytest.approx(0.3158, abs=1e-4)

    window.start_bleach(BleachPlan(duration_s=1.5, percent=80))
    assert window.live_button.text() == "Stop bleaching"
    assert not window.bleach_button.isEnabled()
    assert all(c.power_percent == 80 for c in window._bleach["config"].channels if c.power_percent)
    # It stops by itself; the record exists only if frames arrived with the LEDs lit.
    qtbot.waitUntil(lambda: window._thread is None, timeout=30_000)

    assert window.last_error is None, window.last_error
    benches[-1].assert_all_off()
    assert window.live_button.text() == "Live view" and window.bleach_button.isEnabled()
    ((event, detail),) = window._preparation_events()
    assert event == "patch_cord_bleach"
    assert "of 0.025 min at 80 % LED power" in detail
    assert "Patch-cord bleach finished" in window.statusBar().currentMessage()


def test_gui_flags_a_dark_roi_on_its_trace_row(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.live_trace import LiveTracePoint

    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    config = demo_config(tmp_path, fiber_count=2)
    window._prepare_trace_curves(config)
    fibers = [roi.fiber_id for roi in config.enabled_rois]
    wavelength = window._active_trace_wavelengths[0]
    for index in range(80):
        t = index / 20
        window._append_live_trace_points(
            [
                LiveTracePoint(t, fibers[0], wavelength, 1500.0),
                LiveTracePoint(t, fibers[1], wavelength, 12.0),
            ]
        )
    assert window._signal_warnings == {1: f"dark at {wavelength} nm (12 counts)"}
    assert "⚠ dark" in window.trace_plots[1].titleLabel.text
    assert "⚠" not in window.trace_plots[0].titleLabel.text
    for index in range(80, 600):  # reconnected; the brief jump clears after 15 s
        window._append_live_trace_points(
            [
                LiveTracePoint(index / 20, fibers[0], wavelength, 1500.0),
                LiveTracePoint(index / 20, fibers[1], wavelength, 1500.0),
            ]
        )
    assert "⚠" not in window.trace_plots[1].titleLabel.text


def test_smoothed_trace_uses_averages_of_thinned_history(qtbot, tmp_path: Path) -> None:
    # Regression: after thinning, smoothing averaged the kept extremes, so older parts
    # of a long recording looked several times noisier than recent ones.
    from driftless_photometry.live_trace import LiveTracePoint

    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window.resize(1200, 700)
    config = demo_config(tmp_path, fiber_count=1)
    window._prepare_trace_curves(config)
    fiber = config.enabled_rois[0].fiber_id
    wavelength = window._active_trace_wavelengths[0]
    key = (wavelength, 0)
    rng = np.random.default_rng(5)
    rate = 40.0
    for start in range(0, 48_000, 400):
        noise = rng.normal(0.0, 1.0, 400)
        window._append_live_trace_points(
            [
                LiveTracePoint((start + k) / rate, fiber, wavelength, 100.0 + noise[k])
                for k in range(400)
            ]
        )
    assert window._traces[key].thinned  # the history was thinned
    assert len(window._traces[key].means) == len(window._traces[key].times)
    assert sum(window._traces[key].weights) == pytest.approx(48_000)

    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData("absolute"))
    window.trace_smoothing_spin.setValue(1.0)
    window._trace_horizon_s = None
    window._refresh_trace_wavelength(wavelength)
    drawn_times, drawn_values = window._curves[key].getData()
    finite = np.isfinite(drawn_values)
    old = finite & (drawn_times < 300)
    recent = finite & (drawn_times > drawn_times[-1] - 60)
    assert np.ptp(drawn_values[old]) < 1.5 * np.ptp(drawn_values[recent])

    window.trace_smoothing_spin.setValue(0.0)
    window._refresh_trace_wavelength(wavelength)
    _, unsmoothed = window._curves[key].getData()
    assert np.nanmax(unsmoothed) == pytest.approx(max(window._traces[key].values))


def test_long_trace_spans_redraw_at_screen_resolution(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.live_trace import LiveTracePoint

    def redraws(horizon_s: float | None) -> int:
        window = MainWindow(output_directory=tmp_path, default_fibers=1)
        qtbot.addWidget(window)
        config = demo_config(tmp_path, fiber_count=1)
        window._prepare_trace_curves(config)
        window._trace_plot_width_px = lambda: 1000.0
        window._set_trace_horizon(horizon_s)
        fiber = config.enabled_rois[0].fiber_id
        wavelength = window._active_trace_wavelengths[0]
        calls = []
        original = window._refresh_trace_wavelength
        window._refresh_trace_wavelength = lambda nm: calls.append(step) or original(nm)
        for step in range(3000):  # 300 s in 0.1 s display batches
            window._append_live_trace_points(
                [LiveTracePoint(step / 10 + k / 40, fiber, wavelength, 100.0) for k in range(4)]
            )
        return sum(1 for when in calls if when >= 2000)  # the last 100 s

    # A 15 s span on 1000 px redraws every 0.1 s batch. Full spans 200-300 s by then,
    # so a pixel takes 0.2-0.3 s and redraws come every second or third batch.
    assert redraws(15.0) == 1000
    assert 330 <= redraws(None) <= 500


def test_dense_traces_draw_thin_without_antialiasing(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=1))
    window._trace_plot_width_px = lambda: 400.0
    times = np.arange(0.0, 300.0, 0.025)
    for wavelength in window._active_trace_wavelengths:
        window._traces.load((wavelength, 0), times, 100 + np.sin(times))
    window._trace_first_s, window._trace_latest_s = 0.0, float(times[-1])

    window._set_trace_horizon(None)  # 12,000 samples per trace on 400 px
    curve = window._curves[(470, 0)]
    assert curve.opts["pen"].widthF() == 1.0
    assert curve.opts["antialias"] is False
    assert len(curve.getData()[0]) > 400

    window._set_trace_horizon(15.0)  # 600 samples: sparse enough to smooth the line
    window._trace_plot_width_px = lambda: 1000.0
    window._refresh_all_trace_curves()
    assert curve.opts["antialias"] is True


def test_ttl_edges_are_batched_per_row_and_input(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.domain import TTLEdge
    from driftless_photometry.gui.trace_markers import VerticalLinesItem

    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=2))

    def edge(t: float, line: int, n: int) -> TTLEdge:
        return TTLEdge(t, n, line, f"behavior_{line}", "rising", True, n)

    edges = [edge(i * 0.5, 1 + i % 2, i) for i in range(600)]
    window._show_ttl_edges(edges)

    for row in range(2):
        items = [i for i in window.trace_plots[row].items if isinstance(i, VerticalLinesItem)]
        assert len(items) == 2  # one per TTL input, not one per edge
        assert sorted(len(i.positions) for i in items) == [300, 300]
    item = window._ttl_items[(0, 1)]
    window.trace_plots[0].setXRange(0.0, 300.0, padding=0.0)
    assert len(item.visible_positions()) == 300  # line 1's edges, 1 s apart, all in view
    item._pixel_width = lambda: 3.0  # 3 s per pixel: 300 s of view on 100 columns
    assert len(item.visible_positions()) == 100  # one line per pixel column

    window._show_ttl_edges([edge(400.0 + i, 1, 600 + i) for i in range(2000)])
    assert len(window._ttl_edges_shown) == 2000  # only the most recent edges are kept
    assert len(window._ttl_items[(0, 2)].positions) == 0


def test_gui_wavelength_images_show_each_roi_mean_per_window(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.live_trace import LiveTracePoint

    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    config = window._build_config()
    window._prepare_trace_curves(config)
    window._refresh_roi_labels()
    fibers = [roi.fiber_id for roi in config.enabled_rois]
    wavelength = window._active_trace_wavelengths[0]
    label, name = window._wavelength_roi_value_labels[(wavelength, fibers[0])]
    assert label.toPlainText() == name == "ROI 1 - Fiber 1"

    # The label shows the mean of the samples since the last update, not the latest.
    for t, value in ((0.00, 1000.0), (0.05, 2000.0)):
        window._append_live_trace_points(
            [
                LiveTracePoint(t, fibers[0], wavelength, value),
                LiveTracePoint(t, fibers[1], wavelength, 40.0),
            ]
        )
    assert window._roi_value_timer.isActive()
    window._note_roi_saturation(wavelength, config.enabled_rois, (0.0, 0.025))
    window._show_roi_values()
    assert label.toPlainText() == "ROI 1 - Fiber 1 · 1,500"
    second, _ = window._wavelength_roi_value_labels[(wavelength, fibers[1])]
    assert second.toPlainText() == "ROI 2 - Fiber 2 · 40 · 2.5% saturated"

    # A new window starts fresh, and moving a circle keeps the value on its label.
    window._append_live_trace_points([LiveTracePoint(0.1, fibers[0], wavelength, 900.0)])
    window._show_roi_values()
    assert label.toPlainText() == "ROI 1 - Fiber 1 · 900"
    assert second.toPlainText() == "ROI 2 - Fiber 2 · 40 · 2.5% saturated"
    window._show_roi_values()  # nothing new: keep the last values, stop the timer
    assert not window._roi_value_timer.isActive()
    circle = window._roi_items[0]
    circle.setPos([circle.pos()[0] + 10, circle.pos()[1]])
    moved, _ = window._wavelength_roi_value_labels[(wavelength, fibers[0])]
    assert moved.toPlainText() == "ROI 1 - Fiber 1 · 900"

    # The next preview, recording, or live view starts without old values.
    window._prepare_trace_curves(config)
    moved, _ = window._wavelength_roi_value_labels[(wavelength, fibers[0])]
    assert moved.toPlainText() == "ROI 1 - Fiber 1"


def test_gui_crosstalk_test_reads_live_view_and_is_logged(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window.show()
    window._open_crosstalk()
    dialog = window._crosstalk_dialog
    assert dialog is not None and not dialog.dark_button.isEnabled()

    window.start_live_view()
    assert dialog.dark_button.isEnabled()
    dialog.dark_button.click()
    qtbot.waitUntil(lambda: dialog.dark is not None, timeout=20_000)
    assert set(dialog.dark) == set(window._active_trace_wavelengths)
    assert all(len(means) == 2 for means in dialog.dark.values())
    window.stop_recording()
    qtbot.waitUntil(lambda: window._thread is None, timeout=WAIT_MS)
    assert not dialog.dark_button.isEnabled()

    window._set_crosstalk_summary("470 nm max 1.0 % (fiber_01 -> fiber_02)")
    assert ("crosstalk_test", "470 nm max 1.0 % (fiber_01 -> fiber_02)") in (
        window._preparation_events()
    )


def test_gui_previews_the_rwd_led_and_camera_timing(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    camera_panel = window.camera_settings_group
    assert camera_panel.timing_diagram.isHidden()  # Custom system: no RWD timing
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    assert not camera_panel.timing_diagram.isHidden()
    camera_panel.fps_spin.setValue(120)
    camera_panel.exposure_max_button.click()
    rows = dict(camera_panel.timing_diagram.rows())
    assert list(rows) == ["410 nm", "470 nm", "560 nm", "Camera 1", "Camera 2"]
    assert [w for _start, _stop, w in rows["Camera 1"]] == [410, 470, 410, 470]
    assert [w for _start, _stop, w in rows["Camera 2"]] == [560, 560]
    start, stop, _w = rows["470 nm"][0]
    assert start == pytest.approx(1 / 120, abs=1e-5)
    assert stop - start == pytest.approx(camera_panel.exposure_spin.value() / 1000)
    assert "sampled at 40.00 Hz" in camera_panel.timing_summary.text()

    checks = window._channel_controls["rwd"][0]
    for wavelength, check in checks.items():
        check.setChecked(int(wavelength) == 470)
    assert list(dict(camera_panel.timing_diagram.rows())) == ["470 nm", "Camera 1"]
    assert "470 nm is lit continuously" in camera_panel.timing_summary.text()


def test_gui_switches_between_dark_and_light_themes_and_remembers(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.gui.theme import PLOT_COLORS, load_theme

    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=2))
    assert window._theme == "dark" and window.theme_button.text() == "☀ Light"
    assert "#081521" in window.styleSheet()

    window.theme_button.click()
    assert window._theme == "light" and window.theme_button.text() == "☾ Dark"
    assert "#081521" not in window.styleSheet() and "#f3f6f9" in window.styleSheet()
    light = PLOT_COLORS["light"]
    assert window.trace_workspace.backgroundBrush().color().name() == light.background
    axis = window.trace_plots[0].getAxis("left")
    assert axis.textPen().color().name() == light.foreground
    assert load_theme() == "light"  # remembered for the next start

    again = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(again)
    assert again._theme == "light" and "#f3f6f9" in again.styleSheet()
    again.theme_button.click()
    assert load_theme() == "dark" and "#081521" in again.styleSheet()


def test_gui_shows_each_rois_snr_per_wavelength_once_a_minute(qtbot, tmp_path: Path) -> None:
    import math

    from driftless_photometry.live_trace import LiveTracePoint

    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    config = demo_config(tmp_path, fiber_count=1)
    window._operation_kind = "live"
    window._prepare_trace_curves(config)
    assert "SNR: preview or record" in window.trace_plots[0].titleLabel.text

    window._operation_kind = "preview"
    window._prepare_trace_curves(config)
    fiber = config.enabled_rois[0].fiber_id
    wavelengths = window._active_trace_wavelengths
    rng = np.random.default_rng(5)

    def feed(start_s, stop_s):
        for index in range(round(start_s * 40), round(stop_s * 40)):
            t = index / 40
            window._append_live_trace_points(
                [
                    LiveTracePoint(
                        t, fiber, w, 1000 + 10 * math.sin(2 * math.pi * t) + rng.normal()
                    )
                    for w in wavelengths
                ]
            )

    feed(0, 30)
    assert "SNR after 1 min" in window.trace_plots[0].titleLabel.text
    feed(30, 61)
    title = window.trace_plots[0].titleLabel.text
    assert title.count("SNR ") == 1 and "after 1 min" not in title
    first = dict(window._snr_values[0])
    assert set(first) == set(wavelengths)
    assert all(50 < snr < 90 for snr, _fs in first.values())
    feed(61, 100)
    assert window._snr_values[0] == first  # steady until a minute has passed
    feed(100, 122)
    assert window._snr_values[0] != first


def test_gui_locks_roi_circles_while_recording_but_not_in_preview(qtbot, tmp_path: Path) -> None:
    window = MainWindow(
        output_directory=tmp_path, default_duration_s=1.0, default_fibers=2, default_raw=False
    )
    qtbot.addWidget(window)
    window.show()

    def editable():
        circles = window._roi_items
        return all(c.isEnabled() and c.translatable for c in circles) and all(
            h.isVisible() for c in circles for h in c.getHandles()
        )

    window.start_preview()
    # Stop only once every wavelength has two frames, or the preview rightly fails.
    wanted = 2 * len(window._build_config().enabled_channels) + 2
    qtbot.waitUntil(
        lambda: sum(window._camera_images_shown.values()) >= wanted or window._thread is None,
        timeout=WAIT_MS,
    )
    assert window._operation_kind == "preview" and editable()
    window.stop_recording()
    qtbot.waitUntil(lambda: window._thread is None, timeout=WAIT_MS)
    assert window.last_error is None, window.last_error  # this preview also enables Record

    window.start_recording()
    qtbot.waitUntil(lambda: window._trace_latest_s is not None, timeout=WAIT_MS)
    assert window._operation_kind == "recording" and window._thread is not None
    circles = window._roi_items
    assert not any(c.isEnabled() or c.translatable for c in circles)
    assert not any(h.isVisible() for c in circles for h in c.getHandles())
    assert (
        not window.fibers_group.roi_lock_check.isChecked()
    )  # the operator's own lock is unchanged
    qtbot.waitUntil(lambda: window._thread is None, timeout=30_000)
    assert window.last_error is None, window.last_error
    assert editable()  # unlocked again after the recording
    assert window.fibers_group.editors[0].diameter_spins[1].isEnabled()


def test_gui_one_roi_trace_fills_the_trace_area(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window.resize(1600, 1000)
    window.show()
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=1))
    qtbot.waitUntil(
        lambda: window.trace_plots[0].height() >= window.trace_scroll.viewport().height() - 40,
        timeout=WAIT_MS,
    )
    viewport = window.trace_scroll.viewport().height()
    assert viewport > 230
    assert window.trace_workspace.height() >= viewport - 4
    assert window.trace_plots[0].height() >= viewport - 40


def test_session_time_axis_switches_to_minutes_and_hours(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.gui.plot_interaction import SessionTimeAxis

    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=2))
    rows = list(window.trace_plots)
    assert rows and all(
        isinstance(window.trace_plots[row].getAxis("bottom"), SessionTimeAxis) for row in rows
    )
    plot = window.trace_plots[rows[-1]]
    axis = plot.getAxis("bottom")

    plot.setXRange(0, 45, padding=0)
    assert axis.labelText == "Session time (s)"
    plot.setXRange(0, 545, padding=0)
    assert axis.labelText == "Session time (min:s)"
    assert axis.tickStrings([60.0, 120.0, 540.0], 1.0, 60.0) == ["1:00", "2:00", "9:00"]
    plot.setXRange(0, 7200, padding=0)
    assert axis.labelText == "Session time (h:min:s)"
    assert axis.tickStrings([3600.0, 5400.0], 1.0, 900.0) == ["1:00:00", "1:30:00"]
    assert "ks" not in axis.labelString()


def test_switching_from_a_small_dff_range_to_absolute_keeps_counts_unscaled(
    qtbot, tmp_path: Path
) -> None:
    """Regression: a dF/F row at 0.3 % froze pyqtgraph's "milli" scale on its axis, so
    50 counts read as 50000 after switching to Absolute."""

    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=2))
    _fill_traces(window, {405: (43.0, 0.001), 470: (43.0, 0.001), 565: (86.0, 0.001)}, rows=2)

    _set_mode(window, "dff")
    plot = window.trace_plots[0]
    plot.setYRange(-0.1, 0.3, padding=0)
    _set_mode(window, "absolute")
    plot.setYRange(40.0, 90.0, padding=0)

    for row in window.trace_plots:
        for side in ("left", "right"):
            axis = window.trace_plots[row].getAxis(side)
            assert axis.autoSIPrefixScale == 1.0 and axis.labelUnitPrefix == ""
    left = plot.getAxis("left")
    assert left.tickStrings([50.0, 80.0], left.autoSIPrefixScale * left.scale, 10.0) == [
        "50",
        "80",
    ]
    assert "(counts)" in left.labelString()


def test_thinned_trace_history_still_draws_and_keeps_real_gaps(qtbot, tmp_path: Path) -> None:
    """Regression: after the display history was thinned, its old points sat more than
    0.25 s apart, so every interval was taken for a pause and the old trace vanished.
    Only real pauses, like a sequencer restart, may break the line."""

    from driftless_photometry.gui.trace_display import MAX_HISTORY_POINTS
    from driftless_photometry.live_trace import LiveTracePoint

    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    config = demo_config(tmp_path, fiber_count=1)
    window._prepare_trace_curves(config)
    window._trace_plot_width_px = lambda: 1000.0
    fiber = config.enabled_rois[0].fiber_id
    wavelength = window._active_trace_wavelengths[0]
    rate_hz, restart_s, pause_s = 40.0, 300.0, 0.5
    times = np.arange(0.0, 2.5 * MAX_HISTORY_POINTS / rate_hz, 1 / rate_hz)
    times = np.concatenate(
        (times[times < restart_s], times[times >= restart_s + pause_s])
    )  # one restart
    for batch in np.array_split(times, len(times) // 400):
        window._append_live_trace_points(
            [LiveTracePoint(float(t), fiber, wavelength, 100.0 + np.sin(t)) for t in batch]
        )
    key = (wavelength, 0)
    assert window._display_aggregated
    assert window._traces[key].unthinned_from > restart_s  # the old part was thinned

    window._set_trace_horizon(None)
    window._refresh_trace_wavelength(wavelength)
    x, y = window._curves[key].getData()
    assert np.count_nonzero(np.isnan(y)) == 1  # the restart, and nothing else
    gap = x[np.isnan(y)][0]
    assert restart_s - 1 < gap < restart_s + pause_s + 1


def test_gui_caps_the_frame_rate_for_two_leds_and_restores_it(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    camera_panel = window.camera_settings_group
    camera_panel.fps_spin.setValue(120)
    camera_panel.exposure_max_button.click()
    exposure_at_120 = camera_panel.exposure_spin.value()
    checks = window._channel_controls["rwd"][0]

    checks[Wavelength.RED_560].setChecked(False)  # 410 + 470 nm alone
    assert (camera_panel.fps_spin.value(), camera_panel.fps_spin.maximum()) == (80, 80)
    assert "held at 80 Hz" in camera_panel.hint.text()
    assert window._build_config().camera.requested_fps == 80.0

    checks[Wavelength.RED_560].setChecked(True)
    assert (camera_panel.fps_spin.value(), camera_panel.fps_spin.maximum()) == (120, 120)
    assert camera_panel.exposure_spin.value() == pytest.approx(exposure_at_120)
    assert "held at" not in camera_panel.hint.text()

    # A rate chosen while capped is kept when the cap lifts.
    checks[Wavelength.RED_560].setChecked(False)
    camera_panel.fps_spin.setValue(40)
    checks[Wavelength.RED_560].setChecked(True)
    assert camera_panel.fps_spin.value() == 40

    # 470 + 560 nm is held too; one LED keeps the full range.
    camera_panel.fps_spin.setValue(120)
    checks[Wavelength.CONTROL_410].setChecked(False)
    assert (camera_panel.fps_spin.value(), camera_panel.fps_spin.maximum()) == (80, 80)
    checks[Wavelength.RED_560].setChecked(False)
    assert (camera_panel.fps_spin.value(), camera_panel.fps_spin.maximum()) == (120, 120)


def test_gui_caps_a_loaded_two_led_configuration(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    camera_panel = window.camera_settings_group
    camera_panel.fps_spin.setValue(120)
    camera_panel.exposure_max_button.click()
    full = window._build_config()
    checks = window._channel_controls["rwd"][0]

    checks[Wavelength.RED_560].setChecked(False)
    camera_panel.fps_spin.setMaximum(120)  # simulate an older settings file saved at 120 Hz
    camera_panel.fps_spin.setValue(120)
    two_led = window._build_config()
    assert two_led.camera.requested_fps == 120.0

    window._apply_configuration(two_led)
    assert camera_panel.fps_spin.value() == 80
    window._apply_configuration(full)
    assert (camera_panel.fps_spin.value(), camera_panel.fps_spin.maximum()) == (120, 120)


def test_a_blank_animal_id_is_recorded_as_na(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.storage.session_folder import animal_folder

    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window.fibers_group.editors[0].animal_id_edit.setText("  ")

    config = window._build_config()

    assert [roi.animal_id for roi in config.rois] == ["NA", "animal-02"]
    assert animal_folder(config, config.rois[0]).parents[1] == tmp_path.resolve() / "NA"


def test_the_wheel_never_changes_a_slider_spin_box_or_dropdown(qtbot, tmp_path: Path) -> None:
    """Regression: scrolling the Acquire tab changed LED powers under the pointer."""

    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication

    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    slider = window.channel_voltages[Wavelength.GREEN_470]
    entry = window.channel_intensity_entries[Wavelength.GREEN_470]
    camera_panel = window.camera_settings_group
    controls = (slider, entry, camera_panel.fps_spin, window.source_combo, window.duration_spin)
    before = [c.currentIndex() if hasattr(c, "currentIndex") else c.value() for c in controls]

    for control in controls:
        control.setFocus()  # even a focused control must not take the wheel
        center = QPointF(control.rect().center())
        for delta in (120, -120, -120):
            event = QWheelEvent(
                center,
                control.mapToGlobal(center),
                QPoint(0, 0),
                QPoint(0, delta),
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
                Qt.ScrollPhase.NoScrollPhase,
                False,
            )
            QApplication.sendEvent(control, event)

    assert [
        c.currentIndex() if hasattr(c, "currentIndex") else c.value() for c in controls
    ] == before


def test_led_intensity_can_be_typed_and_follows_the_slider(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    slider = window.channel_voltages[Wavelength.GREEN_470]
    entry = window.channel_intensity_entries[Wavelength.GREEN_470]

    entry.setValue(2.35)
    assert slider.value() == 235
    slider.setValue(120)
    assert entry.value() == 1.2 and entry.text() == "1.20 V"
    entry.setValue(99.0)  # clamped to the system's maximum
    assert entry.value() == CUSTOM_PROFILE.intensity_maximum
    channel = next(
        c for c in window._build_config().channels if c.wavelength_nm == Wavelength.GREEN_470
    )
    assert channel.voltage_v == CUSTOM_PROFILE.intensity_maximum
    assert not entry.keyboardTracking()  # typing "50" must not pass through 5

    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    rwd_entry = window.channel_intensity_entries[Wavelength.GREEN_470]
    rwd_entry.setValue(12.5)
    assert window.channel_voltages[Wavelength.GREEN_470].value() == 125
    assert rwd_entry.text() == "12.5 %"


def test_the_wheel_over_a_slider_still_scrolls_the_acquire_tab(qtbot, tmp_path: Path) -> None:
    from PySide6.QtCore import QPoint, QPointF
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QApplication, QScrollArea

    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window.resize(window.minimumWidth(), 500)
    window.show()
    qtbot.waitExposed(window)
    slider = window.channel_voltages[Wavelength.GREEN_470]
    area = slider.parentWidget()
    while not isinstance(area, QScrollArea):
        area = area.parentWidget()
    bar = area.verticalScrollBar()
    assert bar.maximum() > 0 and bar.value() == 0
    area.ensureWidgetVisible(slider)
    start = bar.value()
    power = slider.value()

    center = QPointF(slider.rect().center())
    event = QWheelEvent(
        center,
        slider.mapToGlobal(center),
        QPoint(0, 0),
        QPoint(0, 120 if start else -120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(slider, event)

    assert bar.value() != start and slider.value() == power


class _StuckRecordingWorker:
    def __init__(self, spool: Path) -> None:
        self.stop_requests = 0
        self.recovery_path = spool

    def request_stop(self) -> None:
        self.stop_requests += 1


def _stopping_window(qtbot, tmp_path: Path):
    spool = tmp_path / "rwd-20261128T225502-270848Z.photometry-spool"
    spool.mkdir()
    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)
    worker = _StuckRecordingWorker(spool)
    window._worker = worker
    window._operation_kind = "recording"
    return window, worker, spool


def test_gui_stop_arms_the_watchdog_once_and_saving_disarms_it(qtbot, tmp_path: Path) -> None:
    window, worker, spool = _stopping_window(qtbot, tmp_path)
    window.stop_recording()
    window.stop_recording()  # closing the window while stopping repeats the request
    assert worker.stop_requests == 2
    dump = window._stop_watchdog.path
    assert window._stop_watchdog.armed and dump is not None and dump.exists()
    assert str(spool) in dump.read_text(encoding="utf-8")
    assert window._stop_overdue_timer.isActive()
    window._on_state("draining")
    # The stop reached saving, and saving is watched in turn: its own dump file (which
    # may reuse the stop's deleted name), re-armed at each step until it completes.
    saving = window._stop_watchdog.path
    assert window._stop_watchdog.armed and saving is not None
    text = saving.read_text(encoding="utf-8")
    assert "Saving: started." in text and "Stop of recording" not in text
    window._on_finalization_progress(
        FinalizationProgress(FinalizationStage.WRITING, 0, 2, fiber_id="fiber-1")
    )
    step = window._stop_watchdog.path
    text = step.read_text(encoding="utf-8")
    assert "Writing partial NWB for fiber-1" in text and "Saving: started." not in text
    assert len(list(step.parent.glob("stop-watchdog-*.txt"))) == 1
    window._on_finalization_progress(FinalizationProgress(FinalizationStage.COMPLETE, 2, 2))
    assert not window._stop_watchdog.armed and not step.exists()
    assert not window._stop_overdue_timer.isActive()


def test_gui_watchdog_arms_when_a_run_reaches_its_time_limit(qtbot, tmp_path: Path) -> None:
    window, _worker, _spool = _stopping_window(qtbot, tmp_path)
    window._progress_duration_s = 600.0

    window._watch_time_limit(30.0)
    assert not window._stop_watchdog.armed
    window._watch_time_limit(599.5)

    dump = window._stop_watchdog.path
    assert window._stop_watchdog.armed and window._stop_overdue_timer.isActive()
    assert "The recording reached its time limit." in dump.read_text(encoding="utf-8")
    window.stop_recording()  # a Stop during that stop does not restart the timer
    assert window._stop_watchdog.path == dump
    window._stop_reached_saving()


def test_gui_saving_without_progress_is_reported_without_the_led_warning(
    qtbot, tmp_path: Path
) -> None:
    window, _worker, spool = _stopping_window(qtbot, tmp_path)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    window._on_state("draining")

    window._on_stop_overdue()

    message = window.live_status.text()
    assert "Saving has made no progress for 15 minutes" in message
    assert "power switch" not in message  # the LEDs were off before saving began
    assert str(spool) in message
    dump = window._stop_watchdog.path
    assert dump is not None and dump.exists() and str(dump) in message
    window._thread = None
    window._on_thread_finished()


def test_gui_overdue_rwd_stop_says_to_use_the_power_switch(qtbot, tmp_path: Path) -> None:
    window, _worker, spool = _stopping_window(qtbot, tmp_path)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))
    window._active_config = None
    window.stop_recording()

    window._on_stop_overdue()

    message = window.live_status.text()
    assert "switch the RWD unit off at its power switch before ending DBF" in message
    box = window._stop_overdue_box
    assert box.isVisible() and "power switch" in box.text()
    assert str(spool) in box.informativeText()
    window._thread = None
    window._on_thread_finished()
    assert not box.isVisible()


def test_gui_overdue_stop_names_the_spool_and_recovery_and_keeps_the_dump(
    qtbot, tmp_path: Path
) -> None:
    window, _worker, spool = _stopping_window(qtbot, tmp_path)
    window.stop_recording()
    window._on_stop_overdue()
    message = window.live_status.text()
    assert str(spool) in message and "Recover an interrupted recording" in message
    # The writer itself may be what is stuck, so DBF must not promise every frame.
    assert "committed frames" in message and "Every frame" not in message
    dump = window._stop_watchdog.path
    assert dump is not None and dump.exists() and str(dump) in message
    flush_background_writes()  # the log is written off the GUI thread
    errors = (dump.parent / "dbf-errors.log").read_text(encoding="utf-8")
    assert "Stop overdue" in errors and str(spool) in errors
    window._thread = None
    window._on_thread_finished()  # a late finish keeps the evidence
    assert dump.exists() and not window._stop_pending


def _patched_update_check(monkeypatch, result):
    from driftless_photometry.gui import update_prompt

    calls: list[int] = []

    def fake_check():
        calls.append(1)
        return result

    monkeypatch.setattr(update_prompt, "check_for_update", fake_check)
    monkeypatch.setattr(update_prompt, "UPDATE_CHECK_DELAY_MS", 0)
    return calls


def test_gui_startup_notice_offers_an_update_and_can_be_switched_off(
    qtbot, tmp_path: Path, monkeypatch
) -> None:
    from driftless_photometry.gui.preferences import CHECK_UPDATES_AT_STARTUP, load_preference
    from driftless_photometry.updates import UpdateCheck

    calls = _patched_update_check(monkeypatch, UpdateCheck("0.4.32", "0.4.40"))
    window = MainWindow(output_directory=tmp_path, check_updates_at_startup=True)
    qtbot.addWidget(window)

    qtbot.waitUntil(lambda: window.updates.box is not None, timeout=WAIT_MS)
    box = window.updates.box
    assert "DBF 0.4.40 is available" in box.text()
    assert "update 0.4.40" in window.version_badge.text()
    assert not window.updates.startup_checkbox.isChecked()
    window.updates.startup_checkbox.setChecked(True)  # "Don't check ... when DBF starts"
    box.done(0)
    assert load_preference(CHECK_UPDATES_AT_STARTUP, True) is False

    again = MainWindow(output_directory=tmp_path, check_updates_at_startup=True)
    qtbot.addWidget(again)
    qtbot.wait(100)
    assert calls == [1]  # the second start did not look online
    assert again.updates.box is None


def test_gui_check_for_updates_button_always_answers(qtbot, tmp_path: Path, monkeypatch) -> None:
    from driftless_photometry.updates import UpdateCheck

    _patched_update_check(monkeypatch, UpdateCheck("0.4.40", "0.4.40"))
    window = MainWindow(output_directory=tmp_path)  # tests never check at startup
    qtbot.addWidget(window)
    assert window.updates.box is None

    window.update_button.click()

    qtbot.waitUntil(lambda: window.updates.box is not None, timeout=WAIT_MS)
    assert "is up to date" in window.updates.box.text()
    assert window.update_button.isEnabled()
    window.updates.box.done(0)

    _patched_update_check(monkeypatch, UpdateCheck("0.4.40", None, "OSError: offline"))
    window.update_button.click()
    qtbot.waitUntil(lambda: window.updates.box is not None, timeout=WAIT_MS)
    assert "could not check" in window.updates.box.text()
    window.updates.box.done(0)


def test_gui_startup_check_stays_quiet_when_up_to_date_or_offline(
    qtbot, tmp_path: Path, monkeypatch
) -> None:
    from driftless_photometry.updates import UpdateCheck

    calls = _patched_update_check(monkeypatch, UpdateCheck("0.4.40", None, "offline"))
    window = MainWindow(output_directory=tmp_path, check_updates_at_startup=True)
    qtbot.addWidget(window)

    qtbot.waitUntil(lambda: window.updates.last_check is not None, timeout=WAIT_MS)
    assert calls == [1] and window.updates.box is None
    demo = MainWindow(output_directory=tmp_path, check_updates_at_startup=True, demo_only=True)
    qtbot.addWidget(demo)
    qtbot.wait(100)
    assert calls == [1]  # demo mode never looks online


def test_gui_skips_undrawable_trace_points_without_dropping_the_batch(
    qtbot, tmp_path: Path
) -> None:
    from driftless_photometry.live_trace import LiveTracePoint

    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)
    window._prepare_trace_curves(window._build_config())
    fiber = next(iter(window._trace_roi_indices))
    wavelength = next(key[0] for key in window._traces)

    window._append_live_trace_points(
        [
            LiveTracePoint(1.0, fiber, wavelength, 10.0),
            LiveTracePoint(0.5, fiber, wavelength, 11.0),  # out of order
            LiveTracePoint(1.1, "no_such_fiber", wavelength, 12.0),
            LiveTracePoint(1.2, fiber, wavelength, 13.0),  # still drawn
        ]
    )

    key = (wavelength, window._trace_roi_indices[fiber])
    assert list(window._traces[key].times) == [1.0, 1.2]
    assert window.skipped_display_points == 2
    assert "not drawn" in window.statusBar().currentMessage()


def test_error_hook_logs_slot_exceptions_and_tells_the_operator(
    qtbot, tmp_path: Path, monkeypatch
) -> None:
    import sys

    from driftless_photometry.gui.app import install_error_hook
    from driftless_photometry.settings import settings_root

    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)
    monkeypatch.setattr(sys, "excepthook", lambda *_args: None)
    install_error_hook(window)
    try:
        raise ValueError("display went wrong")
    except ValueError:
        sys.excepthook(*sys.exc_info())

    assert "display went wrong" in window.statusBar().currentMessage()
    flush_background_writes()  # the log is written off the GUI thread
    log = (settings_root() / "logs" / "dbf-errors.log").read_text(encoding="utf-8")
    assert "Unexpected error" in log and "display went wrong" in log


@pytest.mark.parametrize("text", ["", "   ", "recordings"])
def test_gui_refuses_a_blank_or_relative_output_folder(qtbot, tmp_path: Path, text: str) -> None:
    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)
    window.output_edit.setText(text)

    with pytest.raises(ValueError, match="output folder"):
        window._build_config()

    window.output_edit.setText(f"  {tmp_path}  ")
    assert window._build_config().output_directory == tmp_path


def test_a_cancelled_led_power_measurement_turns_the_warm_up_clock_off(
    qtbot, tmp_path: Path, monkeypatch
) -> None:
    class Meter:
        def close(self):
            pass

    def measurer(config, meter):
        raise InterruptedError("Task stopped by the operator")

    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    window = MainWindow(
        output_directory=tmp_path,
        default_fibers=1,
        power_meter_factory=Meter,
        power_measurer=measurer,
    )
    qtbot.addWidget(window)
    window.source_combo.setCurrentIndex(window.source_combo.findData("rwd"))

    window.start_power_measurement()
    qtbot.waitUntil(lambda: window._device_thread is None, timeout=WAIT_MS)

    assert not window._warmup.leds_are_on
    assert window.rwd_group.power_label.text() == "Measurement cancelled"


@pytest.mark.parametrize("operation", ["preview", "live"])
def test_a_worker_that_cannot_be_built_leaves_no_operation_behind(
    qtbot, tmp_path: Path, monkeypatch, operation: str
) -> None:
    from PySide6.QtCore import QThread

    from driftless_photometry.gui import main_window as module

    def broken(*args, **kwargs):
        raise ValueError("worker could not be built")

    monkeypatch.setattr(module, "PreviewWorker", broken)
    monkeypatch.setattr(module, "LiveViewWorker", broken)
    monkeypatch.setattr(module.MainWindow, "_show_failure", lambda *args: None)
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    threads = len(window.findChildren(QThread))

    window.start_preview() if operation == "preview" else window.start_live_view()

    assert window._operation_kind is None
    assert window._thread is None
    assert len(window.findChildren(QThread)) == threads
    assert window.preview_button.isEnabled()


def test_a_failed_recovery_is_logged_in_full(qtbot, tmp_path: Path) -> None:
    from driftless_photometry.gui.error_log import error_log_path
    from driftless_photometry.gui.recovery import RecoveryDialog

    dialog = RecoveryDialog(tmp_path)
    qtbot.addWidget(dialog)
    detail = "Traceback (most recent call last):\n  File x, line 1\nSpoolError: damaged chunk\n"

    dialog._failed(detail)

    assert "SpoolError: damaged chunk" in dialog.status.text()
    assert str(error_log_path()) in dialog.status.text()
    flush_background_writes()  # the log is written off the GUI thread
    logged = error_log_path().read_text(encoding="utf-8")
    assert "Spool recovery failed" in logged and "File x, line 1" in logged


def test_the_error_log_is_rotated_when_it_grows_large(monkeypatch) -> None:
    from driftless_photometry.gui import error_log

    monkeypatch.setattr(error_log, "ERROR_LOG_MAX_BYTES", 100)
    for index in range(5):
        error_log.log_failure(f"failure {index}", "x" * 60)

    flush_background_writes()
    path = error_log.error_log_path()
    older = path.with_name(error_log.ERROR_LOG_NAME + ".1")
    assert older.exists() and path.exists()
    assert path.stat().st_size < 300


def test_control_fit_says_when_there_is_no_control_to_fit(qtbot, tmp_path: Path) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    config = demo_config(tmp_path, fiber_count=1)
    no_control = config.model_copy(
        update={
            "channels": tuple(
                channel.model_copy(update={"enabled": int(channel.wavelength_nm) != 405})
                for channel in config.channels
            )
        }
    )
    window.trace_mode_combo.setCurrentIndex(window.trace_mode_combo.findData("dff_fit"))

    window._prepare_trace_curves(no_control)
    assert "No 405/410 nm control" in window.trace_baseline_hint.text()

    window._prepare_trace_curves(config)
    assert "control fitted" in window.trace_baseline_hint.text()


def test_preview_and_live_view_build_their_rig_on_the_worker_thread(tmp_path: Path) -> None:
    import threading

    from driftless_photometry.gui.worker import LiveViewWorker, PreviewWorker

    config = demo_config(tmp_path, fiber_count=1)
    built_on: list[str] = []
    requests: list[tuple] = []

    class Rig:
        def stop(self) -> None:
            requests.append(("stop",))

        def request_led_power(self, wavelength, percent) -> None:
            requests.append(("power", wavelength, percent))

    def factory(_config):
        built_on.append(threading.current_thread().name)
        return Rig()

    for worker_type in (PreviewWorker, LiveViewWorker):
        built_on.clear()
        requests.clear()
        worker = worker_type(config, factory, duration_s=1.0)
        assert built_on == []  # nothing built on the GUI thread
        worker.request_led_power(470, 12.0)  # before the rig exists: kept
        worker.request_stop()
        thread = threading.Thread(target=worker._source.build, name="worker-thread")
        thread.start()
        thread.join()
        assert built_on == ["worker-thread"]
        assert requests == [("power", 470, 12.0), ("stop",)]


def test_event_marks_draw_one_labelled_line_and_batch_the_other_rows(qtbot, tmp_path: Path) -> None:
    import pyqtgraph as pg

    from driftless_photometry.domain import EventMark
    from driftless_photometry.gui.trace_markers import ShadedSpansItem, VerticalLinesItem

    window = MainWindow(output_directory=tmp_path, default_fibers=6)
    qtbot.addWidget(window)
    window._prepare_trace_curves(demo_config(tmp_path, fiber_count=6))
    marks = [EventMark(float(k), f"tone {k}", "key") for k in range(200)]
    marks.append(EventMark(250.0, "program", "output", duration_s=2.0))

    window._show_event_marks(marks)

    def items(row, kind):
        return [item for item in window.trace_plots[row].items if isinstance(item, kind)]

    labelled = [i for i in items(0, pg.InfiniteLine) if i.pen.widthF() != 1]
    assert len(labelled) == 201  # one per mark, on the first row only
    for row in range(1, 6):
        assert not [i for i in items(row, pg.InfiniteLine) if i.pen.widthF() != 1]
        batched = items(row, VerticalLinesItem)
        assert sum(len(item.positions) for item in batched) == 201
        assert len(batched) <= 3  # one item per mark colour
        (spans,) = items(row, ShadedSpansItem)
        assert spans.spans == [(250.0, 252.0, "program")]


def test_gui_invalid_settings_start_nothing_and_say_why(qtbot, tmp_path: Path, monkeypatch) -> None:
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "critical",
        staticmethod(lambda _parent, title, text: shown.append((title, text))),
    )
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    monkeypatch.setattr(
        window, "_build_config", lambda: (_ for _ in ()).throw(ValueError("ROI 1 is off-image"))
    )

    for start in (window.start_preview, window.start_recording, window.start_live_view):
        start()
        assert window._thread is None and window._operation_kind is None
    window._ask_bleach()

    assert shown == [("Invalid configuration", "ROI 1 is off-image")] * 4


@pytest.mark.parametrize(
    ("kind", "enabled", "note"),
    [
        (None, False, None),
        ("live", False, "SNR: preview or record"),
        ("preview", True, "SNR after 1 min"),
        ("recording", True, "SNR after 1 min"),
    ],
)
def test_gui_snr_resets_for_each_operation(
    qtbot, tmp_path: Path, kind: str | None, enabled: bool, note: str | None
) -> None:
    window = MainWindow(output_directory=tmp_path, default_fibers=1)
    qtbot.addWidget(window)
    assert (window._snr_enabled, window._snr_note) == (False, None)
    window._snr_values = {0: {470: (1.0, 2.0)}}

    window._operation_kind = kind
    window._reset_snr()

    assert (window._snr_enabled, window._snr_note, window._snr_values) == (enabled, note, {})
    window._operation_kind = None


def test_adding_and_removing_fibers_preserves_both_cameras(qtbot, tmp_path: Path):
    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window._apply_configuration(rwd_config(tmp_path, fiber_count=2, camera2_shift_px=50))
    window._roi_items[0].setPos((101, 115))
    window._roi_items_cam2[0].setPos((201, 215))
    window.fibers_group.editors[0].animal_id_edit.setText("subject-a")
    before = window._roi_configs_from_controls()[0]
    window.fibers_group.fiber_count_spin.setValue(3)
    assert window._roi_configs_from_controls()[0] == before
    window.fibers_group.fiber_count_spin.setValue(1)
    assert window._roi_configs_from_controls()[0] == before


def test_stop_is_visible_everywhere_and_recording_locks_circles(qtbot, tmp_path: Path):
    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)
    window.show()
    window._operation_kind = "recording"
    window._set_busy_controls(True)
    for tab in range(window.tabs.count()):
        window.tabs.setCurrentIndex(tab)
        assert window.global_stop_button.isVisible()
        assert window.global_stop_button.isEnabled()
    assert not any(item.isEnabled() for item in window._roi_items)
    window._operation_kind = "live"
    window._set_busy_controls(True)
    assert all(item.isEnabled() for item in window._roi_items)


def test_demo_ignores_hardware_defaults_and_refuses_hardware_import(
    qtbot, tmp_path: Path, monkeypatch
):
    def hardware_defaults():
        raise AssertionError("demo must not load the hardware defaults")

    monkeypatch.setattr(
        "driftless_photometry.gui.main_window.load_default_settings_with_warnings",
        hardware_defaults,
    )
    window = MainWindow(
        output_directory=tmp_path, demo_only=True, default_system="rwd", auto_check_devices=True
    )
    qtbot.addWidget(window)
    assert window.source_combo.currentData() == "custom"
    assert not window.source_combo.model().item(1).isEnabled()
    assert not window._auto_check_devices
    with pytest.raises(ValueError, match="Demo mode"):
        window._apply_configuration(rwd_config(tmp_path))


def test_recovery_dialog_defers_close_without_blocking_gui(qtbot, tmp_path: Path, monkeypatch):
    from driftless_photometry.gui.recovery import RecoveryDialog

    entered, release = threading.Event(), threading.Event()

    def scan(_root):
        entered.set()
        release.wait(5)
        return []

    monkeypatch.setattr("driftless_photometry.gui.recovery.inspect_recovery_folder", scan)
    dialog = RecoveryDialog(tmp_path)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(entered.is_set)
    dialog.reject()
    assert dialog.isVisible()
    assert dialog._close_pending
    release.set()
    qtbot.waitUntil(lambda: dialog._thread is None)
    assert not dialog.isVisible()


def test_invalid_spans_reach_the_display_and_are_shaded_on_every_row(qtbot, tmp_path: Path):
    from driftless_photometry.domain import InvalidTimeInterval
    from driftless_photometry.live_trace import LiveTracePoint

    config = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
    mailbox = DisplayMailbox(config)
    wavelength = config.enabled_channels[0].wavelength_nm
    span = InvalidTimeInterval(2.0, 4.0, "RWD sequencer restart", "rwd_sequencer_restart")
    sample = TraceSample(
        1.0, 1, 1, 1000, wavelength, np.ones(2, dtype=np.float32), np.zeros(2, np.float32)
    )
    image = np.zeros((24, 32), dtype=np.uint16)
    mailbox.publish(AcquisitionProgress(1, sample, image, invalid_times=(span,)))
    assert mailbox.take().invalid_times == (span,)
    assert mailbox.take().invalid_times == ()

    window = MainWindow(output_directory=tmp_path, default_fibers=2)
    qtbot.addWidget(window)
    window._prepare_trace_curves(config)
    window._show_invalid_times((span,))
    assert window._invalid_spans == [(2.0, 4.0, "RWD sequencer restart")]
    for plot in window.trace_plots.values():
        regions = [i for i in plot.items if i.__class__.__name__ == "ShadedSpansItem"]
        assert [r.spans for r in regions] == [[(2.0, 4.0, "RWD sequencer restart")]]
        assert regions[0].reasons_at(3.0) == ["RWD sequencer restart"]
        assert regions[0].reasons_at(5.0) == []

    fiber = config.enabled_rois[0].fiber_id
    times = [t / 40 for t in range(80)] + [4 + t / 40 for t in range(80)]
    window._append_live_trace_points([LiveTracePoint(t, fiber, wavelength, 100.0) for t in times])
    window._refresh_trace_wavelength(wavelength)
    _x, y = window._curves[(wavelength, 0)].getData()
    assert np.isnan(y).sum() == 1  # no line drawn across the restart

    window._prepare_trace_curves(config)  # a new run starts clean
    assert window._invalid_spans == [] and window._invalid_items == {}


def test_gui_startup_update_notice_waits_while_an_operation_runs(
    qtbot, tmp_path: Path, monkeypatch
) -> None:
    from driftless_photometry.updates import UpdateCheck

    _patched_update_check(monkeypatch, UpdateCheck("0.4.32", "0.4.40"))
    window = MainWindow(output_directory=tmp_path)
    qtbot.addWidget(window)
    window._device_thread = object()  # a hardware task is running

    window.updates._check_quietly()

    qtbot.waitUntil(lambda: window.updates.last_check is not None, timeout=WAIT_MS)
    assert window.updates.box is None  # no window over a running operation
    assert "DBF 0.4.40 is available (you have 0.4.32)" in window.statusBar().currentMessage()
    assert "update 0.4.40" in window.version_badge.text()
    window._device_thread = None
