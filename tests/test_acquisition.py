import json
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError
from pynwb import NWBHDF5IO

from driftless_photometry.acquisition import (
    AcquisitionCancelled,
    AcquisitionEngine,
    preview_duration_s,
    run_live_view,
    run_preview,
    spool_chunk_size_for,
    spool_queue_size_for,
)
from driftless_photometry.config import SessionConfig, Wavelength, demo_config
from driftless_photometry.diagnostics import FinalizationStage
from driftless_photometry.domain import InvalidTimeInterval, SystemEvent, TTLEdge
from driftless_photometry.faults import AcquisitionFault, AcquisitionFaultCode
from driftless_photometry.hardware import (
    ExcitationCycle,
    RigPacket,
    SimulatedRig,
    StartCondition,
)
from driftless_photometry.provenance import NWB_RUNTIME_PROVENANCE_SCRATCH_NAME
from driftless_photometry.settings import configuration_from_nwb
from driftless_photometry.state import AcquisitionState
from driftless_photometry.storage import InsufficientStorageError, load_session_spool
from driftless_photometry.storage.session_folder import session_stamp


def test_preview_validates_all_channels_without_creating_output(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
    progress = []

    result = run_preview(config, SimulatedRig(config, seed=17), on_progress=progress.append)

    assert result.duration_s == preview_duration_s(config)
    assert result.frame_count == len(progress) == 15
    assert result.roi_count == 2
    assert all(count == 5 for _wavelength, count in result.wavelength_frame_counts)
    assert 0 <= result.maximum_saturation_fraction <= 1
    assert not list(tmp_path.iterdir())


def test_simulator_refuses_rwd_settings(tmp_path: Path) -> None:
    rwd_config = demo_config(tmp_path, fiber_count=1, system="rwd")

    with pytest.raises(ValueError, match="RWD sessions run on RWDRig"):
        SimulatedRig(rwd_config)


class _IncompletePreviewRig:
    def __init__(self, config) -> None:
        self._source = SimulatedRig(config, seed=19)

    def packets(self, duration_s: float) -> Iterator[RigPacket]:
        for packet in self._source.packets(duration_s):
            if int(packet.frame.exposure.wavelength_nm) == 470:
                yield packet

    def stop(self) -> None:
        self._source.stop()


def test_preview_rejects_missing_enabled_wavelengths(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)

    with pytest.raises(RuntimeError, match="did not observe two frames"):
        run_preview(config, _IncompletePreviewRig(config))


def test_headless_engine_finalizes_valid_session_and_removes_spool(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=True,
        width_px=32,
        height_px=24,
    )
    states = []
    progress = []
    finalization = []
    # Small chunks exercise several commits; the queue is not under test, and a
    # four-frame queue timed out on a slow Windows CI disk (recordings get ~30 s).
    engine = AcquisitionEngine(spool_chunk_size=2, spool_queue_size=64)
    result = engine.run(
        config,
        SimulatedRig(config, seed=9),
        duration_s=0.2,
        on_state=states.append,
        on_progress=progress.append,
        on_finalization=finalization.append,
    )
    assert len(result.reports) == 2
    assert result.report.frame_count == 6
    assert len(progress) == 6
    assert [item.stage for item in finalization] == [
        FinalizationStage.PREPARING,
        FinalizationStage.WRITING,
        FinalizationStage.VALIDATING,
        FinalizationStage.WRITING,
        FinalizationStage.VALIDATING,
        FinalizationStage.PROMOTING,
        FinalizationStage.COMPLETE,
    ]
    assert result.diagnostics.spool.committed_frames == 6
    assert result.diagnostics.spool.committed_chunks == 3
    assert result.diagnostics.spool.maximum_write_latency_s >= 0
    assert result.storage_capacity.estimated_frame_count == 6
    assert engine.state is AcquisitionState.READY
    assert states == [
        AcquisitionState.READY,
        AcquisitionState.ARMED,
        AcquisitionState.RECORDING,
        AcquisitionState.DRAINING,
        AcquisitionState.READY,
    ]
    assert not list(tmp_path.glob("*.photometry-spool"))
    for roi_index, report in enumerate(result.reports):
        with NWBHDF5IO(report.path, mode="r", load_namespaces=True) as io:
            nwbfile = io.read()
            assert nwbfile.subject.subject_id == config.rois[roi_index].animal_id
            assert nwbfile.acquisition["camera_frames"].data.shape == (6, 24, 32)
            assert len(nwbfile.processing["photometry"]["camera_rois"]) == 1
            provenance = json.loads(str(nwbfile.get_scratch(NWB_RUNTIME_PROVENANCE_SCRATCH_NAME)))
            assert provenance["adapter_name"] == "driftless_simulator"
            assert provenance["protocol_version"] == "simulated_explicit_exposure_v1"


def test_headless_engine_records_only_enabled_rois(tmp_path: Path) -> None:
    base = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
    config = base.model_copy(
        update={
            "rois": (
                base.rois[0].model_copy(update={"enabled": False}),
                base.rois[1],
            )
        }
    )
    progress = []

    result = AcquisitionEngine(spool_chunk_size=2).run(
        config,
        SimulatedRig(config, seed=11),
        duration_s=0.1,
        on_progress=progress.append,
    )

    assert len(result.reports) == 1
    assert all(len(item.sample.values) == 1 for item in progress)
    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        assert io.read().subject.subject_id == config.rois[1].animal_id
    restored, warnings = configuration_from_nwb(result.report.path)
    assert restored.session_start_time >= config.session_start_time
    assert restored == config.model_copy(update={"session_start_time": restored.session_start_time})
    assert warnings == []


class _GapRig:
    def __init__(self, config) -> None:
        self._packets = list(SimulatedRig(config, seed=3).packets(0.2))

    def packets(self, duration_s: float) -> Iterator[RigPacket]:
        del duration_s
        yield self._packets[0]
        yield from self._packets[2:]

    def stop(self) -> None:
        pass


class _RelabelRig:
    """Simulator whose fifth exposure is changed by ``relabel`` (a faulty source)."""

    def __init__(self, config: SessionConfig, relabel) -> None:
        self._rig = SimulatedRig(config, seed=3)
        self._relabel = relabel

    def stop(self) -> None:
        self._rig.stop()

    def packets(self, duration_s: float, **kwargs):
        import dataclasses

        count = 0
        for packet in self._rig.packets(duration_s, **kwargs):
            if packet.frame is not None:
                count += 1
                if count == 5:
                    exposure = self._relabel(packet.frame.exposure)
                    frame = dataclasses.replace(packet.frame, exposure=exposure)
                    packet = dataclasses.replace(packet, frame=frame)
            yield packet


@pytest.mark.parametrize(
    "relabel, message",
    [
        (lambda e: _replace(e, wavelength_nm=Wavelength.RED_565), "not an enabled channel"),
        (lambda e: _replace(e, timestamp_s=float("nan")), "non-finite timestamp"),
        (lambda e: _replace(e, camera_index=2), "came from camera 2"),
        (lambda e: _replace(e, wavelength_source="phase_derived"), "phase-derived"),
    ],
)
def test_a_bad_exposure_record_faults_live_and_leaves_the_spool_recoverable(
    tmp_path: Path, relabel, message: str
) -> None:
    from driftless_photometry.storage import recover_session_spool

    base = demo_config(tmp_path, fiber_count=1)
    channels = tuple(
        channel.model_copy(update={"enabled": channel.wavelength_nm != Wavelength.RED_565})
        for channel in base.channels
    )
    config = SessionConfig.model_validate(
        {**base.model_dump(), "channels": [c.model_dump() for c in channels]}
    )
    engine = AcquisitionEngine()

    with pytest.raises(AcquisitionFault, match=message):
        engine.run(config, _RelabelRig(config, relabel), duration_s=0.5)

    # Before 0.4.20 the record was spooled, and finalizing or recovering then failed.
    assert engine.recovery_path is not None
    reports = recover_session_spool(engine.recovery_path)
    assert reports


def _replace(exposure, **changes):
    import dataclasses

    return dataclasses.replace(exposure, **changes)


def test_sequence_gap_is_preserved_as_drop_event(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=1,
        raw_capture=False,
        width_px=32,
        height_px=24,
    )
    result = AcquisitionEngine(spool_chunk_size=2).run(
        config,
        _GapRig(config),
        duration_s=0.2,
    )
    assert result.diagnostics.dropped_frames == 1
    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        nwbfile = io.read()
        dropped = nwbfile.events["dropped_frame_events"].to_dataframe()
        assert len(dropped) == 1
        assert dropped.iloc[0]["expected_sequence"] == 1
        assert dropped.iloc[0]["observed_sequence"] == 2
        assert dropped.iloc[0]["missing_count"] == 1
        invalid = nwbfile.intervals["invalid_times"].to_dataframe()
        assert len(invalid) == 1
        assert invalid.iloc[0]["source_event"] == "controller_sequence_gap"


class _ClockResidualRig(_GapRig):
    def packets(self, duration_s: float) -> Iterator[RigPacket]:
        del duration_s
        first, second = self._packets[:2]
        yield replace(first, frame=replace(first.frame, host_received_s=0.010))
        yield replace(
            second,
            frame=replace(
                second.frame,
                host_received_s=second.frame.exposure.timestamp_s + 0.015,
            ),
        )


def test_clock_residual_diagnostic_tracks_transport_offset_change(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)

    result = AcquisitionEngine(spool_chunk_size=2).run(
        config,
        _ClockResidualRig(config),
        duration_s=0.2,
    )

    assert result.diagnostics.clock_residual_s == pytest.approx(0.005)
    assert result.diagnostics.maximum_absolute_clock_residual_s == pytest.approx(0.005)


class _DuplicateSequenceRig(_GapRig):
    def packets(self, duration_s: float) -> Iterator[RigPacket]:
        del duration_s
        yield self._packets[0]
        yield self._packets[0]


def test_non_increasing_sequence_enters_error_and_preserves_spool(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=1,
        raw_capture=False,
        width_px=32,
        height_px=24,
    )
    engine = AcquisitionEngine(spool_chunk_size=2)
    with pytest.raises(RuntimeError, match="not strictly increasing"):
        engine.run(config, _DuplicateSequenceRig(config), duration_s=0.2)
    assert engine.state is AcquisitionState.ERROR
    assert len(list(tmp_path.glob("*.photometry-spool"))) == 1
    engine.reset_error()
    assert engine.state is AcquisitionState.READY


def test_stop_request_drains_received_frames_and_finalizes(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=1,
        raw_capture=True,
        width_px=32,
        height_px=24,
    )
    engine = AcquisitionEngine(spool_chunk_size=4)

    def stop_after_two(progress) -> None:
        if progress.frame_count == 2:
            engine.stop()

    result = engine.run(
        config,
        SimulatedRig(config, seed=7),
        duration_s=1.0,
        on_progress=stop_after_two,
    )

    assert result.stopped_by_request is True
    assert result.report.frame_count == 2
    assert engine.state is AcquisitionState.READY
    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        assert io.read().acquisition["camera_frames"].data.shape == (2, 24, 32)


class _BadTickRig(_GapRig):
    def packets(self, duration_s: float) -> Iterator[RigPacket]:
        del duration_s
        yield self._packets[0]
        second = self._packets[1]
        bad_exposure = replace(second.frame.exposure, controller_tick_us=0)
        yield replace(second, frame=replace(second.frame, exposure=bad_exposure))


def test_non_increasing_controller_tick_is_rejected(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=1,
        raw_capture=False,
        width_px=32,
        height_px=24,
    )
    engine = AcquisitionEngine(spool_chunk_size=2)
    with pytest.raises(RuntimeError, match="controller ticks are not strictly increasing"):
        engine.run(config, _BadTickRig(config), duration_s=0.2)
    assert engine.state is AcquisitionState.ERROR
    loaded = load_session_spool(next(tmp_path.glob("*.photometry-spool")))
    assert loaded.data.system_events[-1].event == "acquisition_fault:clock_discontinuity"
    assert loaded.data.invalid_times[-1].source_event == "clock_discontinuity"


class _FaultingRig:
    def __init__(self, config, code: AcquisitionFaultCode) -> None:
        self._first = next(SimulatedRig(config, seed=31).packets(0.1))
        self._code = code
        self.stop_called = False

    def packets(self, duration_s: float) -> Iterator[RigPacket]:
        del duration_s
        yield self._first
        raise AcquisitionFault(self._code, f"simulated {self._code.value}")

    def stop(self) -> None:
        self.stop_called = True


@pytest.mark.parametrize(
    "fault_code",
    [
        AcquisitionFaultCode.CAMERA_DISCONNECT,
        AcquisitionFaultCode.CONTROLLER_DISCONNECT,
        AcquisitionFaultCode.MALFORMED_CONTROLLER_STREAM,
    ],
)
def test_source_fault_is_committed_before_incomplete_spool_is_closed(
    tmp_path: Path,
    fault_code: AcquisitionFaultCode,
) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    source = _FaultingRig(config, fault_code)
    engine = AcquisitionEngine(spool_chunk_size=4)

    with pytest.raises(AcquisitionFault, match="simulated"):
        engine.run(config, source, duration_s=0.2)

    loaded = load_session_spool(next(tmp_path.glob("*.photometry-spool")))
    assert loaded.complete is False
    assert loaded.data.frame_ids == [1]
    assert loaded.data.system_events[-1].event == f"acquisition_fault:{fault_code.value}"
    assert loaded.data.invalid_times[-1].source_event == fault_code.value
    assert source.stop_called is True
    assert engine.state is AcquisitionState.ERROR


def test_insufficient_storage_fails_before_arming_or_creating_a_spool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    source = _FaultingRig(config, AcquisitionFaultCode.CAMERA_DISCONNECT)

    def fail_capacity(*args, **kwargs):
        del args, kwargs
        raise InsufficientStorageError("simulated insufficient disk")

    monkeypatch.setattr("driftless_photometry.acquisition.check_storage_capacity", fail_capacity)
    engine = AcquisitionEngine()
    with pytest.raises(InsufficientStorageError, match="insufficient disk"):
        engine.run(config, source, duration_s=0.2)

    assert source.stop_called is True
    assert engine.state is AcquisitionState.ERROR
    assert not list(tmp_path.glob("*.photometry-spool"))


def test_finalizer_failure_preserves_complete_spool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=1,
        raw_capture=False,
        width_px=32,
        height_px=24,
    )

    def fail_finalization(*args, **kwargs):
        del args, kwargs
        raise OSError("simulated finalizer disk failure")

    monkeypatch.setattr("driftless_photometry.acquisition.write_session_nwbs", fail_finalization)
    engine = AcquisitionEngine(spool_chunk_size=2)
    with pytest.raises(OSError, match="simulated finalizer disk failure"):
        engine.run(config, SimulatedRig(config), duration_s=0.1)

    spools = list(tmp_path.glob("*.photometry-spool"))
    assert len(spools) == 1
    from driftless_photometry.storage import load_session_spool

    assert load_session_spool(spools[0]).complete is True
    assert engine.state is AcquisitionState.ERROR


