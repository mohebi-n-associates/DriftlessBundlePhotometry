import pytest

from driftless_photometry.domain import InvalidTimeInterval, SystemEvent


def test_invalid_time_interval_requires_ordered_finite_bounds() -> None:
    with pytest.raises(ValueError, match="ordered and non-negative"):
        InvalidTimeInterval(1.0, 0.5, "clock reset", "controller_reset")
    with pytest.raises(ValueError, match="finite"):
        InvalidTimeInterval(0.0, float("inf"), "clock reset", "controller_reset")


def test_invalid_time_interval_requires_reason_and_source() -> None:
    with pytest.raises(ValueError, match="reason and source_event"):
        InvalidTimeInterval(0.0, 0.5, "", "controller_reset")


def test_system_event_requires_a_finite_timestamp_and_classification() -> None:
    assert SystemEvent(0.5, "camera_disconnect", "USB link lost").detail == "USB link lost"
    with pytest.raises(ValueError, match="timestamp"):
        SystemEvent(float("nan"), "camera_disconnect")
    with pytest.raises(ValueError, match="classification"):
        SystemEvent(0.0, "")


def test_columns_grow_by_appending_and_read_like_lists() -> None:
    import numpy as np

    from driftless_photometry.domain import Column

    column = Column.empty(np.uint16)
    for value in range(40):
        column.append(value)
    assert len(column) == 40
    assert column == list(range(40))
    assert column[-1] == 39 and isinstance(column[-1], int)
    assert np.asarray(column).dtype == np.uint16
    view = np.asarray(column)
    column.append(40)
    assert len(view) == 40  # earlier views do not change
    rows = Column.empty(np.float32, rows=True)
    rows.append([0.5, 0.25])
    rows.append(np.asarray([1.0, 2.0]))
    assert np.asarray(rows).shape == (2, 2)
    with pytest.raises(ValueError, match="shape"):
        rows.append([1.0, 2.0, 3.0])


def test_wavelength_sources_are_held_as_codes_and_read_as_names() -> None:
    import numpy as np

    from driftless_photometry.domain import WavelengthSourceColumn

    sources = WavelengthSourceColumn()
    sources.append("controller")
    sources.append("phase_derived")
    assert sources == ["controller", "phase_derived"]
    assert sources[1] == "phase_derived"
    assert sources.codes.tolist() == [0, 1] and sources.codes.dtype == np.uint8
    assert list(sources[1:]) == ["phase_derived"]
    with pytest.raises(ValueError, match="unknown wavelength source"):
        sources.append("guessed")
    with pytest.raises(ValueError, match="unknown wavelength source code"):
        WavelengthSourceColumn(np.asarray([2], dtype=np.uint8))


def test_acquisition_data_holds_frames_as_columns_and_traces_as_views() -> None:
    import numpy as np

    from driftless_photometry.config import CUSTOM_PROFILE
    from driftless_photometry.domain import (
        AcquisitionData,
        ExposureRecord,
        FramePacket,
        TraceSample,
    )

    data = AcquisitionData()
    wavelengths = list(CUSTOM_PROFILE.wavelengths)
    image = np.zeros((2, 2), dtype=np.uint16)
    for index in range(6):
        wavelength = wavelengths[index % 3]
        exposure = ExposureRecord(index, index * 0.1, index * 100, wavelength, 1.0)
        sample = TraceSample(
            index * 0.1,
            index + 7,
            index,
            index * 100,
            wavelength,
            np.asarray([index, -index], dtype=np.float32),
            np.zeros(2, dtype=np.float32),
        )
        data.append_frame(FramePacket(index + 7, image, exposure, index * 0.1), sample, -1)

    assert np.asarray(data.frame_wavelengths_nm).dtype == np.uint16
    assert np.asarray(data.frame_camera_indices).dtype == np.uint8
    assert np.asarray(data.frame_values).shape == (6, 2)
    trace = data.traces[wavelengths[1]]
    assert len(trace) == 2
    assert trace.frame_ids.tolist() == [8, 11]
    assert trace.roi_values(1).tolist() == [-1.0, -4.0]
    assert [sample.sequence for sample in trace] == [1, 4]
    assert trace[1].values.tolist() == [4.0, -4.0]
    assert sum(len(samples) for samples in data.traces.values()) == 6

    exposure = ExposureRecord(6, 0.6, 600, wavelengths[0], 1.0)
    mismatched = TraceSample(
        0.7, 13, 6, 600, wavelengths[0], np.zeros(2, np.float32), np.zeros(2, np.float32)
    )
    with pytest.raises(ValueError, match="does not describe"):
        data.append_frame(FramePacket(13, image, exposure, 0.6), mismatched, -1)
