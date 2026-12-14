import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import h5py
import numpy as np
import pytest
from pynwb import NWBHDF5IO
from rwd_bench import W410, W470, Bench, rwd_config

from driftless_photometry.acquisition import AcquisitionEngine
from driftless_photometry.config import CUSTOM_PROFILE, RecordingControlConfig, demo_config
from driftless_photometry.domain import ExposureRecord, FramePacket, TraceSample, TTLEdge
from driftless_photometry.storage import (
    SessionSpool,
    discover_session_spools,
    inspect_session_spool,
    load_session_spool,
    recover_session_spool,
)


def _submit_frames(spool: SessionSpool, count: int) -> None:
    for index in range(count):
        wavelength = list(CUSTOM_PROFILE.wavelengths)[index % 3]
        image = np.full((24, 32), index + 10, dtype=np.uint16)
        exposure = ExposureRecord(index, index * 0.1, index * 100_000, wavelength, 1.0)
        packet = FramePacket(index + 1, image, exposure, index * 0.1 + 0.001)
        sample = TraceSample(
            timestamp_s=index * 0.1,
            frame_id=index + 1,
            sequence=index,
            controller_tick_us=index * 100_000,
            wavelength_nm=wavelength,
            values=np.asarray([100 + index, 200 + index], dtype=np.float32),
            saturation_fractions=np.zeros(2, dtype=np.float32),
        )
        spool.submit_frame(packet, sample)


@pytest.mark.parametrize("corruption", ["middle_frame", "trace_time", "missing_ttl"])
def test_recovery_refuses_corrupted_outputs_and_preserves_spool(tmp_path: Path, corruption: str):
    config = demo_config(tmp_path, fiber_count=2, raw_capture=True, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 6)
    spool.submit_ttl(TTLEdge(0.1, 100_000, 1, "cue", "rising", True, 0))
    spool.close()
    first = recover_session_spool(spool.path, keep_spool=True)
    path = first.nwbs[0].path
    with NWBHDF5IO(path, mode="r", load_namespaces=True) as io:
        nwb = io.read()
        targets = {
            "middle_frame": nwb.acquisition["camera_frames"].data.name,
            "trace_time": nwb.acquisition["raw_fluorescence_405"].timestamps.name,
            "missing_ttl": nwb.events["ttl_edges"]["timestamp"].data.parent.name,
        }
    with h5py.File(path, "r+") as handle:
        target = targets[corruption]
        if corruption == "middle_frame":
            handle[target][2, 0, 0] += 1
        elif corruption == "trace_time":
            handle[target][1] += 0.01
        else:
            del handle[target]
    with pytest.raises(RuntimeError, match="round-trip"):
        recover_session_spool(spool.path)
    assert spool.path.exists()
    assert all(report.path.exists() for report in first.nwbs)


def test_incomplete_spool_recovers_to_marked_valid_nwb(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=True,
        width_px=32,
        height_px=24,
    )
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 3)
    spool.abort()

    result = recover_session_spool(spool.path)

    assert result.acquisition_was_complete is False
    assert result.spool_removed is True
    assert not spool.path.exists()
    assert len(result.nwbs) == 2
    for roi_index, report in enumerate(result.nwbs):
        with NWBHDF5IO(report.path, mode="r", load_namespaces=True) as io:
            nwbfile = io.read()
            assert nwbfile.subject.subject_id == config.rois[roi_index].animal_id
            events = nwbfile.events["system_events"].to_dataframe()["event"].tolist()
            assert events == [
                "recording_started",
                "recording_stopped",
                "spool_recovered_incomplete_acquisition",
            ]
            assert nwbfile.acquisition["camera_frames"].data.shape == (3, 24, 32)


def test_recovery_can_retain_complete_spool(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=False,
        width_px=32,
        height_px=24,
    )
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 2)
    spool.close()

    result = recover_session_spool(spool.path, keep_spool=True)

    assert result.acquisition_was_complete is True
    assert result.spool_removed is False
    assert spool.path.exists()
    assert result.inspection.frame_count == 2
    assert result.inspection.trace_sample_count == 2
    assert result.inspection.roi_file_count == 2
    assert result.reused_existing_outputs is False


