import json
from pathlib import Path

import h5py
import numpy as np
import pytest
from pydantic import ValidationError
from pynwb import NWBHDF5IO, validate

from driftless_photometry.config import CUSTOM_PROFILE, SessionConfig, demo_config
from driftless_photometry.domain import (
    AcquisitionData,
    ExposureRecord,
    FramePacket,
    InvalidTimeInterval,
    SystemEvent,
    TraceSample,
    TTLEdge,
)
from driftless_photometry.provenance import (
    NWB_RUNTIME_PROVENANCE_SCRATCH_NAME,
    RuntimeProvenance,
)
from driftless_photometry.settings import (
    NWB_SETTINGS_SCRATCH_NAME,
    configuration_from_nwb,
)
from driftless_photometry.storage import write_session_nwbs
from driftless_photometry.storage.session_folder import session_stamp


def _golden_data(tmp_path: Path, *, raw_capture: bool) -> tuple:
    config = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=raw_capture,
        width_px=32,
        height_px=24,
    )
    frames = np.empty((6, 24, 32), dtype=np.uint16)
    data = AcquisitionData()
    data.runtime_provenance = RuntimeProvenance(
        application_version="test-application",
        python_version="test-python",
        operating_system="test-os",
        adapter_name="golden-rig",
        adapter_version="2",
        protocol_version="golden-protocol-v3",
        dependencies=(("pynwb", "test-version"),),
    )
    wavelengths = list(CUSTOM_PROFILE.wavelengths)
    for index in range(6):
        wavelength = wavelengths[index % 3]
        image = np.full((24, 32), 100 + index, dtype=np.uint16)
        frames[index] = image
        exposure = ExposureRecord(
            sequence=index,
            timestamp_s=index * 0.05,
            controller_tick_us=index * 50_000,
            wavelength_nm=wavelength,
            commanded_voltage_v=0.5 + index * 0.1,
        )
        packet = FramePacket(
            frame_id=1000 + index,
            image=image,
            exposure=exposure,
            host_received_s=index * 0.05 + 0.001,
        )
        sample = TraceSample(
            timestamp_s=exposure.timestamp_s,
            frame_id=packet.frame_id,
            sequence=index,
            controller_tick_us=exposure.controller_tick_us,
            wavelength_nm=wavelength,
            values=np.asarray([100 + index, 200 + index], dtype=np.float32),
            saturation_fractions=np.asarray([index / 100, (index + 1) / 100], dtype=np.float32),
        )
        data.append_frame(packet, sample, index if raw_capture else -1)
    data.ttl_edges.extend(
        [
            TTLEdge(0.10, 100_000, 1, "behavior_1", "rising", True, 10),
            TTLEdge(0.20, 200_000, 1, "behavior_1", "falling", False, 11),
        ]
    )
    data.invalid_times.append(
        InvalidTimeInterval(
            start_time_s=0.10,
            stop_time_s=0.15,
            reason="synthetic clock uncertainty",
            source_event="test_clock_discontinuity",
        )
    )
    data.system_events.append(
        SystemEvent(
            timestamp_s=0.15,
            event="acquisition_fault:test_clock_discontinuity",
            detail="synthetic fault detail",
        )
    )
    return config, data, frames


