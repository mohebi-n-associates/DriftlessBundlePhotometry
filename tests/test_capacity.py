from pathlib import Path
from types import SimpleNamespace

import pytest

from driftless_photometry.acquisition import AcquisitionEngine
from driftless_photometry.config import demo_config
from driftless_photometry.hardware import SimulatedRig
from driftless_photometry.storage import (
    InsufficientStorageError,
    check_storage_capacity,
    estimate_session_bytes,
)


def test_capacity_estimate_is_bounded_by_configured_frame_rate_and_raw_policy(
    tmp_path: Path,
) -> None:
    traces_only = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=False,
        width_px=32,
        height_px=24,
    )
    with_raw = traces_only.model_copy(
        update={"camera": traces_only.camera.model_copy(update={"raw_capture": True})}
    )
    nine_roi_raw = demo_config(
        tmp_path,
        fiber_count=9,
        raw_capture=True,
        width_px=32,
        height_px=24,
    )

    frame_count, traces_only_bytes = estimate_session_bytes(traces_only, 10.0)
    raw_frame_count, raw_bytes = estimate_session_bytes(with_raw, 10.0)
    _nine_roi_frames, nine_roi_bytes = estimate_session_bytes(nine_roi_raw, 10.0)

    assert frame_count == raw_frame_count == 300
    assert traces_only_bytes > 0
    assert raw_bytes > traces_only_bytes
    assert nine_roi_bytes > raw_bytes * 3


def test_storage_preflight_rejects_insufficient_space_before_acquisition(
    tmp_path: Path,
) -> None:
    output = tmp_path / "not-created" / "session"
    config = demo_config(output, fiber_count=1, raw_capture=True)

    with pytest.raises(InsufficientStorageError, match="insufficient storage"):
        check_storage_capacity(
            config,
            5.0,
            reserve_bytes=1_000,
            disk_usage=lambda _path: SimpleNamespace(free=999),
        )

    assert not output.exists()


@pytest.mark.parametrize(
    ("requested_fps", "raw_capture"),
    [(300.0, False), (60.0, True)],
)
def test_small_frame_simulator_capacity_bounds_complete_without_queue_loss(
    tmp_path: Path,
    requested_fps: float,
    raw_capture: bool,
) -> None:
    base = demo_config(
        tmp_path,
        fiber_count=1,
        raw_capture=raw_capture,
        width_px=32,
        height_px=24,
    )
    config = base.model_copy(
        update={"camera": base.camera.model_copy(update={"requested_fps": requested_fps})}
    )

    result = AcquisitionEngine(spool_chunk_size=32, spool_queue_size=64).run(
        config,
        SimulatedRig(config, seed=47),
        duration_s=1.0,
    )

    assert result.report.frame_count == int(requested_fps)
    assert result.diagnostics.dropped_frames == 0
    assert result.diagnostics.spool.peak_queue_depth <= 64
    assert result.diagnostics.spool.committed_frames == int(requested_fps)


def test_capacity_estimate_covers_the_images_a_session_actually_writes(tmp_path: Path) -> None:
    import h5py

    from driftless_photometry.acquisition import AcquisitionEngine
    from driftless_photometry.config import demo_config
    from driftless_photometry.hardware import SimulatedRig
    from driftless_photometry.storage import estimate_session_bytes

    config = demo_config(tmp_path, fiber_count=3, width_px=320, height_px=240)
    _frames, estimated = estimate_session_bytes(config, 0.05)

    result = AcquisitionEngine().run(config, SimulatedRig(config), duration_s=0.05)

    # Real camera images compress far less than the simulator's, so count every still
    # image at its uncompressed size, plus the PNG maps.
    image_bytes = 0
    for report in result.reports:
        with h5py.File(report.path, "r") as nwb:
            images = nwb["processing/photometry"]
            image_bytes += sum(
                dataset.nbytes
                for group in ("calibration_images", "wavelength_roi_images")
                for dataset in images[group].values()
            )
    image_bytes += sum(path.stat().st_size for path in tmp_path.rglob("*.png"))
    # Before 0.4.31 one uint16 image per wavelength per file was counted, so the
    # estimate fell short of the images alone.
    assert estimated >= image_bytes
    assert estimated < 5 * image_bytes  # conservative, not absurd