def test_recovery_is_idempotent_when_valid_outputs_already_exist(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=False,
        width_px=32,
        height_px=24,
    )
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 3)
    spool.close()

    first = recover_session_spool(spool.path, keep_spool=True)
    second = recover_session_spool(spool.path, keep_spool=True)

    assert second.reused_existing_outputs is True
    assert [report.path for report in second.nwbs] == [report.path for report in first.nwbs]
    assert all(report.path.exists() for report in second.nwbs)
    assert spool.path.exists()


def test_recovery_accepts_original_complete_outputs_without_a_recovery_marker(tmp_path: Path):
    from driftless_photometry.storage import load_session_spool, write_session_nwbs

    config = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 3)
    spool.close()
    loaded = load_session_spool(spool.path)
    reports = write_session_nwbs(
        config,
        loaded.data,
        calibration_image=loaded.calibration_image,
        wavelength_images=loaded.wavelength_images,
    )
    # A crash after promotion but before spool deletion must remain recoverable.
    result = recover_session_spool(spool.path)
    assert result.reused_existing_outputs
    assert result.spool_removed
    assert [report.path for report in result.nwbs] == [report.path for report in reports]


def test_recovery_resumes_interrupted_multi_roi_promotion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=False,
        width_px=32,
        height_px=24,
    )
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 3)
    spool.close()

    from driftless_photometry.storage import nwb as nwb_module

    real_rename = nwb_module._rename_without_replacing
    promotion_count = 0

    def interrupt_second_promotion(source, destination) -> None:
        nonlocal promotion_count
        if str(source).endswith(".partial.nwb"):
            promotion_count += 1
            if promotion_count == 2:
                raise OSError("simulated process interruption during promotion")
        real_rename(source, destination)

    monkeypatch.setattr(nwb_module, "_rename_without_replacing", interrupt_second_promotion)
    with pytest.raises(OSError, match="process interruption"):
        recover_session_spool(spool.path, keep_spool=True)

    final_paths = [
        path for path in tmp_path.rglob("*.nwb") if not path.name.endswith(".partial.nwb")
    ]
    assert len(final_paths) == 1
    assert len(list(tmp_path.rglob("*.partial.nwb"))) == 1
    monkeypatch.setattr(nwb_module, "_rename_without_replacing", real_rename)

    resumed = recover_session_spool(spool.path, keep_spool=True)

    assert resumed.reused_existing_outputs is True
    assert len(resumed.nwbs) == 2
    assert all(report.path.exists() for report in resumed.nwbs)
    assert not list(tmp_path.rglob("*.partial.nwb"))


def test_spool_discovery_is_direct_safe_and_reports_completeness(tmp_path: Path) -> None:
    complete_config = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
    complete_config = complete_config.model_copy(update={"session_id": "complete-session"})
    complete = SessionSpool(complete_config, chunk_size=2)
    _submit_frames(complete, 2)
    complete.close()

    incomplete_config = complete_config.model_copy(update={"session_id": "incomplete-session"})
    incomplete = SessionSpool(incomplete_config, chunk_size=2)
    _submit_frames(incomplete, 1)
    incomplete.abort()
    (tmp_path / "ordinary-directory").mkdir()
    nested_root = tmp_path / "ordinary-directory"
    nested_config = complete_config.model_copy(
        update={
            "session_id": "nested-session",
            "output_directory": nested_root,
        }
    )
    nested = SessionSpool(nested_config, chunk_size=2)
    _submit_frames(nested, 1)
    nested.abort()

    inspections = discover_session_spools(tmp_path)
    incomplete_inspections = discover_session_spools(tmp_path, incomplete_only=True)

    assert [item.session_id for item in inspections] == [
        "complete-session",
        "incomplete-session",
    ]
    assert [item.session_id for item in incomplete_inspections] == ["incomplete-session"]
    assert inspect_session_spool(complete.path).acquisition_complete is True
    assert all(item.path.parent == tmp_path for item in inspections)


def test_a_spool_from_a_session_folder_recovers_into_animal_date_folders(tmp_path: Path) -> None:
    """Before 0.4.4 a spool sat in <root>/<session ID>/ with that as its output directory."""

    old_folder = tmp_path / "old-session"
    config = demo_config(old_folder, fiber_count=2, width_px=32, height_px=24).model_copy(
        update={"session_id": "old-session"}
    )
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 3)
    spool.close()
    provenance_path = spool.path / "runtime_provenance.json"
    provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
    provenance["application_version"] = "0.4.3"
    provenance_path.write_text(json.dumps(provenance), encoding="utf-8")

    recovered = recover_session_spool(spool.path)

    date = f"{config.session_start_time.astimezone():%Y-%m-%d}"
    assert recovered.nwb.path.parent == tmp_path / "animal-01" / date / "Photometry"
    assert len(list(recovered.nwb.path.parent.glob("*_session_log.txt"))) == 1
    assert not list(old_folder.rglob("*.nwb"))