def test_golden_nwb_round_trip_with_embedded_frames(tmp_path: Path) -> None:
    config, data, frames = _golden_data(tmp_path, raw_capture=True)
    wavelength_images = {
        wavelength: frames[index] for index, wavelength in enumerate(CUSTOM_PROFILE.wavelengths)
    }
    reports = write_session_nwbs(
        config,
        data,
        frames=frames,
        calibration_image=frames[0],
        wavelength_images=wavelength_images,
    )
    assert len(reports) == 2
    assert {report.path.name for report in reports} == {
        f"animal-01_not_specified_Fiber_1_{session_stamp(config)}.nwb",
        f"animal-02_not_specified_Fiber_2_{session_stamp(config)}.nwb",
    }
    date = session_stamp(config).split("_")[0]
    assert [report.path.parent for report in reports] == [
        tmp_path / "animal-01" / date / "Photometry",
        tmp_path / "animal-02" / date / "Photometry",
    ]

    for roi_index, report in enumerate(reports):
        assert report.path.exists()
        assert report.frame_count == 6
        assert report.trace_sample_count == 6
        assert report.ttl_edge_count == 2
        assert validate(path=report.path) == []
        assert not report.path.with_name(f"{report.path.stem}.partial.nwb").exists()

        with NWBHDF5IO(report.path, mode="r", load_namespaces=True) as io:
            nwbfile = io.read()
            assert NWB_SETTINGS_SCRATCH_NAME in nwbfile.scratch
            provenance = json.loads(str(nwbfile.get_scratch(NWB_RUNTIME_PROVENANCE_SCRATCH_NAME)))
            assert provenance["adapter_name"] == "golden-rig"
            assert provenance["protocol_version"] == "golden-protocol-v3"
            assert nwbfile.subject.subject_id == config.rois[roi_index].animal_id
            assert nwbfile.acquisition["camera_frames"].data.dtype == np.dtype("uint16")
            assert nwbfile.acquisition["camera_frames"].data.shape == (6, 24, 32)
            assert len(nwbfile.events["camera_frames"]) == 6
            frame_events = nwbfile.events["camera_frames"].to_dataframe()
            assert frame_events["camera_frame_id"].tolist() == data.frame_ids
            assert frame_events["controller_sequence"].tolist() == data.frame_sequences
            assert frame_events["controller_tick_us"].tolist() == data.frame_ticks_us
            assert frame_events["wavelength_nm"].tolist() == data.frame_wavelengths_nm
            np.testing.assert_allclose(
                frame_events["commanded_voltage_v"],
                data.frame_commanded_voltages_v,
            )
            np.testing.assert_allclose(
                frame_events["host_received_s"],
                data.frame_host_received_s,
            )
            np.testing.assert_allclose(
                frame_events["roi_saturation_fraction"],
                [values[roi_index] for values in data.frame_saturation_fractions],
            )
            excitation_events = nwbfile.events["excitation_events"].to_dataframe()
            assert len(excitation_events) == 6
            assert excitation_events["controller_sequence"].tolist() == data.frame_sequences
            assert excitation_events["controller_tick_us"].tolist() == data.frame_ticks_us
            assert excitation_events["wavelength_nm"].tolist() == data.frame_wavelengths_nm
            np.testing.assert_allclose(
                excitation_events["commanded_voltage_v"],
                data.frame_commanded_voltages_v,
            )
            assert len(nwbfile.events["ttl_edges"]) == 2
            invalid_times = nwbfile.intervals["invalid_times"].to_dataframe()
            np.testing.assert_allclose(invalid_times["start_time"], [0.10])
            np.testing.assert_allclose(invalid_times["stop_time"], [0.15])
            assert invalid_times["reason"].tolist() == ["synthetic clock uncertainty"]
            assert invalid_times["source_event"].tolist() == ["test_clock_discontinuity"]
            system_events = nwbfile.events["system_events"].to_dataframe()
            assert system_events["event"].tolist() == [
                "recording_started",
                "recording_stopped",
                "acquisition_fault:test_clock_discontinuity",
            ]
            assert system_events.iloc[-1]["detail"] == "synthetic fault detail"
            assert len(nwbfile.processing["photometry"]["camera_rois"]) == 1
            images = nwbfile.processing["photometry"]["wavelength_roi_images"].images
            assert len(images) == 6
            for wavelength in CUSTOM_PROFILE.wavelengths:
                raw = images[f"raw_reference_{int(wavelength)}nm"].data
                overlay = images[f"roi_overlay_{int(wavelength)}nm"].data
                np.testing.assert_array_equal(raw, wavelength_images[wavelength])
                assert overlay.dtype == np.dtype("uint8")
                assert overlay.shape == (24, 32, 3)
                assert np.any(overlay[:, :, 0] != overlay[:, :, 1])
            table = nwbfile.lab_meta_data["FiberPhotometry"].fiber_photometry_table
            assert len(table) == 3
            assert set(table.to_dataframe()["location"]) == {config.rois[roi_index].brain_region}
            indicators = nwbfile.lab_meta_data["FiberPhotometry"].fiber_photometry_indicators
            assert indicators.indicators["indicator_01"].label == config.rois[roi_index].sensor_type
            for wavelength in CUSTOM_PROFILE.wavelengths:
                series = nwbfile.acquisition[f"raw_fluorescence_{int(wavelength)}"]
                assert series.data.shape == (2, 1)
                samples = data.traces[wavelength]
                np.testing.assert_array_equal(
                    series.data[:, 0],
                    [sample.values[roi_index] for sample in samples],
                )
                frame_indices = [
                    index
                    for index, observed in enumerate(data.frame_wavelengths_nm)
                    if observed == int(wavelength)
                ]
                voltage = nwbfile.stimulus[f"led_{int(wavelength)}_commanded_voltage"]
                np.testing.assert_allclose(
                    voltage.data[:],
                    [data.frame_commanded_voltages_v[index] for index in frame_indices],
                )

        restored, warnings = configuration_from_nwb(report.path)
        assert restored == config
        assert warnings == []


