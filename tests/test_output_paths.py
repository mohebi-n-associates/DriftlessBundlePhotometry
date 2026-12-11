"""Output names: reserved and empty animal IDs, name and path lengths, time zones."""

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from driftless_photometry.config import ROIConfig, demo_config
from driftless_photometry.storage import SessionSpool, check_output_paths
from driftless_photometry.storage.session_folder import (
    animal_folder,
    local_start_time,
    session_stamp,
)


def _roi(animal_id: str) -> dict:
    return {
        "fiber_id": "f1",
        "label": "ROI 1",
        "animal_id": animal_id,
        "brain_region": "DMS",
        "sensor_type": "GCaMP",
        "center_x_px": 10,
        "center_y_px": 10,
        "radius_px": 4,
    }


@pytest.mark.parametrize("animal_id", ["CON", "nul", "Com1", "LPT9.left", "aux.x"])
def test_windows_device_names_are_refused_as_animal_ids(animal_id: str) -> None:
    with pytest.raises(ValidationError, match="Windows reserves"):
        ROIConfig(**_roi(animal_id))


@pytest.mark.parametrize("animal_id", ["...", "_", "._._"])
def test_animal_ids_with_no_folder_name_are_refused(animal_id: str) -> None:
    with pytest.raises(ValidationError, match="names a folder"):
        ROIConfig(**_roi(animal_id))


@pytest.mark.parametrize("animal_id", ["CON-1", "console", "COM10", "M.12", "-"])
def test_ordinary_animal_ids_are_accepted(animal_id: str) -> None:
    assert ROIConfig(**_roi(animal_id)).animal_id == animal_id


def test_file_names_use_the_recording_computers_time_zone(tmp_path: Path) -> None:
    tokyo = timezone(timedelta(hours=9))
    started = datetime(2026, 3, 4, 23, 30, 5, tzinfo=tokyo)
    config = demo_config(tmp_path, fiber_count=1).model_copy(update={"session_start_time": started})

    # The same instant written as UTC is 14:30 on the 4th; the names keep Tokyo time.
    assert session_stamp(config) == "2026-03-04_233005"
    assert animal_folder(config, config.rois[0]).parent.name == "2026-03-04"
    utc = config.model_copy(update={"session_start_time": started.astimezone(UTC)})
    assert local_start_time(utc) == started.astimezone()  # older recordings: this zone


def test_new_recordings_keep_their_time_zone_through_the_spool(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    assert config.session_start_time.utcoffset() == datetime.now().astimezone().utcoffset()
    tokyo = timezone(timedelta(hours=9))
    config = config.model_copy(
        update={"session_start_time": config.session_start_time.astimezone(tokyo)}
    )
    spool = SessionSpool(config, chunk_size=1)
    rig_start = datetime(2026, 3, 4, 14, 30, 6, tzinfo=UTC)
    spool.submit_session_start(rig_start)
    spool.close(complete=False)

    stored = json.loads((spool.path / "config.json").read_text(encoding="utf-8"))
    assert stored["session_start_time"] == "2026-03-04T23:30:06+09:00"


def test_names_too_long_for_a_file_system_are_refused_before_recording(
    tmp_path: Path,
) -> None:
    config = demo_config(tmp_path, fiber_count=1)
    roi = config.rois[0].model_copy(
        update={
            "animal_id": "a" * 128,
            "fiber_id": "f" * 64,
            "brain_region": "r" * 100,
            "label": "l" * 100,
        }
    )
    duplicate = roi.model_copy(update={"fiber_id": "g" * 64})
    long = config.model_copy(update={"rois": (roi, duplicate)})

    with pytest.raises(ValueError, match="255-character limit"):
        check_output_paths(long, windows=False)


def test_paths_past_windows_max_path_are_refused_on_windows(tmp_path: Path) -> None:
    deep = tmp_path / ("x" * 100) / ("y" * 60)
    config = demo_config(deep, fiber_count=1)

    check_output_paths(config, windows=False)
    with pytest.raises(ValueError, match="Windows' 259-character limit"):
        check_output_paths(config, windows=True)


def test_an_existing_output_file_is_refused_before_recording(tmp_path: Path) -> None:
    from driftless_photometry.storage.nwb import _roi_output_paths

    config = demo_config(tmp_path, fiber_count=1)
    final, _partial = _roi_output_paths(config, config.enabled_rois[0])
    final.parent.mkdir(parents=True)
    final.write_bytes(b"")

    with pytest.raises(FileExistsError, match="already exists"):
        check_output_paths(config, windows=False)


def test_session_artifacts_are_replaced_whole_or_not_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from driftless_photometry.domain import AcquisitionData
    from driftless_photometry.storage import session_folder

    config = demo_config(tmp_path, fiber_count=1)
    folder = session_folder.write_session_artifacts(config, AcquisitionData())[0]
    log = next(folder.glob("*_session_log.txt"))
    before = log.read_bytes()

    def full_disk(_source, _target) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(session_folder.os, "replace", full_disk)
    data = AcquisitionData()
    data.session_log = "a longer log that never reaches the disk\n" * 100
    with pytest.raises(OSError, match="No space"):
        session_folder.write_session_artifacts(config, data)

    assert log.read_bytes() == before
    assert not list(folder.glob("*.partial"))