class _EventRig:
    """Simulator frames plus source-reported spans and events, then a frame-less packet."""

    def __init__(self, config) -> None:
        self._source = SimulatedRig(config, seed=23)

    def packets(self, duration_s: float) -> Iterator[RigPacket]:
        for index, packet in enumerate(self._source.packets(duration_s)):
            if index == 1:
                packet = replace(
                    packet,
                    invalid_times=(
                        InvalidTimeInterval(0.01, 0.02, "source restart", "source_restart"),
                    ),
                    system_events=(SystemEvent(0.01, "source_restart", "reason"),),
                )
            yield packet
        edge = TTLEdge(
            timestamp_s=0.09,
            controller_tick_us=90_000,
            line=1,
            label="behavior_1",
            edge="rising",
            new_level=True,
            sequence=0,
        )
        yield RigPacket(
            frame=None,
            ttl_edges=(edge,),
            system_events=(SystemEvent(0.09, "source_stopped"),),
        )

    def stop(self) -> None:
        self._source.stop()


def test_engine_records_source_spans_events_and_final_frameless_packet(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)

    result = AcquisitionEngine().run(config, _EventRig(config), duration_s=0.1)

    assert result.report.frame_count == 3
    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        nwbfile = io.read()
        invalid = nwbfile.intervals["invalid_times"].to_dataframe()
        assert invalid["source_event"].tolist() == ["source_restart"]
        events = nwbfile.events["system_events"].to_dataframe()["event"].tolist()
        assert "source_restart" in events
        assert "source_stopped" in events
        ttl = nwbfile.events["ttl_edges"].to_dataframe()
        assert 0.09 in ttl["timestamp"].round(6).tolist()