@pytest.mark.parametrize("names_without_region", [False, True])
@pytest.mark.parametrize("raw_capture", [False, True])
def test_legacy_per_roi_nwbs_restore_available_sibling_settings(
    tmp_path: Path, raw_capture: bool, names_without_region: bool
) -> None:
    config, data, frames = _golden_data(tmp_path, raw_capture=raw_capture)
    reports = write_session_nwbs(
        config,
        data,
        frames=frames if raw_capture else None,
        calibration_image=frames[0],
        wavelength_images={
            wavelength: frames[index] for index, wavelength in enumerate(CUSTOM_PROFILE.wavelengths)
        },
    )
    for report in reports:
        with h5py.File(report.path, mode="r+") as handle:
            del handle[f"scratch/{NWB_SETTINGS_SCRATCH_NAME}"]
    # Legacy files sat together, named <session>__<animal>__<region>__<fiber> or, earlier
    # still, <session>__<animal>__<fiber>.
    region = "" if names_without_region else "__not_specified"
    paths = [
        report.path.rename(
            tmp_path / f"{config.session_id}__{roi.animal_id}{region}__{roi.fiber_id}.nwb"
        )
        for report, roi in zip(reports, config.enabled_rois, strict=True)
    ]

    restored, warnings = configuration_from_nwb(paths[-1])

    assert len(restored.rois) == 2
    assert [roi.animal_id for roi in restored.rois] == ["animal-01", "animal-02"]
    assert [channel.wavelength_nm for channel in restored.channels] == list(
        CUSTOM_PROFILE.wavelengths
    )
    assert restored.camera.raw_capture is raw_capture
    assert restored.output_directory == tmp_path
    assert warnings and "legacy NWB" in warnings[0]


def test_each_nwb_is_synced_to_disk_before_it_is_promoted(tmp_path: Path, monkeypatch) -> None:
    import os

    config, data, frames = _golden_data(tmp_path, raw_capture=False)
    synced: set[int] = set()
    unsynced: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        synced.add(os.fstat(fd).st_ino)
        real_fsync(fd)

    def replace(source, target) -> None:
        if str(target).endswith(".nwb") and os.stat(source).st_ino not in synced:
            unsynced.append(str(target))
        real_replace(source, target)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    reports = write_session_nwbs(config, data, calibration_image=frames[0])

    assert len(reports) == 2 and all(report.path.exists() for report in reports)
    assert not unsynced
    assert {os.stat(report.path).st_ino for report in reports} <= synced


def test_roi_files_differing_only_in_letter_case_get_distinct_names(tmp_path: Path) -> None:
    # Windows and macOS treat "DMS" and "dms" as one file name; before 0.4.16 one ROI's
    # file overwrote the other's and was promoted under the wrong name.
    config, data, frames = _golden_data(tmp_path, raw_capture=False)
    rois = [
        config.rois[0].model_copy(update={"animal_id": "m1", "label": "DMS"}),
        config.rois[1].model_copy(update={"animal_id": "m1", "label": "dms"}),
    ]
    config = SessionConfig.model_validate(
        {**config.model_dump(), "rois": [roi.model_dump() for roi in rois]}
    )

    reports = write_session_nwbs(config, data, calibration_image=frames[0])

    names = [report.path.name.casefold() for report in reports]
    assert len(set(names)) == 2
    for report, roi in zip(reports, config.enabled_rois, strict=True):
        assert roi.fiber_id in report.path.name
        with NWBHDF5IO(report.path, mode="r", load_namespaces=True) as io:
            assert io.read().session_id.endswith(roi.fiber_id)


def test_animal_ids_differing_only_in_letter_case_are_refused(tmp_path: Path) -> None:
    config, _data, _frames = _golden_data(tmp_path, raw_capture=False)
    payload = config.model_dump()
    payload["rois"][0]["animal_id"] = "m1"
    payload["rois"][1]["animal_id"] = "M1"
    with pytest.raises(ValidationError, match="would share one folder"):
        SessionConfig.model_validate(payload)