def test_an_output_folder_named_like_the_session_is_kept_for_current_spools(
    tmp_path: Path,
) -> None:
    root = tmp_path / "cohort-7"
    config = demo_config(root, fiber_count=2, width_px=32, height_px=24).model_copy(
        update={"session_id": "cohort-7"}
    )
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 3)
    spool.close()

    recovered = recover_session_spool(spool.path)

    assert recovered.nwb.path.is_relative_to(root / "animal-01")


def test_a_spool_still_being_recorded_is_neither_listed_nor_recovered(tmp_path: Path) -> None:
    from driftless_photometry.storage import (
        SessionSpool,
        SpoolError,
        discover_session_spools,
        recover_session_spool,
        remove_session_spool,
        spool_in_use,
    )

    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 4)
    try:
        # Before 0.4.28 another DBF or `--recover-spool` would finalize this partial
        # recording and delete the spool under the running writer.
        assert spool_in_use(spool.path)
        assert discover_session_spools(tmp_path) == ()
        with pytest.raises(SpoolError, match="still being written"):
            recover_session_spool(spool.path)
        with pytest.raises(SpoolError, match="still being recorded"):
            remove_session_spool(spool.path)
        assert spool.path.is_dir()
    finally:
        spool.close(complete=False)

    assert not spool_in_use(spool.path)
    assert [inspection.path for inspection in discover_session_spools(tmp_path)] == [spool.path]


def test_salvage_recovery_writes_the_readable_chunks_and_keeps_the_spool(tmp_path: Path) -> None:
    from driftless_photometry.storage import SessionSpool, recover_session_spool

    config = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 6)
    spool.close(complete=False)
    damaged = sorted((spool.path / "chunks").glob("*.npz"))[1]
    damaged.write_bytes(b"not a chunk")

    report = recover_session_spool(spool.path, salvage=True)

    assert report.skipped_chunks == (damaged.name,)
    assert not report.spool_removed and spool.path.is_dir()  # it still holds the damage
    with NWBHDF5IO(report.nwbs[0].path, mode="r", load_namespaces=True) as io:
        nwb = io.read()
        assert len(nwb.events["camera_frames"]) == 4
        assert len(nwb.intervals["invalid_times"]) == 1  # the gap the chunk leaves
        events = nwb.events["system_events"].to_dataframe()
        assert "spool_chunk_skipped" in set(events["event"])


def test_delayed_start_time_survives_failure_and_spool_recovery(tmp_path: Path):
    before = datetime.now(UTC)
    config = rwd_config(tmp_path, (W410, W470), fiber_count=1).model_copy(
        update={
            "session_start_time": before - timedelta(hours=1),
            "recording": RecordingControlConfig(start="delayed", start_delay_s=5),
        }
    )
    bench = Bench(config)
    engine = AcquisitionEngine()

    def fail(_progress):
        raise RuntimeError("injected consumer failure")

    with pytest.raises(RuntimeError, match="injected"):
        engine.run(config, bench.rig, duration_s=1, on_progress=fail)
    loaded = load_session_spool(engine.recovery_path)
    assert loaded.config.session_start_time >= before + timedelta(seconds=4.9)
    assert loaded.data.frame_timestamps_s[0] == 0
    assert any(e.event == "session_utc_origin" for e in loaded.data.system_events)
    bench.assert_all_off()


def test_recovery_scan_reports_corrupt_spools_without_hiding_valid_ones(tmp_path: Path):
    from driftless_photometry.gui.recovery import inspect_recovery_folder
    from driftless_photometry.storage import SessionSpool

    config = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
    spool = SessionSpool(config)
    _submit_frames(spool, 3)
    spool.abort()
    (tmp_path / "bad.photometry-spool").mkdir()
    results = inspect_recovery_folder(tmp_path)
    assert len(results) == 2
    assert sum(inspection is not None for _path, inspection, _error in results) == 1
    assert sum(bool(error) for _path, _inspection, error in results) == 1