def test_preview_ignores_frameless_packets(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)

    result = run_preview(config, _EventRig(config))

    assert result.frame_count == 15


def test_live_view_streams_without_recording_and_throttles_the_display(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    shown = []

    count = run_live_view(config, SimulatedRig(config), on_frame=shown.append, duration_s=1.0)

    assert count == 30
    # Simulated frames arrive within microseconds, so each camera/wavelength shows once.
    assert sorted(int(frame.wavelength_nm) for frame in shown) == [405, 470, 565]
    assert not list(tmp_path.iterdir())


def test_live_view_stops_when_its_source_is_stopped(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    rig = SimulatedRig(config)
    shown = []

    def stop_after_first(frame) -> None:
        shown.append(frame)
        rig.stop()

    count = run_live_view(config, rig, on_frame=stop_after_first, duration_s=60.0)

    assert count == 1
    assert len(shown) == 1


@pytest.mark.parametrize(("fps", "chunk"), [(20.0, 16), (64.0, 16), (120.0, 30), (250.0, 62)])
def test_spool_chunks_hold_about_a_quarter_second(tmp_path: Path, fps, chunk) -> None:
    payload = demo_config(tmp_path, fiber_count=1).model_dump()
    payload["camera"]["requested_fps"] = fps
    config = SessionConfig.model_validate(payload)

    assert spool_chunk_size_for(config) == chunk


@pytest.mark.parametrize(
    ("fps", "raw", "frames"),
    [(1.0, False, 64), (20.0, False, 600), (120.0, False, 3600), (120.0, True, 1262)],
)
def test_spool_queue_holds_seconds_of_frames(tmp_path: Path, fps, raw, frames) -> None:
    config = demo_config(tmp_path, fiber_count=1, system="rwd")
    camera = config.camera.model_copy(update={"requested_fps": fps, "raw_capture": raw})

    assert spool_queue_size_for(config.model_copy(update={"camera": camera})) == frames


def _with_recording(config: SessionConfig, **recording) -> SessionConfig:
    payload = config.model_dump()
    payload["recording"] = recording
    return SessionConfig.model_validate(payload)


def test_recording_stops_on_a_ttl_edge_and_records_why(tmp_path: Path) -> None:
    config = _with_recording(
        demo_config(tmp_path, recording_duration_s=5.0),
        stop="ttl",
        stop_ttl_line=2,
        stop_ttl_edge="falling",
    )

    result = AcquisitionEngine().run(config, SimulatedRig(config), duration_s=5.0)

    assert result.stopped_by_request
    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        nwbfile = io.read()
        events = nwbfile.events["system_events"].to_dataframe()
        trigger = events[events["event"] == "recording_stop_trigger"]
        assert len(trigger) == 1
        assert trigger["timestamp"].iloc[0] == pytest.approx(0.1)
        assert "falling edge on input 2" in trigger["detail"].iloc[0]
        frames = nwbfile.events["camera_frames"].to_dataframe()
        assert frames["timestamp"].max() < 0.2


def test_stopping_while_waiting_for_the_start_records_nothing(tmp_path: Path) -> None:
    config = _with_recording(demo_config(tmp_path), start="delayed", start_delay_s=30.0)
    engine = AcquisitionEngine()
    states: list[AcquisitionState] = []
    timer = threading.Timer(0.3, engine.stop)
    timer.start()

    with pytest.raises(AcquisitionCancelled, match="nothing was recorded"):
        engine.run(
            config, SimulatedRig(config, realtime=True), duration_s=5.0, on_state=states.append
        )

    timer.join()
    assert AcquisitionState.RECORDING not in states
    assert engine.state is AcquisitionState.READY
    assert not list(tmp_path.glob("*.photometry-spool"))
    assert not list(tmp_path.rglob("*.nwb"))


def test_a_stop_requested_while_the_run_is_starting_is_kept(tmp_path: Path, monkeypatch) -> None:
    import time

    from driftless_photometry import acquisition

    config = demo_config(tmp_path)
    engine = AcquisitionEngine()
    real_check = acquisition.check_storage_capacity

    def stop_during_the_storage_check(*args, **kwargs):
        engine.stop()  # the operator pressed Stop right after Start
        return real_check(*args, **kwargs)

    monkeypatch.setattr(acquisition, "check_storage_capacity", stop_during_the_storage_check)
    started = time.monotonic()
    with pytest.raises(AcquisitionCancelled, match="nothing was recorded"):
        engine.run(config, SimulatedRig(config, realtime=True), duration_s=3.0)
    assert time.monotonic() - started < 1.5  # before 0.4.18 it ran the full 3 s
    assert not list(tmp_path.rglob("*.nwb"))


def test_a_failure_while_setting_up_a_run_releases_the_engine(tmp_path: Path, monkeypatch) -> None:
    from driftless_photometry.events import DffThresholdWatcher

    config = demo_config(tmp_path)
    engine = AcquisitionEngine()

    def broken(_config):
        raise ValueError("setup failed")

    monkeypatch.setattr(DffThresholdWatcher, "for_config", staticmethod(broken))
    with pytest.raises(ValueError, match="setup failed"):
        engine.run(config, SimulatedRig(config), duration_s=0.5)
    monkeypatch.undo()

    # Before 0.4.19 the run lock stayed held: "an acquisition is already running".
    engine.reset_error()
    result = engine.run(config, SimulatedRig(config), duration_s=0.5)
    assert result.reports


def test_events_logged_outside_a_run_never_reach_a_recording(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1)
    engine = AcquisitionEngine()
    # Before 0.4.21 this waited and appeared in the next recording's session log.
    assert engine.log_system_event(123.0, "roi_snr", "STALE") is False
    assert engine.mark_event("stale mark") is False
    logged: list[bool] = []

    def log_during_the_run(progress) -> None:
        if progress.frame_count == 3:
            logged.append(engine.log_system_event(0.1, "roi_snr", "fresh"))

    result = engine.run(
        config, SimulatedRig(config), duration_s=0.5, on_progress=log_during_the_run
    )

    assert logged == [True]
    assert engine.log_system_event(0.2, "roi_snr", "too late") is False
    with NWBHDF5IO(result.reports[0].path, mode="r", load_namespaces=True) as io:
        details = list(io.read().events["system_events"].to_dataframe()["detail"])
    assert "fresh" in details and "STALE" not in details and "too late" not in details


def test_a_stop_requested_before_preview_and_live_view_start_is_kept(tmp_path: Path) -> None:
    import time

    config = demo_config(tmp_path)
    stop = threading.Event()
    stop.set()  # pressed before the worker reached packets()
    started = time.monotonic()
    count = run_live_view(
        config,
        SimulatedRig(config, realtime=True),
        on_frame=lambda _frame: None,
        duration_s=3.0,
        stop_requested=stop,
    )
    assert count < 5 and time.monotonic() - started < 1.5
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="without receiving a camera frame"):
        run_preview(
            config, SimulatedRig(config, realtime=True), duration_s=3.0, stop_requested=stop
        )
    assert time.monotonic() - started < 1.5


def test_delayed_and_ttl_starts_reach_the_source_and_are_recorded(tmp_path: Path) -> None:
    config = _with_recording(
        demo_config(tmp_path), start="ttl", start_ttl_line=3, start_ttl_edge="falling"
    )
    seen = []

    class Source(SimulatedRig):
        def packets(self, duration_s, start=None, cycle=None):
            seen.append((start, cycle))
            return super().packets(duration_s, start, cycle)

    result = AcquisitionEngine().run(config, Source(config), duration_s=0.5)

    assert seen == [(StartCondition(ttl_line=3, ttl_edge="falling"), None)]
    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        events = io.read().events["system_events"].to_dataframe()
    detail = events[events["event"] == "recording_start_trigger"]["detail"].iloc[0]
    assert detail == "simulated a falling edge on TTL input 3"


def test_operator_marks_are_timed_through_the_latest_frame(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    engine = AcquisitionEngine()
    stamps = []
    shown = []

    def on_progress(progress) -> None:
        shown.extend(progress.event_marks)
        if progress.frame_count == 10:
            stamps.append(progress.sample.timestamp_s)
            engine.mark_event("Tone", "button")

    engine.mark_event("Early", "key")  # cleared: a new run starts with no pending marks
    result = engine.run(config, SimulatedRig(config), duration_s=1.0, on_progress=on_progress)

    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        marks = io.read().events["event_marks"].to_dataframe()
    assert marks["event_name"].tolist() == ["Tone"]
    assert marks["source"].tolist() == ["button"]
    # The mark is timed through the frame it followed, plus the host time between that
    # frame's processing and the press: never early, and late only by that delay. A
    # loaded Windows runner took 15 ms, past this test's earlier 10 ms window.
    assert stamps[0] <= marks["timestamp"].iloc[0] <= stamps[0] + 0.1
    assert [mark.name for mark in shown] == ["Tone"]
    with pytest.raises(ValueError, match="key or a button"):
        engine.mark_event("Tone", "ttl")


def test_sequential_excitation_records_only_lit_windows(tmp_path: Path) -> None:
    config = _with_recording(
        demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24),
        excitation="sequential",
        excitation_on_s=1.0,
        excitation_off_s=1.0,
    )
    seen = []

    class Source(SimulatedRig):
        def packets(self, duration_s, start=None, cycle=None):
            seen.append(cycle)
            return super().packets(duration_s, start, cycle)

    result = AcquisitionEngine().run(config, Source(config), duration_s=4.0)

    assert seen == [ExcitationCycle(1.0, 1.0)]
    assert result.report.frame_count == 60
    assert result.diagnostics.dropped_frames == 0
    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        nwbfile = io.read()
        times = nwbfile.events["camera_frames"].to_dataframe()["timestamp"]
        events = nwbfile.events["system_events"].to_dataframe()
    assert not ((times >= 1.0) & (times < 2.0)).any()
    assert ((times >= 2.0) & (times < 3.0)).sum() == 30
    pauses = events[events["event"] == "excitation_paused"]["timestamp"].tolist()
    assert pauses == pytest.approx([1.0, 3.0])


def test_manual_stop_checks_storage_for_the_expected_length(tmp_path: Path, monkeypatch) -> None:
    import driftless_photometry.acquisition as acquisition

    config = _with_recording(demo_config(tmp_path, recording_duration_s=120.0), stop="manual")
    checked = []
    original = acquisition.check_storage_capacity

    def capture(config, duration_s):
        checked.append(duration_s)
        return original(config, duration_s)

    monkeypatch.setattr(acquisition, "check_storage_capacity", capture)
    engine = AcquisitionEngine()
    rig = SimulatedRig(config)
    count = []

    def stop_soon(progress) -> None:
        count.append(progress)
        if len(count) == 5:
            engine.stop()

    engine.run(config, rig, duration_s=config.recording_limit_s, on_progress=stop_soon)

    assert checked == [120.0]


def test_nwb_holds_mean_reference_images_from_five_seconds_in(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)

    result = AcquisitionEngine().run(config, SimulatedRig(config), duration_s=7.0)

    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        images = io.read().processing["photometry"]["wavelength_roi_images"].images
        names = set(images)
        description = images["mean_reference_405nm"].description
        mean = images["mean_reference_405nm"].data[:]
        overlay = images["mean_roi_overlay_405nm"].data[:]
    assert {"mean_reference_470nm", "mean_roi_overlay_565nm", "raw_reference_405nm"} <= names
    assert description.startswith("Mean of 10 consecutive 405 nm frames from 5.0")
    assert mean.dtype == np.uint16 and overlay.shape == (*mean.shape, 3)


def test_short_recordings_average_their_latest_frames(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)

    result = AcquisitionEngine().run(config, SimulatedRig(config), duration_s=1.0)

    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        description = (
            io.read()
            .processing["photometry"]["wavelength_roi_images"]
            .images["mean_reference_470nm"]
            .description
        )
    assert description.startswith("Mean of 10 consecutive 470 nm frames")
    assert "to 0.9" in description


def test_each_roi_file_keeps_only_its_assigned_ttl_inputs(tmp_path: Path) -> None:
    payload = demo_config(tmp_path, fiber_count=2, width_px=48, height_px=24).model_dump()
    payload["ttl_inputs"] = [
        {"line": 1, "label": "lever_a", "fiber_ids": ["fiber_01"]},
        {"line": 2, "label": "lever_b", "fiber_ids": ["fiber_02"]},
        {"line": 3, "label": "shared_cue"},
    ]
    payload["ttl_events"] = [{"line": 1, "max_width_ms": 200, "name": "Press A"}]
    config = SessionConfig.model_validate(payload)

    result = AcquisitionEngine().run(config, SimulatedRig(config), duration_s=3.5)

    lines = []
    for report in result.reports:
        with NWBHDF5IO(report.path, mode="r", load_namespaces=True) as io:
            nwb = io.read()
            lines.append(sorted(set(nwb.events["ttl_edges"].to_dataframe()["line"])))
            marks = nwb.events.get("event_marks")
            lines.append(len(marks) if marks is not None else 0)
        assert report.ttl_edge_count > 0
    assert lines == [[1, 3], 4, [2, 3], 0]

    with pytest.raises(ValidationError, match="unknown ROI"):
        payload["ttl_inputs"][0]["fiber_ids"] = ["fiber_99"]
        SessionConfig.model_validate(payload)


def test_a_ttl_input_assigned_only_to_disabled_rois_reaches_every_enabled_file(
    tmp_path: Path,
) -> None:
    payload = demo_config(tmp_path, fiber_count=2, width_px=48, height_px=24).model_dump()
    payload["rois"][1]["enabled"] = False
    payload["ttl_inputs"] = [
        {"line": 1, "label": "lever_a", "fiber_ids": ["fiber_01"]},
        {"line": 2, "label": "lever_b", "fiber_ids": ["fiber_02"]},  # fiber_02 is off
    ]
    config = SessionConfig.model_validate(payload)
    assert config.ttl_lines_for("fiber_01") == {1, 2}

    result = AcquisitionEngine().run(config, SimulatedRig(config), duration_s=3.5)

    (report,) = result.reports
    with NWBHDF5IO(report.path, mode="r", load_namespaces=True) as io:
        lines = set(io.read().events["ttl_edges"].to_dataframe()["line"])
    assert lines == {1, 2}  # before 0.4.11 line 2's edges reached no file at all


def test_each_animal_gets_a_dated_folder_with_its_nwbs_log_settings_and_roi_maps(
    tmp_path: Path,
) -> None:
    config = demo_config(tmp_path, fiber_count=3, width_px=48, height_px=24)
    # ROIs 1 and 3 are the same animal; they share its folder.
    shared = config.rois[2].model_copy(update={"animal_id": "animal-01"})
    config = config.model_copy(update={"rois": (config.rois[0], config.rois[1], shared)})
    engine = AcquisitionEngine()

    def note_once(progress) -> None:
        if progress.frame_count == 5:
            engine.add_note("saline injection", ("fiber_02",))

    result = engine.run(config, SimulatedRig(config), duration_s=1.0, on_progress=note_once)

    # The source re-stamps the session start when it begins, so read the stamp the
    # recording actually used rather than computing it before the run (a second
    # boundary crossed during setup made this test flaky).
    restored, _warnings = configuration_from_nwb(result.reports[0].path)
    stamp = session_stamp(restored)
    date = stamp.split("_")[0]
    assert f"{restored.session_start_time.astimezone():%Y-%m-%d}" == date  # local date
    assert sorted(path.name for path in tmp_path.iterdir()) == ["animal-01", "animal-02"]
    for animal, labels in (("animal-01", ("Fiber_1", "Fiber_3")), ("animal-02", ("Fiber_2",))):
        folder = tmp_path / animal / date / "Photometry"
        assert [path.name for path in (tmp_path / animal).iterdir()] == [date]
        assert [path.name for path in folder.parent.iterdir()] == ["Photometry"]
        assert {path.name for path in folder.iterdir()} == {
            *(f"{animal}_not_specified_{label}_{stamp}.nwb" for label in labels),
            f"{animal}_{stamp}_session_log.txt",
            f"{animal}_{stamp}_settings.json",
            *(f"{animal}_{stamp}_roi_map_{nm}nm.png" for nm in (405, 470, 565)),
        }
        png = (folder / f"{animal}_{stamp}_roi_map_470nm.png").read_bytes()
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        log = (folder / f"{animal}_{stamp}_session_log.txt").read_text(encoding="utf-8")
        assert "saline injection [fiber_02]" in log
        assert f"animal-02/{date}/Photometry/animal-02_not_specified_Fiber_2_{stamp}.nwb" in log
        # The set-complete marker, written only once every ROI file was promoted.
        assert "NWB file set complete: 3 of 3 ROI files validated and promoted" in log
    assert {report.path.parents[3] for report in result.reports} == {tmp_path}
    assert not list(tmp_path.rglob("*.photometry-spool"))
    with NWBHDF5IO(result.reports[0].path, mode="r", load_namespaces=True) as io:
        nwb = io.read()
        embedded = nwb.get_scratch("driftless_session_log")
        images = nwb.processing["photometry"]["wavelength_roi_images"].images
        assert "roi_map_470nm" in images
    assert str(embedded).startswith("Driftless Bundle Photometry session log")
    assert "saline injection [fiber_02]" in str(embedded)
    assert restored.output_directory == config.output_directory  # the root, not the folder


def test_saved_roi_maps_use_auto_contrast_and_nwb_keeps_fixed_scale(tmp_path: Path) -> None:
    import zlib

    from driftless_photometry.roi import auto_contrast_levels, render_annotated_rois

    config = demo_config(tmp_path, fiber_count=1, width_px=48, height_px=24)
    result = AcquisitionEngine().run(config, SimulatedRig(config), duration_s=1.0)

    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        images = io.read().processing["photometry"]["wavelength_roi_images"].images
        fixed = images["roi_map_470nm"].data[:]
        stretched = images["roi_map_autocontrast_470nm"].data[:]
        mean = images["mean_reference_470nm"].data[:]
    assert stretched.max() == 255 and fixed.max() < stretched.max()
    assert np.array_equal(
        stretched,
        render_annotated_rois(
            mean,
            config.enabled_rois,
            bit_depth=12,
            levels=auto_contrast_levels(mean),
            labeled=True,
        ),
    )
    (png_path,) = tmp_path.rglob("*_roi_map_470nm.png")
    png = png_path.read_bytes()
    idat = png[png.index(b"IDAT") + 4 : png.index(b"IEND") - 8]
    rows = zlib.decompress(idat)
    width = 48 * 3 + 1
    pixels = np.frombuffer(rows, dtype=np.uint8).reshape(24, width)[:, 1:].reshape(24, 48, 3)
    assert np.array_equal(pixels, stretched)


def test_preparation_events_are_logged_at_session_start(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1)
    result = AcquisitionEngine().run(
        config,
        SimulatedRig(config),
        duration_s=0.5,
        preparation_events=(("patch_cord_bleach", "10 of 10 min at 80 % LED power"),),
    )
    with NWBHDF5IO(result.report.path, mode="r", load_namespaces=True) as io:
        nwbfile = io.read()
        assert "patch_cord_bleach" in str(nwbfile.scratch["driftless_session_log"].data)
    log = next(tmp_path.rglob("*_session_log.txt")).read_text(encoding="utf-8")
    assert "patch_cord_bleach: 10 of 10 min at 80 % LED power" in log


def test_signal_warnings_are_logged_as_system_events(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1)
    engine = AcquisitionEngine()

    def on_progress(progress):
        if progress.frame_count == 5:
            engine.log_signal_warning(0.2, "fiber_01", "dark at 470 nm (12 counts)")

    engine.run(config, SimulatedRig(config), duration_s=0.5, on_progress=on_progress)
    log = next(tmp_path.rglob("*_session_log.txt")).read_text(encoding="utf-8")
    assert "roi_signal_warning: fiber_01: dark at 470 nm (12 counts)" in log


def test_display_diagnostics_are_logged_as_system_events(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1)
    engine = AcquisitionEngine()

    def on_progress(progress):
        if progress.frame_count == 5:
            engine.log_system_event(0.2, "roi_snr", "fiber_01: 470 nm 25.10 over the last 120 s")

    engine.run(config, SimulatedRig(config), duration_s=0.5, on_progress=on_progress)
    log = next(tmp_path.rglob("*_session_log.txt")).read_text(encoding="utf-8")
    assert "roi_snr: fiber_01: 470 nm 25.10 over the last 120 s" in log


def test_an_roi_too_small_for_any_pixel_is_refused_at_configuration(tmp_path: Path) -> None:
    payload = demo_config(tmp_path, fiber_count=1).model_dump()
    payload["rois"][0].update(center_x_px=10.5, center_y_px=10.5, radius_px=0.5)
    with pytest.raises(ValidationError, match="greater than or equal to 1"):
        SessionConfig.model_validate(payload)  # failed only at the first frame before


def test_the_custom_frame_rate_is_bounded(tmp_path: Path) -> None:
    payload = demo_config(tmp_path, fiber_count=1).model_dump()
    payload["camera"]["requested_fps"] = 1_000_000
    with pytest.raises(ValidationError, match=r"between 1 and 1000 Hz"):
        SessionConfig.model_validate(payload)


def test_frames_above_the_bit_depth_are_reported_once(tmp_path: Path) -> None:
    import dataclasses

    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)

    class MsbAlignedRig(SimulatedRig):
        def packets(self, duration_s, **kwargs):
            for packet in super().packets(duration_s, **kwargs):
                if packet.frame is not None:
                    image = (packet.frame.image.astype(np.uint32) << 4).clip(0, 65535)
                    frame = dataclasses.replace(packet.frame, image=image.astype(np.uint16))
                    packet = dataclasses.replace(packet, frame=frame)
                yield packet

    result = AcquisitionEngine().run(config, MsbAlignedRig(config), duration_s=0.5)

    with NWBHDF5IO(result.reports[0].path, mode="r", load_namespaces=True) as io:
        events = io.read().events["system_events"].to_dataframe()
    assert list(events["event"]).count("camera_values_over_bit_depth") == 1


def test_a_note_for_an_roi_that_is_not_enabled_is_refused(tmp_path: Path) -> None:
    payload = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24).model_dump()
    payload["rois"][1]["enabled"] = False
    config = SessionConfig.model_validate(payload)
    engine = AcquisitionEngine()
    outcomes: list[object] = []

    def note(progress) -> None:
        if progress.frame_count == 3:
            outcomes.append(engine.add_note("good", ("fiber_01",)))
            try:
                engine.add_note("lost", ("fiber_02",))
            except ValueError as error:
                outcomes.append(str(error))

    engine.run(config, SimulatedRig(config), duration_s=0.5, on_progress=note)

    assert outcomes[0] is True
    assert "not enabled: fiber_02" in outcomes[1]  # reached no file before 0.4.57