def test_invalid_spans_that_all_start_together_can_be_saved(tmp_path: Path) -> None:
    from driftless_photometry.domain import InvalidTimeInterval

    config, data, frames = _golden_data(tmp_path, raw_capture=False)
    reason, source = "malformed RWD controller frame", "malformed_controller_stream"
    data.invalid_times[:] = [
        InvalidTimeInterval(0.2, 0.25, reason, source),
        InvalidTimeInterval(0.2, 0.25, reason, source),
    ]

    reports = write_session_nwbs(config, data, calibration_image=frames[0])

    with NWBHDF5IO(reports[0].path, mode="r", load_namespaces=True) as io:
        assert len(io.read().intervals["invalid_times"]) == 2


def test_nwb_without_raw_frames_retains_frame_provenance(tmp_path: Path) -> None:
    config, data, frames = _golden_data(tmp_path, raw_capture=False)
    wavelength_images = {
        wavelength: frames[index] for index, wavelength in enumerate(CUSTOM_PROFILE.wavelengths)
    }
    reports = write_session_nwbs(
        config,
        data,
        calibration_image=frames[0],
        wavelength_images=wavelength_images,
    )
    assert len(reports) == 2
    for report in reports:
        with NWBHDF5IO(report.path, mode="r", load_namespaces=True) as io:
            nwbfile = io.read()
            assert "camera_frames" not in nwbfile.acquisition
            event_frame = nwbfile.events["camera_frames"].to_dataframe()
            assert len(event_frame) == 6
            assert not event_frame["raw_saved"].any()
            assert set(event_frame["raw_image_index"]) == {-1}
            assert "wavelength_roi_images" in nwbfile.processing["photometry"].data_interfaces


def test_rejects_raw_frame_count_mismatch_before_writing(tmp_path: Path) -> None:
    config, data, frames = _golden_data(tmp_path, raw_capture=True)
    try:
        write_session_nwbs(config, data, frames=frames[:-1], calibration_image=frames[0])
    except ValueError as error:
        assert "raw frame count" in str(error)
    else:  # pragma: no cover - assertion produces a clearer error than pytest.raises here
        raise AssertionError("expected raw frame count mismatch")
    assert not list(tmp_path.rglob("*.nwb*"))


def test_nwb_paths_are_animal_date_folders_and_animal_region_label_date_names(
    tmp_path: Path,
) -> None:
    from datetime import datetime

    from driftless_photometry.storage.nwb import _roi_output_paths

    config = demo_config(tmp_path, fiber_count=1)
    started = datetime(2026, 3, 9, 14, 5, 7).astimezone()  # local time
    roi = config.rois[0].model_copy(
        update={
            "animal_id": "IM-1140",
            "brain_region": "NAc core / lateral  shell",
            "label": "Left fiber",
        }
    )
    config = config.model_copy(update={"session_start_time": started, "rois": (roi,)})

    final, partial = _roi_output_paths(config, roi)

    assert final == (
        tmp_path.resolve()
        / "IM-1140"
        / "2026-03-09"
        / "Photometry"
        / "IM-1140_NAc_core_lateral_shell_Left_fiber_2026-03-09_140507.nwb"
    )
    assert partial == final.with_name(final.name.replace(".nwb", ".partial.nwb"))
    long_text = roi.model_copy(update={"brain_region": "x" * 256, "label": "y" * 128})
    long_config = config.model_copy(update={"rois": (long_text,)})
    assert len(_roi_output_paths(long_config, long_text)[0].name) < 150


def test_rois_sharing_animal_region_and_label_keep_separate_files(tmp_path: Path) -> None:
    from driftless_photometry.storage.nwb import _roi_output_paths

    config = demo_config(tmp_path, fiber_count=3)
    same = {"animal_id": "M1", "brain_region": "DLS", "label": "Fiber"}
    rois = (
        config.rois[0].model_copy(update=same),
        config.rois[1].model_copy(update=same),
        config.rois[2],
    )
    config = config.model_copy(update={"rois": rois})
    stamp = session_stamp(config)

    assert [_roi_output_paths(config, roi)[0].name for roi in rois] == [
        f"M1_DLS_Fiber_fiber_01_{stamp}.nwb",
        f"M1_DLS_Fiber_fiber_02_{stamp}.nwb",
        f"animal-03_not_specified_Fiber_3_{stamp}.nwb",
    ]


