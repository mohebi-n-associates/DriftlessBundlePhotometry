from pathlib import Path

import numpy as np

from driftless_photometry.config import CUSTOM_PROFILE, demo_config
from driftless_photometry.hardware import SimulatedRig
from driftless_photometry.roi import extract_circular_rois


def test_simulator_is_deterministic_and_explicitly_cycles_wavelengths(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=2, width_px=48, height_px=32)
    first = list(SimulatedRig(config, seed=7).packets(0.2))
    second = list(SimulatedRig(config, seed=7).packets(0.2))
    assert len(first) == 6
    assert [packet.frame.exposure.wavelength_nm for packet in first] == list(
        CUSTOM_PROFILE.wavelengths
    ) * 2
    for left, right in zip(first, second, strict=True):
        np.testing.assert_array_equal(left.frame.image, right.frame.image)
        assert left.frame.exposure == right.frame.exposure


def test_simulator_emits_extractable_fiber_signal_and_both_ttl_edges(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=48, height_px=32)
    packets = list(SimulatedRig(config, seed=11).packets(0.2))
    extracted = extract_circular_rois(
        packets[1].frame.image,
        config.rois,
        bit_depth=config.camera.bit_depth,
    )
    assert extracted.values[0] > 500
    edges = [edge.edge for packet in packets for edge in packet.ttl_edges if edge.line == 1]
    assert edges == ["rising", "falling"]


def test_injected_faults_flow_through_acquisition_into_the_nwb(tmp_path) -> None:
    from pynwb import NWBHDF5IO

    from driftless_photometry.acquisition import AcquisitionEngine
    from driftless_photometry.hardware import SimulatorFaults

    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    faults = SimulatorFaults(
        dropped_sequences=frozenset({10}),
        malformed_sequences=frozenset({20}),
        host_jitter_s=0.002,
        tick_bits=24,  # the counter wraps every 16.8 s
    )

    result = AcquisitionEngine().run(config, SimulatedRig(config, faults=faults), duration_s=20.0)

    assert result.diagnostics.dropped_frames == 2
    with NWBHDF5IO(result.reports[0].path, mode="r", load_namespaces=True) as io:
        nwb = io.read()
        frames = nwb.events["camera_frames"].to_dataframe()
        ticks = frames["controller_tick_us"].to_numpy()
        assert ticks[-1] > 1 << 24  # unwrapped across the counter's rollover
        assert (ticks[1:] > ticks[:-1]).all()
        assert len(frames) == round(20.0 * config.camera.requested_fps) - 2
        sources = set(nwb.intervals["invalid_times"].to_dataframe()["source_event"])
        assert {"controller_sequence_gap", "malformed_controller_stream"} <= sources
        reasons = " ".join(nwb.intervals["invalid_times"].to_dataframe()["reason"])
        assert "checksum mismatch" in reasons  # decoded by the real protocol codec


def test_injected_camera_loss_faults_and_leaves_a_recoverable_spool(tmp_path) -> None:
    import pytest

    from driftless_photometry.acquisition import AcquisitionEngine
    from driftless_photometry.faults import AcquisitionFault, AcquisitionFaultCode
    from driftless_photometry.hardware import SimulatorFaults
    from driftless_photometry.storage import recover_session_spool

    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    engine = AcquisitionEngine()
    rig = SimulatedRig(config, faults=SimulatorFaults(camera_lost_at_s=0.5))

    with pytest.raises(AcquisitionFault) as raised:
        engine.run(config, rig, duration_s=2.0)

    assert raised.value.code is AcquisitionFaultCode.CAMERA_DISCONNECT
    report = recover_session_spool(engine.recovery_path)
    assert 0 < report.nwbs[0].frame_count < 2.0 * config.camera.requested_fps


def test_frame_ids_stay_contiguous_across_dark_windows(tmp_path) -> None:
    from driftless_photometry.hardware import ExcitationCycle

    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    packets = SimulatedRig(config).packets(5.0, cycle=ExcitationCycle(on_s=1.0, off_s=1.0))
    frame_ids = [p.frame.frame_id for p in packets if p.frame is not None]

    assert frame_ids == list(range(1, len(frame_ids) + 1))  # jumped across darkness before