def test_a_second_recording_the_same_day_adds_files_beside_the_first(tmp_path: Path) -> None:
    from datetime import timedelta

    config, data, frames = _golden_data(tmp_path, raw_capture=False)
    later = config.model_copy(
        update={
            "session_id": "later-session",
            "session_start_time": config.session_start_time + timedelta(seconds=1),
        }
    )
    if session_stamp(later)[:10] != session_stamp(config)[:10]:  # ran across local midnight
        later = later.model_copy(
            update={"session_start_time": config.session_start_time - timedelta(seconds=1)}
        )

    first = write_session_nwbs(config, data, calibration_image=frames[0])
    second = write_session_nwbs(later, data, calibration_image=frames[0])

    assert [a.path.parent for a in first] == [b.path.parent for b in second]
    assert all(report.path.exists() for report in (*first, *second))
    assert len({report.path for report in (*first, *second)}) == 4


def test_per_exposure_records_are_numeric_and_compressed(tmp_path: Path) -> None:
    """Regression: per-exposure text and uncompressed ids and timestamps made a
    70-minute, 509,342-exposure ROI file 74 MB, of which the traces were 1.2 MB."""

    import h5py

    config, data, _frames = _golden_data(tmp_path, raw_capture=False)
    reports = write_session_nwbs(config, data, calibration_image=np.zeros((24, 32), np.uint16))

    with h5py.File(reports[0].path, "r") as nwb:
        for table in ("camera_frames", "excitation_events"):
            group = nwb["events"][table]
            for name, dataset in group.items():
                assert dataset.dtype.kind in "biuf", f"{table}/{name} is {dataset.dtype}"
                assert dataset.compression == "gzip", f"{table}/{name} is not compressed"
            assert "1 = phase_derived" in group["wavelength_source"].attrs["description"]
        for group in (nwb["acquisition"], nwb["stimulus"]["presentation"]):
            for name, series in group.items():
                if "timestamps" in series:
                    assert series["timestamps"].compression == "gzip", name
                    assert series["data"].compression == "gzip", name


def test_simulator_recordings_are_marked_simulated_not_a_thorlabs_camera(tmp_path: Path) -> None:
    from driftless_photometry.acquisition import AcquisitionEngine
    from driftless_photometry.hardware import SimulatedRig

    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    result = AcquisitionEngine().run(config, SimulatedRig(config), duration_s=0.3)

    with NWBHDF5IO(result.reports[0].path, mode="r", load_namespaces=True) as io:
        nwb = io.read()
        model = nwb.devices["cs505mu_camera"].model
        assert model.model_number == "simulated camera"  # was "CS505MU" before 0.4.40
        assert "Thorlabs" not in model.manufacturer
        assert nwb.data_collection.startswith("SIMULATED")
        assert "simulated" in list(nwb.keywords[:])


def test_promotion_never_overwrites_a_file_that_appeared_while_saving(
    tmp_path: Path, monkeypatch
) -> None:
    from driftless_photometry.storage import nwb as nwb_module

    config, data, frames = _golden_data(tmp_path, raw_capture=False)
    real_write = nwb_module._write_roi_partial_nwb
    appeared: list[Path] = []

    def write_then_collide(*args, **kwargs):
        report = real_write(*args, **kwargs)
        if not appeared:  # another program saves a file under the first ROI's name
            report.path.write_bytes(b"someone else's data")
            appeared.append(report.path)
        return report

    monkeypatch.setattr(nwb_module, "_write_roi_partial_nwb", write_then_collide)
    with pytest.raises(FileExistsError, match="appeared while saving"):
        write_session_nwbs(config, data, calibration_image=frames[0])
    assert appeared[0].read_bytes() == b"someone else's data"


def test_runtime_provenance_names_the_hdf5_library() -> None:
    from driftless_photometry.provenance import capture_runtime_provenance

    versions = dict(capture_runtime_provenance(adapter_name="test").dependencies)
    assert "h5py" in versions and versions["HDF5"].count(".") == 2


def _inspector_message(check: str, object_name: str):
    from nwbinspector import Importance, InspectorMessage

    return InspectorMessage(
        message="test",
        importance=Importance.CRITICAL,
        check_function_name=check,
        object_type="TimeSeries",
        object_name=object_name,
        location=f"/acquisition/{object_name}",
    )


def test_only_the_raw_frames_are_excused_from_the_orientation_check() -> None:
    from driftless_photometry.storage.nwb import _expected_inspector_message

    assert _expected_inspector_message(
        _inspector_message("check_data_orientation", "camera_frames")
    )
    for message in (
        _inspector_message("check_data_orientation", "raw_fluorescence_470"),
        _inspector_message("check_data_orientation", "led_470_commanded_voltage"),
        _inspector_message("check_timestamps_ascending", "camera_frames"),
    ):
        assert not _expected_inspector_message(message)


# Every Inspector message a DBF file draws below CRITICAL, and why it is accepted. A new
# one fails this test, so it is looked at rather than lost under the CRITICAL threshold.
ACCEPTED_INSPECTOR_MESSAGES = {
    # Operator decisions: DBF does not collect these, and placeholders would be false.
    ("check_subject_age", "Subject"),
    ("check_subject_species_exists", "Subject"),
    ("check_experiment_description", "NWBFile"),
    ("check_institution", "NWBFile"),
    # Experimenter is free text, not always "Last, First".
    ("check_experimenter_form", "NWBFile"),
    # The contract requires explicit timestamps even when they happen to be regular.
    ("check_regular_timestamps", "CommandedVoltageSeries"),
    ("check_regular_timestamps", "FiberPhotometryResponseSeries"),
    ("check_regular_timestamps", "ImageSeries"),
    ("check_regular_timestamps", "TimeSeries"),  # RWD led_<nm>_commanded_power
    # "photometry" is the module's documented name; each file holds one ROI row.
    ("check_processing_module_name", "ProcessingModule"),
    ("check_single_row", "DynamicTable"),
    # camera_frames is [time, y, x]; a short recording has fewer frames than rows.
    ("check_data_orientation", "ImageSeries"),
}


@pytest.mark.parametrize("system", ["custom", "rwd"])
def test_inspector_messages_at_every_level_are_known(tmp_path: Path, system: str) -> None:
    from nwbinspector import Importance, inspect_nwbfile
    from rwd_bench import Bench, rwd_config

    from driftless_photometry.acquisition import AcquisitionEngine
    from driftless_photometry.hardware import SimulatedRig

    if system == "rwd":
        config = rwd_config(tmp_path, fiber_count=2)
        rig = Bench(config).rig
    else:
        config = demo_config(tmp_path, fiber_count=2, width_px=64, height_px=48, raw_capture=True)
        rig = SimulatedRig(config, seed=1)
    result = AcquisitionEngine().run(config, rig, duration_s=0.3 if system == "custom" else 1.0)

    found = {
        (message.check_function_name, message.object_type)
        for report in result.reports
        for message in inspect_nwbfile(
            report.path,
            skip_validate=True,
            importance_threshold=Importance.BEST_PRACTICE_SUGGESTION,
        )
    }
    assert found <= ACCEPTED_INSPECTOR_MESSAGES, found - ACCEPTED_INSPECTOR_MESSAGES


def test_a_configured_wavelength_never_observed_has_an_empty_response_series(
    tmp_path: Path,
) -> None:
    from test_spool import _submit_frames

    from driftless_photometry.storage import SessionSpool, recover_session_spool

    config = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=1)
    _submit_frames(spool, 1)  # stopped within the first excitation cycle: 405 nm only
    spool.close(complete=False)

    report = recover_session_spool(spool.path).nwb

    with NWBHDF5IO(report.path, mode="r", load_namespaces=True) as io:
        nwbfile = io.read()
        for wavelength in (405, 470, 565):
            response = nwbfile.acquisition[f"raw_fluorescence_{wavelength}"]
            command = nwbfile.stimulus[f"led_{wavelength}_commanded_voltage"]
            observed = 1 if wavelength == 405 else 0
            assert response.data.shape == (observed, 1)
            assert len(response.timestamps) == len(command.data) == observed


def test_promotion_never_overwrites_a_file_that_appears_in_the_last_instant(
    tmp_path: Path, monkeypatch
) -> None:
    # Before 0.4.93 the final name was checked, then os.replace'd: a file saved under
    # that name in between was overwritten. Now the rename itself refuses.
    from driftless_photometry.storage import nwb as nwb_module

    config, data, frames = _golden_data(tmp_path, raw_capture=False)
    real_promote = nwb_module._durable_promote
    appeared: list[Path] = []

    def collide_then_promote(partial_path: Path, final_path: Path) -> None:
        if not appeared:  # saved by another program after every check DBF makes
            final_path.write_bytes(b"someone else's data")
            appeared.append(final_path)
        real_promote(partial_path, final_path)

    monkeypatch.setattr(nwb_module, "_durable_promote", collide_then_promote)
    with pytest.raises(FileExistsError, match="appeared while saving"):
        write_session_nwbs(config, data, calibration_image=frames[0])
    assert appeared[0].read_bytes() == b"someone else's data"
    partial = appeared[0].with_name(appeared[0].name.replace(".nwb", ".partial.nwb"))
    assert partial.exists()  # the validated file is kept for recovery


@pytest.mark.parametrize("hard_links", [True, False])
def test_renaming_refuses_an_existing_target_and_keeps_both(
    tmp_path: Path, monkeypatch, hard_links: bool
) -> None:
    import os

    from driftless_photometry.storage.nwb import _rename_without_replacing

    if not hard_links:  # exFAT and some network shares

        def no_links(*_args) -> None:
            raise PermissionError("operation not permitted")

        monkeypatch.setattr(os, "link", no_links)
    source, target = tmp_path / "a.partial.nwb", tmp_path / "a.nwb"
    source.write_bytes(b"validated")
    target.write_bytes(b"other")

    with pytest.raises(FileExistsError):
        _rename_without_replacing(source, target)
    assert source.read_bytes() == b"validated" and target.read_bytes() == b"other"

    target.unlink()
    _rename_without_replacing(source, target)
    assert target.read_bytes() == b"validated" and not source.exists()


def test_event_tables_that_grow_with_the_recording_are_written_column_wise(
    tmp_path: Path, monkeypatch
) -> None:
    # Per-row add_row for TTL edges, marks and dropped frames dominated saving long
    # recordings: 20 000 edges into nine files took 110 s instead of 45 s (0.4.98).
    from pynwb.file import EventsTable

    from driftless_photometry.domain import DroppedFrameEvent, EventMark, TTLEdge

    config, data, frames = _golden_data(tmp_path, raw_capture=False)
    golden_edges = len(data.ttl_edges)
    data.ttl_edges.extend(
        TTLEdge(
            0.01 * i, 10_000 * i, 1, "lick", "rising" if i % 2 == 0 else "falling", i % 2 == 0, i
        )
        for i in range(10)
    )
    data.event_marks.append(EventMark(0.02, "Tone", "button", "", duration_s=1.5))
    data.dropped_frames.append(DroppedFrameEvent(0.03, 3, 5, 2, "sequence_gap"))
    rows: list[str] = []
    real_add_row = EventsTable.add_row

    def counting_add_row(self, *args, **kwargs):
        rows.append(self.name)
        return real_add_row(self, *args, **kwargs)

    monkeypatch.setattr(EventsTable, "add_row", counting_add_row)
    reports = write_session_nwbs(config, data, calibration_image=frames[0])

    assert set(rows) <= {"system_events"}  # a handful of lifecycle rows only
    with NWBHDF5IO(reports[0].path, mode="r", load_namespaces=True) as io:
        events = io.read().events
        assert len(events["ttl_edges"]) == golden_edges + 10
        marks = events["event_marks"]
        assert marks["duration"].data[:].tolist() == [1.5]
        assert marks["duration"].description.startswith("The duration of each event")
        assert events["dropped_frame_events"]["missing_count"].data[:].tolist() == [2]


def _long_recording(frames: int, config: SessionConfig):
    """Frame columns as a spool load holds them, built directly so the test stays fast."""

    from driftless_photometry.domain import Column, WavelengthSourceColumn

    data = AcquisitionData()
    rois = len(config.enabled_rois)
    index = np.arange(frames, dtype=np.int64)
    data.frame_ids = Column(index + 1)
    data.frame_timestamps_s = Column(index / 120)
    data.frame_sequences = Column(index.copy())
    data.frame_ticks_us = Column(index * 8333)
    wavelengths = np.asarray([int(w) for w in CUSTOM_PROFILE.wavelengths], dtype=np.uint16)
    data.frame_wavelengths_nm = Column(wavelengths[index % 3])
    data.frame_commanded_voltages_v = Column(np.full(frames, 1.25, dtype=np.float32))
    data.frame_commanded_power_percent = Column(np.full(frames, np.nan, dtype=np.float32))
    data.frame_camera_indices = Column(np.ones(frames, dtype=np.uint8))
    data.frame_wavelength_sources = WavelengthSourceColumn(np.zeros(frames, dtype=np.uint8))
    data.frame_camera_timestamps_ns = Column(np.full(frames, -1, dtype=np.int64))
    data.frame_host_received_s = Column(index / 120 + 0.001)
    data.frame_values = Column(np.full((frames, rois), 100.0, dtype=np.float32))
    data.frame_saturation_fractions = Column(np.zeros((frames, rois), dtype=np.float32))
    data.frame_saved_indices = Column(np.full(frames, -1, dtype=np.int64))
    return data


def test_saving_holds_a_bounded_amount_of_memory_per_frame(tmp_path: Path, monkeypatch) -> None:
    # Audit S7: finalization memory grew with recording length. Saving widened the held
    # columns again in every ROI file, and each file's copies stayed alive in its NWB
    # container tree until Python's cycle collector ran, so they piled up across files;
    # verification then read each stored column back whole. For three ROIs that came to
    # about 130 B per frame above the loaded data (0.4.99); now about 80: 46 for the
    # per-exposure arrays shared by every file and 12 per file.
    #
    # Measured as a slope across two lengths, since a file's fixed cost is larger than a
    # short recording's per-frame cost. PyNWB validation and the NWB Inspector are
    # stubbed out: they read the file back with a fixed ~10 MB cost that would hide the
    # slope. The cycle collector is off while measuring, as it can be for the whole save
    # under the GUI's collector, so leftovers from earlier files count.
    import gc
    import tracemalloc

    from driftless_photometry.storage import nwb as nwb_module

    monkeypatch.setattr(nwb_module, "validate", lambda path: [])
    monkeypatch.setattr(nwb_module, "inspect_nwbfile", lambda *args, **kwargs: iter(()))

    def write_peak(name: str, frames: int) -> int:
        config = demo_config(tmp_path / name, fiber_count=3, width_px=16, height_px=12)
        data = _long_recording(frames, config)
        image = np.zeros((12, 16), dtype=np.uint16)
        gc.collect()
        gc.disable()
        tracemalloc.start()
        try:
            held = tracemalloc.get_traced_memory()[0]
            reports = write_session_nwbs(config, data, calibration_image=image)
            peak = tracemalloc.get_traced_memory()[1] - held
        finally:
            tracemalloc.stop()
            gc.enable()
        assert reports[0].frame_count == frames
        return peak

    write_peak("warm", 1_000)  # loads the NWB namespaces once
    small, large = 5_000, 45_000
    per_frame = (write_peak("large", large) - write_peak("small", small)) / (large - small)
    assert per_frame < 100, f"saving holds {per_frame:.0f} B per frame"


def test_verification_reads_stored_datasets_a_block_at_a_time(monkeypatch) -> None:
    from driftless_photometry.storage import nwb as nwb_module

    class Stored:
        def __init__(self, array: np.ndarray) -> None:
            self.array = array
            self.requests: list[slice] = []

        def __getitem__(self, key):
            self.requests.append(key)
            return self.array[key]

    monkeypatch.setattr(nwb_module, "_VERIFY_BLOCK_ROWS", 4)
    stored = Stored(np.arange(10, dtype=np.int64))
    nwb_module._verify_blocks(stored, np.arange(10, dtype=np.uint16), "mismatch")
    assert stored.requests == [slice(0, 4), slice(4, 8), slice(8, 10)]
    floats = Stored(np.asarray([0.5, np.nan, 2.0]))
    nwb_module._verify_blocks(floats, np.asarray([0.5, np.nan, 2.0], np.float32), "mismatch")
    with pytest.raises(RuntimeError, match="mismatch"):
        nwb_module._verify_blocks(Stored(np.arange(10)), np.r_[np.arange(9), 0], "mismatch")


@pytest.mark.parametrize(
    ("dataset", "message"),
    [
        ("events/camera_frames/host_received_s", "camera_frames.host_received_s mismatch"),
        ("events/excitation_events/wavelength_nm", "excitation_events.wavelength_nm mismatch"),
        ("acquisition/raw_fluorescence_565/data", "trace values mismatch"),
        ("acquisition/camera_frames/timestamps", "raw frame timestamps mismatch"),
        ("stimulus/presentation/led_470_commanded_voltage/data", "intensity mismatch"),
    ],
)
def test_block_verification_finds_a_change_in_the_last_block(
    tmp_path: Path, monkeypatch, dataset: str, message: str
) -> None:
    import shutil

    from driftless_photometry.storage import nwb as nwb_module

    monkeypatch.setattr(nwb_module, "_VERIFY_BLOCK_ROWS", 1)
    config, data, frames = _golden_data(tmp_path, raw_capture=True)
    images = {w: frames[i] for i, w in enumerate(CUSTOM_PROFILE.wavelengths)}
    reports = write_session_nwbs(
        config, data, frames=frames, calibration_image=frames[0], wavelength_images=images
    )
    changed = tmp_path / "changed.nwb"
    shutil.copy(reports[0].path, changed)
    with h5py.File(changed, "r+") as handle:
        handle[dataset][-1] += 1

    with pytest.raises(RuntimeError, match=message):
        nwb_module._round_trip_verify(
            changed, config, data, frames, images, 0, calibration_image=frames[0]
        )
