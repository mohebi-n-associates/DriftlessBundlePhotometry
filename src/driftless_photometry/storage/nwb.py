"""Build, validate, and atomically finalize canonical per-ROI NWB outputs."""

from __future__ import annotations

import errno
import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from hdmf.backends.hdf5.h5_utils import H5DataIO
from hdmf.common import DynamicTable, ElementIdentifiers, VectorData
from hdmf.data_utils import DataChunkIterator
from ndx_fiber_photometry import (
    CommandedVoltageSeries,
    FiberPhotometry,
    FiberPhotometryIndicators,
    FiberPhotometryResponseSeries,
    FiberPhotometryTable,
)
from ndx_ophys_devices import (
    ExcitationSource,
    ExcitationSourceModel,
    FiberInsertion,
    Indicator,
    OpticalFiber,
    OpticalFiberModel,
    Photodetector,
    PhotodetectorModel,
)
from nwbinspector import Importance, InspectorMessage, inspect_nwbfile
from pynwb import NWBHDF5IO, NWBFile, TimeSeries, validate
from pynwb.base import Images
from pynwb.epoch import TimeIntervals
from pynwb.event import DurationVectorData, TimestampVectorData
from pynwb.file import EventsTable, Subject
from pynwb.image import GrayscaleImage, ImageSeries, RGBImage

from driftless_photometry import __version__
from driftless_photometry.config import (
    RWD_PROFILE,
    ROIConfig,
    SessionConfig,
    SystemProfile,
    Wavelength,
    profile_for,
)
from driftless_photometry.diagnostics import FinalizationProgress, FinalizationStage
from driftless_photometry.domain import (
    WAVELENGTH_SOURCE_CODES,
    AcquisitionData,
    MeanReferenceImage,
    trace_timestamps,
)
from driftless_photometry.provenance import (
    NWB_RUNTIME_PROVENANCE_SCRATCH_NAME,
    capture_runtime_provenance,
)
from driftless_photometry.roi import (
    auto_contrast_levels,
    render_annotated_rois,
    rois_for_camera,
)
from driftless_photometry.settings import NWB_SETTINGS_SCRATCH_NAME, settings_json

from .frames import FrameStream
from .session_folder import animal_folder, animal_name, session_stamp

if TYPE_CHECKING:
    from numpy.typing import NDArray


_WAVELENGTH_SOURCE_DESCRIPTION = (
    "How the wavelength is known, as a code: 0 = controller (reported by the timing "
    "controller for this exposure); 1 = phase_derived (derived from camera identity and "
    "the trigger slot after a sequencer restart; RWD hardware only). DBF 0.3.x and earlier "
    "stored the names as text."
)


def _wavelength_source_codes(data: AcquisitionData) -> NDArray[np.uint8]:
    """One small integer per exposure: a text value per row took ~6 MB per 100,000 rows."""

    return data.frame_wavelength_sources.codes


def _saturation(data: AcquisitionData, roi_count: int) -> NDArray[np.float32]:
    """Per-frame ROI saturation fractions as one ``[frame, roi]`` array (not a copy)."""

    fractions = np.asarray(data.frame_saturation_fractions, dtype=np.float32)
    if not len(fractions):
        return np.empty((0, roi_count), dtype=np.float32)
    return fractions


def _frames_of(data: AcquisitionData, wavelength: Wavelength) -> NDArray[np.bool_]:
    return np.asarray(data.frame_wavelengths_nm) == int(wavelength)


def _control_codes(profile: SystemProfile) -> dict[Wavelength, int]:
    """ImageSeries control values: each wavelength's index in the system's wavelength list."""

    return {wavelength: index for index, wavelength in enumerate(profile.wavelengths)}


def _control_descriptions(profile: SystemProfile) -> list[str]:
    return [f"{int(wavelength)} nm" for wavelength in profile.wavelengths]


@dataclass(frozen=True, slots=True)
class _Intensity:
    """The commanded-intensity column for a system: volts (Custom) or percent (RWD)."""

    column: str
    unit: str
    description: str

    def stored(self, data: AcquisitionData) -> np.ndarray:
        """The per-frame values as held: float32 when loaded from a spool."""

        if self.unit == "percent":
            return np.asarray(data.frame_commanded_power_percent)
        return np.asarray(data.frame_commanded_voltages_v)

    def values(self, data: AcquisitionData) -> NDArray[np.float64]:
        """The per-frame values as events tables store them."""

        return np.asarray(self.stored(data), dtype=np.float64)


def _intensity(config: SessionConfig) -> _Intensity:
    if profile_for(config.source).intensity_unit == "%":
        return _Intensity(
            "commanded_power_percent",
            "percent",
            "Commanded RWD LED power ratio (0-100 %) for this exposure; not an optical "
            "power measurement.",
        )
    return _Intensity(
        "commanded_voltage_v", "volts", "Actual commanded LED intensity for this exposure."
    )


@dataclass(frozen=True, slots=True)
class _SessionColumns:
    """Per-exposure arrays as NWB files store them, built once and shared by every ROI file.

    The held columns are narrow, and NWB files store int64 and float64. Each file's
    container tree holds what it was given until Python's cycle collector frees it,
    which can be several files later (or, under the GUI's collector, later still), so
    widening per file left up to nine copies alive. Shared, there is one.
    """

    ids: NDArray[np.int64]
    wavelengths: NDArray[np.int64]
    camera_indices: NDArray[np.int64]
    intensities: NDArray[np.float64]
    raw_saved: NDArray[np.bool_]
    timestamps: Mapping[Wavelength, NDArray[np.float64]]
    """Each enabled wavelength's exposure times (its commanded and response series')."""
    commands: Mapping[Wavelength, NDArray[np.float32]]
    """Each enabled wavelength's commanded intensity series."""
    controls: NDArray[np.uint8] | None
    """Raw frames' wavelength control values, when raw frames are saved."""

    @classmethod
    def of(cls, config: SessionConfig, data: AcquisitionData, *, raw: bool) -> _SessionColumns:
        stored = _intensity(config).stored(data)
        timestamps = {}
        commands = {}
        for channel in config.enabled_channels:
            wavelength = channel.wavelength_nm
            timestamps[wavelength] = trace_timestamps(data.traces[wavelength])
            commands[wavelength] = np.asarray(
                stored[_frames_of(data, wavelength)], dtype=np.float32
            )
        return cls(
            ids=np.arange(len(data.frame_ids), dtype=np.int64),
            wavelengths=np.asarray(data.frame_wavelengths_nm, dtype=np.int64),
            camera_indices=np.asarray(data.frame_camera_indices, dtype=np.int64),
            intensities=np.asarray(stored, dtype=np.float64),
            raw_saved=np.asarray(data.frame_saved_indices) >= 0,
            timestamps=timestamps,
            commands=commands,
            controls=(
                _wavelength_controls(data, _control_codes(profile_for(config.source)))
                if raw
                else None
            ),
        )


def _camera_device_names(config: SessionConfig) -> dict[int, str]:
    profile = profile_for(config.source)
    if profile is RWD_PROFILE:
        return {camera: f"rwd_camera_{camera}" for camera in range(1, profile.camera_count + 1)}
    return {1: "cs505mu_camera"}


def _tick_description(config: SessionConfig) -> str:
    if profile_for(config.source) is RWD_PROFILE:
        return (
            "Exposure time on the RWD board's trigger grid in microseconds since session "
            "zero; derived, because the RWD controller reports no per-exposure ticks."
        )
    return "Unwrapped raw controller tick in microseconds."


def _sequence_description(config: SessionConfig) -> str:
    if profile_for(config.source) is RWD_PROFILE:
        return "Monotonic exposure sequence counted from the RWD board's trigger slots."
    return "Monotonic exposure sequence reported by the controller."


@dataclass(frozen=True, slots=True)
class NWBWriteReport:
    path: Path
    pynwb_validation_errors: tuple[str, ...]
    inspector_messages: tuple[str, ...]
    frame_count: int
    trace_sample_count: int
    ttl_edge_count: int


def _safe_filename(value: str) -> str:
    safe = "".join(
        character if character.isalnum() or character in "-_." else "_" for character in value
    )
    safe = safe.strip("._")
    if not safe:
        raise ValueError("session_id does not contain filename-safe characters")
    return safe


_EVENTS_TIMESTAMP_DESCRIPTION = next(
    column["description"] for column in EventsTable.__columns__ if column["name"] == "timestamp"
)


_IMAGE_COMPRESSION = {"compression": "gzip", "compression_opts": 4}
"""Lossless: the reference and ROI images are most of an ROI file when uncompressed."""


def _compressed(data):
    return H5DataIO(np.asarray(data), **_IMAGE_COMPRESSION)


def _grayscale_image(*, name: str, data, description: str) -> GrayscaleImage:
    return GrayscaleImage(name=name, data=_compressed(data), description=description)


def _rgb_image(*, name: str, data, description: str) -> RGBImage:
    return RGBImage(name=name, data=_compressed(data), description=description)


_COLUMN_COMPRESSION = {"compression": "gzip", "compression_opts": 4, "shuffle": True}


def _column_data(values):
    """Numeric per-frame columns are stored compressed; text columns as they are.

    Per-exposure columns are numeric for this reason: variable-length text cannot be
    compressed in HDF5.
    """

    array = np.asarray(values)
    if len(array) and array.dtype.kind in "biuf":
        return H5DataIO(array, **_COLUMN_COMPRESSION)
    return list(values)


def _series_data(values, dtype) -> H5DataIO:
    """Per-exposure series data and timestamps, compressed losslessly."""

    return H5DataIO(np.asarray(values, dtype=dtype), **_COLUMN_COMPRESSION)


_EVENTS_DURATION_DESCRIPTION = next(
    column["description"] for column in EventsTable.__columns__ if column["name"] == "duration"
)
"""What ``add_row`` writes as the duration column's description."""


def _make_events_table(
    name: str,
    description: str,
    source_description: str,
    columns: tuple[tuple[str, str], ...],
    values: Mapping[str, list] | None = None,
    ids: NDArray[np.int64] | None = None,
) -> EventsTable:
    """An empty events table, or with ``values`` (every column plus ``timestamp``) filled.

    Filling columns at once stores exactly what ``add_row`` would, without its per-row
    argument checking, which dominated saving long recordings. An optional ``duration``
    entry in ``values`` becomes EventsTable's own duration column, last, as ``add_row``
    would add it. ``ids`` are the row IDs, if already built.
    """

    if values is None:
        table = EventsTable(
            name=name,
            description=description,
            source_description=source_description,
        )
        for column_name, column_description in columns:
            table.add_column(name=column_name, description=column_description)
        return table
    named = (
        "timestamp",
        *(c for c, _ in columns),
        *(("duration",) if "duration" in values else ()),
    )
    lengths = {len(values[column]) for column in named}
    if len(lengths) != 1:
        raise ValueError(f"{name} columns have different lengths: {sorted(lengths)}")
    (row_count,) = lengths
    return EventsTable(
        name=name,
        description=description,
        source_description=source_description,
        id=ElementIdentifiers(
            name="id",
            data=H5DataIO(
                np.arange(row_count, dtype=np.int64) if ids is None else ids,
                **_COLUMN_COMPRESSION,
            ),
        ),
        columns=[
            TimestampVectorData(
                name="timestamp",
                description=_EVENTS_TIMESTAMP_DESCRIPTION,
                data=_column_data(values["timestamp"]),
            ),
            *(
                VectorData(
                    name=column,
                    description=text,
                    data=_column_data(values[column]),
                )
                for column, text in columns
            ),
            *(
                (
                    DurationVectorData(
                        name="duration",
                        description=_EVENTS_DURATION_DESCRIPTION,
                        data=_column_data(values["duration"]),
                    ),
                )
                if "duration" in values
                else ()
            ),
        ],
    )


def _validate_inputs(
    config: SessionConfig,
    data: AcquisitionData,
    frames: NDArray[np.uint16] | FrameStream | None,
    calibration_image: NDArray[np.uint16] | None,
    wavelength_images: Mapping[Wavelength, NDArray[np.uint16]] | None,
) -> None:
    profile = profile_for(config.source)
    frame_count = len(data.frame_ids)
    parallel_lengths = {
        len(data.frame_timestamps_s),
        len(data.frame_sequences),
        len(data.frame_ticks_us),
        len(data.frame_wavelengths_nm),
        len(data.frame_commanded_voltages_v),
        len(data.frame_commanded_power_percent),
        len(data.frame_camera_indices),
        len(data.frame_wavelength_sources),
        len(data.frame_camera_timestamps_ns),
        len(data.frame_host_received_s),
        len(data.frame_saturation_fractions),
        len(data.frame_saved_indices),
        frame_count,
    }
    if len(parallel_lengths) != 1:
        raise ValueError("camera frame metadata columns have different lengths")

    expected_roi_count = len(config.enabled_rois)
    # Vectorized: a long recording has millions of frames.
    saturation = _saturation(data, expected_roi_count)
    if frame_count:
        power = np.asarray(data.frame_commanded_power_percent, dtype=np.float64)
        voltage = np.asarray(data.frame_commanded_voltages_v, dtype=np.float64)
        if profile.intensity_unit == "%":
            if not np.all(np.isfinite(power) & (power >= 0) & (power <= 100)):
                raise ValueError("per-frame commanded power must be between 0 and 100 %")
            if np.any(np.isfinite(voltage)):
                raise ValueError(f"{profile.display_name} frames do not command a voltage")
        elif not np.all(np.isfinite(voltage) & (voltage >= 0) & (voltage <= 5)):
            raise ValueError("per-frame commanded voltage must be finite and between 0 and 5 V")
        cameras = np.asarray(data.frame_camera_indices)
        wavelengths = np.asarray(data.frame_wavelengths_nm)
        for camera_index in np.unique(cameras).tolist():
            if not 1 <= camera_index <= profile.camera_count:
                raise ValueError(f"{profile.display_name} has no camera {camera_index}")
        for value in np.unique(wavelengths).tolist():
            wavelength = Wavelength(value)
            mismatched = cameras[wavelengths == value] != profile.camera_for(wavelength)
            if np.any(mismatched):
                camera_index = int(cameras[wavelengths == value][np.argmax(mismatched)])
                raise ValueError(
                    f"{int(wavelength)} nm frames must come from camera {camera_index}"
                )
        phase_derived = WAVELENGTH_SOURCE_CODES["phase_derived"]
        if np.any(_wavelength_source_codes(data) == phase_derived) and profile is not RWD_PROFILE:
            raise ValueError("only RWD hardware may record phase-derived wavelengths")
        if not np.all(np.isfinite(np.asarray(data.frame_host_received_s, dtype=np.float64))):
            raise ValueError("per-frame host receipt time must be finite")
        if saturation.shape != (frame_count, expected_roi_count):
            raise ValueError("per-frame saturation ROI count does not match configuration")
        if not np.all(np.isfinite(saturation)) or np.any((saturation < 0) | (saturation > 1)):
            raise ValueError("per-frame saturation fractions must be finite and within [0, 1]")

    if isinstance(frames, np.ndarray):
        if frames.dtype != np.uint16 or frames.ndim != 3:
            raise TypeError("raw frames must be a uint16 [time, y, x] array")
        expected_shape = (config.camera.height_px, config.camera.width_px)
        if tuple(frames.shape[1:]) != expected_shape:
            raise ValueError(f"raw frame shape {frames.shape[1:]} does not match {expected_shape}")
        if frames.shape[0] != frame_count:
            raise ValueError("raw frame count does not match camera frame event count")
    elif isinstance(frames, FrameStream):
        expected_shape = (config.camera.height_px, config.camera.width_px)
        if frames.frame_shape != expected_shape:
            raise ValueError(
                f"raw frame stream shape {frames.frame_shape} does not match {expected_shape}"
            )
        if frames.count != frame_count:
            raise ValueError("raw frame count does not match camera frame event count")
    if config.camera.raw_capture != (frames is not None):
        raise ValueError("raw frame payload does not match camera.raw_capture setting")

    if calibration_image is not None:
        if calibration_image.dtype != np.uint16 or calibration_image.ndim != 2:
            raise TypeError("calibration image must be a uint16 [y, x] array")
        if tuple(calibration_image.shape) != (config.camera.height_px, config.camera.width_px):
            raise ValueError("calibration image shape does not match configured camera shape")

    enabled_wavelengths = {channel.wavelength_nm for channel in config.enabled_channels}
    for wavelength, image in (wavelength_images or {}).items():
        if wavelength not in enabled_wavelengths:
            raise ValueError(f"{int(wavelength)} nm reference image is not an enabled channel")
        if image.dtype != np.uint16 or image.ndim != 2:
            raise TypeError("wavelength reference images must be uint16 [y, x] arrays")
        if tuple(image.shape) != (config.camera.height_px, config.camera.width_px):
            raise ValueError(
                f"{int(wavelength)} nm reference image shape does not match configured camera"
            )

    values = np.asarray(data.frame_values)
    if len(values) != frame_count or (frame_count and values.shape[1:] != (expected_roi_count,)):
        raise ValueError("trace sample ROI count does not match configuration")
    for samples in data.traces.values():
        if samples and np.any(np.diff(trace_timestamps(samples)) <= 0):
            raise ValueError("trace timestamps must increase within each wavelength")


def _create_nwbfile(config: SessionConfig, roi: ROIConfig, data: AcquisitionData) -> NWBFile:
    roi_session_id = f"{config.session_id}__{roi.fiber_id}"
    nwbfile = NWBFile(
        session_description=config.session_description,
        identifier=roi_session_id,
        session_start_time=config.session_start_time,
        session_id=roi_session_id,
        experimenter=[config.experimenter],
        lab=config.lab,
        institution=config.institution,
        keywords=["fiber photometry", "multichannel", "NWB"]
        + (["simulated"] if _is_simulated(data) else []),
        data_collection=(
            (
                "SIMULATED: synthetic data from the DBF software simulator; no camera, "
                "controller, LEDs, or animal were involved. "
                if _is_simulated(data)
                else ""
            )
            + "Interleaved excitation with one explicit wavelength per camera exposure; "
            "camera imagery represents the proximal fiber-bundle face."
            + (
                " Recorded on RWD hardware driven directly by DBF: wavelength identity is "
                "phase-derived from camera identity and the trigger slot after each "
                "sequencer restart (events/camera_frames.wavelength_source)."
                if profile_for(config.source) is RWD_PROFILE
                else ""
            )
        ),
        subject=Subject(
            subject_id=roi.animal_id,
            # DBF does not collect age or sex; "U" is NWB's value for unknown sex.
            sex="U",
            description=(
                f"Animal assigned to {roi.fiber_id}; brain region: {roi.brain_region}; "
                f"sensor type: {roi.sensor_type}."
            ),
        ),
        source_script=("NWB file generated by driftless_photometry.storage.nwb.write_session_nwbs"),
        source_script_file_name="driftless_photometry/storage/nwb.py",
        was_generated_by=[["driftless-bundle-photometry", __version__]],
    )
    nwbfile.add_scratch(
        settings_json(config),
        name=NWB_SETTINGS_SCRATCH_NAME,
        description=(
            "Versioned complete application settings used for this recording, including "
            "all configured ROIs and display preferences."
        ),
    )
    if data.session_log:
        nwbfile.add_scratch(
            data.session_log,
            name="driftless_session_log",
            description=(
                "Human-readable session log: settings, ROIs, TTL inputs, and a timeline of "
                "system events, markers, notes, TTL events, stimulation, invalid spans, and "
                "dropped frames. The same text is the session_log.txt beside this file."
            ),
        )
    provenance = data.runtime_provenance or capture_runtime_provenance(
        adapter_name="not supplied",
        protocol_version="native_acquisition_v1",
    )
    nwbfile.add_scratch(
        json.dumps(provenance.to_document(), indent=2, sort_keys=True) + "\n",
        name=NWB_RUNTIME_PROVENANCE_SCRATCH_NAME,
        description=(
            "Runtime application, Python, operating-system, dependency, adapter, and "
            "protocol versions used to acquire or finalize this recording."
        ),
    )
    return nwbfile


def _add_photometry_metadata_and_traces(
    nwbfile: NWBFile,
    config: SessionConfig,
    data: AcquisitionData,
    roi_index: int,
    shared: _SessionColumns,
) -> None:
    roi = config.enabled_rois[roi_index]
    profile = profile_for(config.source)
    cameras = _add_photodetectors(nwbfile, config, simulated=_is_simulated(data))

    fiber_model = OpticalFiberModel(
        name="optical_fiber_model_not_supplied",
        manufacturer="not supplied",
        description=(
            "Populate model, numerical aperture, core diameter, and ferrule metadata "
            "before hardware use."
        ),
        numerical_aperture=float("nan"),
    )
    nwbfile.add_device_model(fiber_model)
    optical_fiber = OpticalFiber(
        name=f"optical_{roi.fiber_id}",
        description=f"Optical fiber corresponding to camera ROI {roi.fiber_id}.",
        model=fiber_model,
        fiber_insertion=FiberInsertion(name="fiber_insertion"),
    )
    nwbfile.add_device(optical_fiber)
    indicator = Indicator(
        name="indicator_01",
        label=roi.sensor_type,
        description="Sensor/indicator metadata supplied for this ROI and animal.",
    )

    excitation_sources: dict[Wavelength, ExcitationSource] = {}
    voltage_series: dict[Wavelength, CommandedVoltageSeries] = {}
    rwd = profile is RWD_PROFILE
    for channel in config.enabled_channels:
        wavelength = channel.wavelength_nm
        source_model = ExcitationSourceModel(
            name=f"led_{int(wavelength)}_model",
            manufacturer="RWD Life Science" if rwd else "not supplied",
            description=(
                f"RWD {profile.display_name} {int(wavelength)} nm excitation LED."
                if rwd
                else f"Excitation LED model for {int(wavelength)} nm; populate before hardware use."
            ),
            source_type="LED",
            excitation_mode="one-photon",
            wavelength_range_in_nm=[float(wavelength), float(wavelength)],
        )
        nwbfile.add_device_model(source_model)
        source = ExcitationSource(
            name=f"led_{int(wavelength)}",
            description=f"{int(wavelength)} nm excitation source.",
            model=source_model,
            exposure_time_in_s=config.camera.exposure_us * 1e-6,
        )
        nwbfile.add_device(source)
        excitation_sources[wavelength] = source
        timestamps = shared.timestamps[wavelength]
        if rwd:
            nwbfile.add_stimulus(
                TimeSeries(
                    name=f"led_{int(wavelength)}_commanded_power",
                    description=(
                        "Commanded RWD LED power ratio (0-100 %, OFRS's power setting) for "
                        "every observed exposure; not an optical-power measurement. An empty "
                        "series means the wavelength was configured but not observed."
                    ),
                    data=_series_data(shared.commands[wavelength], np.float32),
                    unit="percent",
                    timestamps=_series_data(timestamps, np.float64),
                )
            )
            continue
        command = CommandedVoltageSeries(
            name=f"led_{int(wavelength)}_commanded_voltage",
            description=(
                "Actual commanded analog intensity for every observed exposure; this is "
                "not an optical-power readback. An empty series means the wavelength was "
                "configured but not observed before an interrupted stop."
            ),
            data=_series_data(shared.commands[wavelength], np.float32),
            unit="volts",
            timestamps=_series_data(timestamps, np.float64),
        )
        nwbfile.add_stimulus(command)
        voltage_series[wavelength] = command

    table = FiberPhotometryTable(
        name="fiber_photometry_table",
        description="One row per physical fiber and excitation/emission path.",
    )
    table.add_column(
        name="camera_roi_id", description="Stable ID in processing/photometry/camera_rois."
    )
    table.add_column(
        name="signal_role",
        description="Role of the excitation path, such as isosbestic_control or green_signal.",
    )
    row_indices: dict[Wavelength, list[int]] = {}
    for row_index, channel in enumerate(config.enabled_channels):
        row: dict[str, object] = {
            "location": roi.brain_region,
            "excitation_wavelength_in_nm": float(channel.wavelength_nm),
            "emission_wavelength_in_nm": float(channel.emission_wavelength_nm),
            "indicator": indicator,
            "optical_fiber": optical_fiber,
            "excitation_source": excitation_sources[channel.wavelength_nm],
            "photodetector": cameras[profile.camera_for(channel.wavelength_nm)],
            "camera_roi_id": roi.fiber_id,
            "signal_role": str(channel.role),
            "notes": (
                f"Animal {roi.animal_id}; camera-space geometry is stored in the camera_rois table."
            ),
        }
        if not rwd:
            row["commanded_voltage_series"] = voltage_series[channel.wavelength_nm]
        table.add_row(**row)
        row_indices[channel.wavelength_nm] = [row_index]

    photometry_metadata = FiberPhotometry(
        name="FiberPhotometry",
        fiber_photometry_table=table,
        fiber_photometry_indicators=FiberPhotometryIndicators(indicators=[indicator]),
    )
    nwbfile.add_lab_meta_data(photometry_metadata)

    for channel in config.enabled_channels:
        samples = data.traces[channel.wavelength_nm]
        if samples:
            response_data = samples.roi_values(roi_index)[:, np.newaxis]
            timestamps = shared.timestamps[channel.wavelength_nm]
        else:
            # Configured but never observed (a recording stopped within its first
            # cycle): an empty series, like the wavelength's commanded series, so every
            # enabled wavelength has the same datasets in every file.
            response_data = np.empty((0, 1), dtype=np.float64)
            timestamps = np.empty(0, dtype=np.float64)
        region = table.create_region(
            name="fiber_photometry_table_region",
            region=row_indices[channel.wavelength_nm],
            description=(
                f"Rows for {int(channel.wavelength_nm)} nm, ordered identically to "
                "response columns."
            ),
        )
        response = FiberPhotometryResponseSeries(
            name=f"raw_fluorescence_{int(channel.wavelength_nm)}",
            description=(
                "Mean raw camera ADC counts within each circular ROI; no baseline "
                "correction or normalization. An empty series means the wavelength was "
                "configured but not observed."
            ),
            data=(
                H5DataIO(response_data, compression="gzip", compression_opts=1, shuffle=True)
                if len(response_data)
                else response_data
            ),
            unit="counts",
            timestamps=_series_data(timestamps, np.float64),
            fiber_photometry_table_region=region,
        )
        nwbfile.add_acquisition(response)


SIMULATOR_ADAPTER_NAME = "driftless_simulator"


def _is_simulated(data: AcquisitionData) -> bool:
    """Whether the frames came from DBF's simulator rather than a camera."""

    provenance = data.runtime_provenance
    return provenance is not None and provenance.adapter_name == SIMULATOR_ADAPTER_NAME


def _add_photodetectors(
    nwbfile: NWBFile, config: SessionConfig, *, simulated: bool = False
) -> dict[int, Photodetector]:
    profile = profile_for(config.source)
    if profile is RWD_PROFILE:
        names = _camera_device_names(config)
        gains = {camera: config.camera.gain_for(camera) for camera in names}
        # One shared model while both cameras use the same gain; otherwise one per camera,
        # since the model carries the gain.
        models: dict[int, PhotodetectorModel] = {}
        for camera in names:
            gain = gains[camera]
            shared = next((models[c] for c in models if gains[c] == gain), None)
            if shared is not None:
                models[camera] = shared
                continue
            suffix = "" if len(set(gains.values())) == 1 else f"_camera{camera}"
            models[camera] = PhotodetectorModel(
                name=f"alvium_1800_u_040m_photodetector_model{suffix}",
                manufacturer="Allied Vision",
                model_number="Alvium 1800 U-040m",
                description=(
                    "Monochrome CMOS camera (Sony IMX287) of an RWD photometry system, "
                    "triggered by the RWD controller and imaging the proximal fiber-bundle "
                    "face."
                ),
                detector_type="CMOS",
                wavelength_range_in_nm=[300.0, 1100.0],
                gain=gain,
                gain_unit="dB",
            )
            nwbfile.add_device_model(models[camera])
        cameras = {}
        for camera, name in names.items():
            model = models[camera]
            wavelengths = ", ".join(
                f"{int(w)} nm" for w in profile.wavelengths if profile.camera_for(w) == camera
            )
            cameras[camera] = Photodetector(
                name=name,
                description=(
                    f"RWD camera {camera} (DeviceUserID {camera}); the controller triggers it "
                    f"only for {wavelengths} exposures."
                ),
                serial_number="not supplied",
                model=model,
            )
            nwbfile.add_device(cameras[camera])
        return cameras
    # Every Custom recording so far comes from the simulator; naming the planned
    # Thorlabs camera there made synthetic files look like real CS505MU recordings.
    camera_model = PhotodetectorModel(
        name="cs505mu_photodetector_model",
        manufacturer="none (DBF software simulator)" if simulated else "Thorlabs",
        model_number="simulated camera" if simulated else "CS505MU",
        description=(
            "SIMULATED: no physical camera; frames were generated by the DBF simulator."
            if simulated
            else "Monochrome CMOS camera used to measure proximal fiber-face emission."
        ),
        detector_type="CMOS",
        wavelength_range_in_nm=[350.0, 1000.0],
        gain=config.camera.gain,
        gain_unit="camera gain setting",
    )
    nwbfile.add_device_model(camera_model)
    camera = Photodetector(
        name="cs505mu_camera",
        description="Camera detector shared by every fiber and excitation path.",
        serial_number=config.camera.serial_number or "not supplied",
        model=camera_model,
    )
    nwbfile.add_device(camera)
    return {1: camera}


def _add_rois_and_calibration(
    nwbfile: NWBFile,
    config: SessionConfig,
    calibration_image: NDArray[np.uint16] | None,
    wavelength_images: Mapping[Wavelength, NDArray[np.uint16]] | None,
    roi_index: int,
    calibration_camera: int = 1,
    mean_images: Mapping[Wavelength, MeanReferenceImage] | None = None,
) -> None:
    profile = profile_for(config.source)
    two_cameras = profile.camera_count > 1
    module = nwbfile.create_processing_module(
        name="photometry",
        description=(
            "Camera-space ROI geometry, calibration images, and future derived photometry data."
        ),
    )
    roi_table = DynamicTable(
        name="camera_rois",
        description="Authoritative circular ROIs in full-frame camera pixel coordinates [y, x].",
    )
    for name, description in (
        ("fiber_id", "Stable fiber identifier used by FiberPhotometryTable.camera_roi_id."),
        ("label", "User-facing ROI label."),
        ("center_x_px", "Circle center column in full-frame pixels."),
        ("center_y_px", "Circle center row in full-frame pixels."),
        ("radius_px", "Circle radius in pixels."),
    ):
        roi_table.add_column(
            name=name, description=description + (" On camera 1." if two_cameras else "")
        )
    if two_cameras:
        for name, description in (
            ("camera2_center_x_px", "Circle center column on camera 2 (560 nm), or NaN."),
            ("camera2_center_y_px", "Circle center row on camera 2 (560 nm), or NaN."),
            ("camera2_radius_px", "Circle radius on camera 2 (560 nm), or NaN."),
        ):
            roi_table.add_column(name=name, description=description)
    roi = config.enabled_rois[roi_index]
    row: dict[str, object] = {
        "fiber_id": roi.fiber_id,
        "label": roi.label,
        "center_x_px": roi.center_x_px,
        "center_y_px": roi.center_y_px,
        "radius_px": roi.radius_px,
    }
    if two_cameras:
        row["camera2_center_x_px"] = _or_nan(roi.camera2_center_x_px)
        row["camera2_center_y_px"] = _or_nan(roi.camera2_center_y_px)
        row["camera2_radius_px"] = _or_nan(roi.camera2_radius_px)
    roi_table.add_row(**row)
    module.add(roi_table)

    if calibration_image is not None:
        calibration_images = Images(
            name="calibration_images",
            description="Static images used to define and verify circular fiber ROIs.",
            images=[
                _grayscale_image(
                    name="reference_frame",
                    data=calibration_image,
                    description=(
                        "Unnormalized uint16 reference frame in [y, x] orientation"
                        + (f", from camera {calibration_camera}." if two_cameras else ".")
                    ),
                )
            ],
        )
        module.add(calibration_images)

    if wavelength_images:
        diagnostic_images: list[GrayscaleImage | RGBImage] = []
        for wavelength in sorted(wavelength_images, key=int):
            image = wavelength_images[wavelength]
            camera = profile.camera_for(wavelength)
            placed = rois_for_camera((roi,), camera)
            mean = (mean_images or {}).get(wavelength)
            if mean is not None:
                every_roi = rois_for_camera(config.enabled_rois, camera)
                diagnostic_images.extend(
                    (
                        _rgb_image(
                            name=f"roi_map_{int(wavelength)}nm",
                            data=render_annotated_rois(
                                mean.image,
                                every_roi,
                                bit_depth=config.camera.bit_depth,
                                labeled=True,
                            ),
                            description=(
                                f"Derived fixed-scale RGB view of the {int(wavelength)} nm "
                                "mean reference with every ROI on this camera outlined and "
                                "named, in ROI order."
                            ),
                        ),
                        _rgb_image(
                            name=f"roi_map_autocontrast_{int(wavelength)}nm",
                            data=render_annotated_rois(
                                mean.image,
                                every_roi,
                                bit_depth=config.camera.bit_depth,
                                levels=auto_contrast_levels(mean.image),
                                labeled=True,
                            ),
                            description=(
                                f"Derived auto-contrast RGB view of the {int(wavelength)} nm "
                                "mean reference (display stretch between its 0.5th and "
                                "99.9th percentile) with every ROI on this camera outlined "
                                "and named; "
                                f"the same image as the roi_map_{int(wavelength)}nm.png "
                                "beside this file."
                            ),
                        ),
                        _grayscale_image(
                            name=f"mean_reference_{int(wavelength)}nm",
                            data=mean.image,
                            description=mean.describe(int(wavelength)),
                        ),
                        _rgb_image(
                            name=f"mean_roi_overlay_{int(wavelength)}nm",
                            data=render_annotated_rois(
                                mean.image, placed, bit_depth=config.camera.bit_depth
                            ),
                            description=(
                                f"Derived fixed-scale RGB view of the {int(wavelength)} nm "
                                f"mean reference with ROI {roi.fiber_id} outlined."
                            ),
                        ),
                    )
                )
            diagnostic_images.extend(
                (
                    _grayscale_image(
                        name=f"raw_reference_{int(wavelength)}nm",
                        data=image,
                        description=(
                            f"Original unnormalized uint16 camera frame captured during a "
                            f"{int(wavelength)} nm exposure."
                        ),
                    ),
                    _rgb_image(
                        name=f"roi_overlay_{int(wavelength)}nm",
                        data=render_annotated_rois(
                            image,
                            placed,
                            bit_depth=config.camera.bit_depth,
                        ),
                        description=(
                            f"Derived fixed-scale RGB view of the {int(wavelength)} nm "
                            f"reference frame with ROI {roi.fiber_id} outlined."
                        ),
                    ),
                )
            )
        module.add(
            Images(
                name="wavelength_roi_images",
                description=(
                    "One original camera reference and one derived ROI-annotated view for "
                    "each excitation wavelength observed during this recording."
                ),
                images=diagnostic_images,
            )
        )


def _add_events(
    nwbfile: NWBFile,
    config: SessionConfig,
    data: AcquisitionData,
    roi_index: int,
    additional_system_events: tuple[str, ...],
    shared: _SessionColumns,
) -> None:
    intensity = _intensity(config)
    sources = _wavelength_source_codes(data)
    frames = _make_events_table(
        name="camera_frames",
        description="One event for every camera exposure received by the acquisition pipeline.",
        source_description="Camera and hardware-controller matcher.",
        columns=(
            ("camera_frame_id", "Raw camera frame identifier, counted per camera."),
            ("camera_index", "Camera that recorded the exposure (1, or 2 for RWD 560 nm)."),
            (
                "camera_timestamp_ns",
                "The camera's own hardware timestamp in nanoseconds, or -1 if none.",
            ),
            ("controller_sequence", _sequence_description(config)),
            ("wavelength_nm", "Explicit excitation wavelength active for this exposure."),
            ("wavelength_source", _WAVELENGTH_SOURCE_DESCRIPTION),
            ("controller_tick_us", _tick_description(config)),
            (intensity.column, intensity.description),
            ("host_received_s", "Host receipt time on the session-relative monotonic clock."),
            (
                "roi_saturation_fraction",
                "Fraction of pixels saturated inside the ROI represented by this file.",
            ),
            ("raw_saved", "Whether the original frame is embedded in camera_frames ImageSeries."),
            ("raw_image_index", "Index into camera_frames ImageSeries, or -1 when not saved."),
        ),
        values={
            "timestamp": data.frame_timestamps_s,
            "camera_frame_id": data.frame_ids,
            "camera_index": shared.camera_indices,
            "camera_timestamp_ns": data.frame_camera_timestamps_ns,
            "controller_sequence": data.frame_sequences,
            "wavelength_nm": shared.wavelengths,
            "wavelength_source": sources,
            "controller_tick_us": data.frame_ticks_us,
            intensity.column: shared.intensities,
            "host_received_s": data.frame_host_received_s,
            "roi_saturation_fraction": _saturation(data, len(config.enabled_rois))[
                :, roi_index
            ].astype(np.float64),
            "raw_saved": shared.raw_saved,
            "raw_image_index": data.frame_saved_indices,
        },
        ids=shared.ids,
    )
    nwbfile.add_events_table(frames)

    excitation = _make_events_table(
        name="excitation_events",
        description="One explicit excitation command record for every observed exposure.",
        source_description="Deterministic hardware controller exposure records.",
        columns=(
            ("controller_sequence", _sequence_description(config)),
            ("wavelength_nm", "Explicit excitation wavelength commanded for the exposure."),
            ("wavelength_source", _WAVELENGTH_SOURCE_DESCRIPTION),
            ("controller_tick_us", _tick_description(config)),
            (intensity.column, intensity.description),
        ),
        values={
            "timestamp": data.frame_timestamps_s,
            "controller_sequence": data.frame_sequences,
            "wavelength_nm": shared.wavelengths,
            "wavelength_source": sources,
            "controller_tick_us": data.frame_ticks_us,
            intensity.column: shared.intensities,
        },
        ids=shared.ids,
    )
    nwbfile.add_events_table(excitation)

    roi_edges = _edges_for_roi(config, data, config.enabled_rois[roi_index].fiber_id)
    if roi_edges:
        ttl = _make_events_table(
            name="ttl_edges",
            description="Observed rising and falling edges from up to four behavior TTL inputs.",
            source_description="Hardware controller digital inputs.",
            columns=(
                ("line", "Controller TTL input number, 1 through 4."),
                ("label", "Configured semantic label for the input."),
                ("edge", "Observed edge: rising or falling."),
                ("new_level", "Digital level immediately after the edge."),
                ("controller_tick_us", "Unwrapped raw controller tick in microseconds."),
                ("controller_sequence", "Controller event sequence number."),
            ),
            values={
                "timestamp": np.fromiter(
                    (e.timestamp_s for e in roi_edges), np.float64, len(roi_edges)
                ),
                "line": np.fromiter((e.line for e in roi_edges), np.int64, len(roi_edges)),
                "label": [e.label for e in roi_edges],
                "edge": [e.edge for e in roi_edges],
                "new_level": np.fromiter((e.new_level for e in roi_edges), bool, len(roi_edges)),
                "controller_tick_us": np.fromiter(
                    (e.controller_tick_us for e in roi_edges), np.int64, len(roi_edges)
                ),
                "controller_sequence": np.fromiter(
                    (e.sequence for e in roi_edges), np.int64, len(roi_edges)
                ),
            },
        )
        nwbfile.add_events_table(ttl)

    roi_marks = _marks_for_roi(config, data, config.enabled_rois[roi_index].fiber_id)
    if roi_marks:
        marks = _make_events_table(
            name="event_marks",
            description=(
                "Named experimental events: operator markers set with a key or button "
                "(host-timed through the latest camera frame), TTL pulses classified "
                "by width (timed at their rising edge), and output trains such as "
                "optogenetic stimulation (host-timed)."
            ),
            source_description="Driftless acquisition coordinator.",
            columns=(
                ("event_name", "Configured event name."),
                ("source", "key, button, ttl, or output (a train DBF drove)."),
                ("detail", "How the event was observed, such as the TTL pulse width."),
                ("fiber_id", "The ROI a note is about; empty for every ROI."),
            ),
            # EventsTable's own optional ``duration`` column holds each output train's
            # planned length in seconds, and 0 for instantaneous marks.
            values={
                "timestamp": np.array([m.timestamp_s for m in roi_marks], dtype=np.float64),
                "event_name": [m.name for m in roi_marks],
                "source": [m.source for m in roi_marks],
                "detail": [m.detail for m in roi_marks],
                "fiber_id": [m.fiber_id for m in roi_marks],
                "duration": np.array([m.duration_s for m in roi_marks], dtype=np.float64),
            },
        )
        nwbfile.add_events_table(marks)

    if data.dropped_frames:
        dropped = _make_events_table(
            name="dropped_frame_events",
            description="Detected gaps in the authoritative controller exposure sequence.",
            source_description="Driftless acquisition integrity checks.",
            columns=(
                ("expected_sequence", "First controller exposure sequence expected."),
                ("observed_sequence", "Next controller exposure sequence actually received."),
                ("missing_count", "Number of missing exposure records."),
                ("reason", "Machine-readable drop classification."),
            ),
            values={
                "timestamp": np.array(
                    [e.timestamp_s for e in data.dropped_frames], dtype=np.float64
                ),
                "expected_sequence": np.array(
                    [e.expected_sequence for e in data.dropped_frames], dtype=np.int64
                ),
                "observed_sequence": np.array(
                    [e.observed_sequence for e in data.dropped_frames], dtype=np.int64
                ),
                "missing_count": np.array(
                    [e.missing_count for e in data.dropped_frames], dtype=np.int64
                ),
                "reason": [e.reason for e in data.dropped_frames],
            },
        )
        nwbfile.add_events_table(dropped)

    system = _make_events_table(
        name="system_events",
        description=(
            "Acquisition lifecycle events. recording_started (0 s) and recording_stopped "
            "(the last frame) bound the recorded frames whatever ended the recording; a "
            "fault or interruption that ended it is its own event."
        ),
        source_description="Driftless acquisition coordinator.",
        columns=(
            ("event", "Lifecycle or machine-readable fault classification."),
            ("detail", "Human-readable detail; empty for ordinary lifecycle events."),
        ),
    )
    system.add_row(timestamp=0.0, event="recording_started", detail="")
    if data.frame_timestamps_s:
        system.add_row(
            timestamp=data.frame_timestamps_s[-1],
            event="recording_stopped",
            detail="",
        )
        for event in data.system_events:
            system.add_row(
                timestamp=event.timestamp_s,
                event=event.event,
                detail=event.detail,
            )
        for event in additional_system_events:
            system.add_row(
                timestamp=data.frame_timestamps_s[-1],
                event=event,
                detail="",
            )
    nwbfile.add_events_table(system)

    if data.invalid_times:
        invalid_times = TimeIntervals(
            name="invalid_times",
            description=(
                "Continuous session spans whose scientific validity is compromised; the "
                "reason and originating event are retained explicitly."
            ),
        )
        invalid_times.add_column(name="reason", description="Human-readable invalidity reason.")
        invalid_times.add_column(
            name="source_event",
            description="Machine-readable event or fault that created this invalid span.",
        )
        for interval in data.invalid_times:
            invalid_times.add_row(
                start_time=interval.start_time_s,
                stop_time=interval.stop_time_s,
                tags=(interval.source_event,),
                reason=interval.reason,
                source_event=interval.source_event,
            )
        nwbfile.add_time_intervals(invalid_times)


def _wavelength_controls(
    data: AcquisitionData, codes: Mapping[Wavelength, int]
) -> NDArray[np.uint8]:
    """Each frame's ImageSeries control value: its wavelength's code."""

    wavelengths = np.asarray(data.frame_wavelengths_nm)
    controls = np.zeros(len(wavelengths), dtype=np.uint8)
    for value in np.unique(wavelengths).tolist():
        controls[wavelengths == value] = codes[Wavelength(value)]
    return controls


def _add_raw_frames(
    nwbfile: NWBFile,
    config: SessionConfig,
    data: AcquisitionData,
    frames: NDArray[np.uint16] | FrameStream | None,
    shared: _SessionColumns,
) -> None:
    if frames is None:
        return
    profile = profile_for(config.source)
    controls = shared.controls
    devices = _camera_device_names(config)
    used_cameras = np.unique(np.asarray(data.frame_camera_indices)).tolist()
    device = nwbfile.devices[devices[used_cameras[0]]] if len(used_cameras) == 1 else None
    if isinstance(frames, FrameStream):
        frame_count = frames.count
        height, width = frames.frame_shape
        frame_payload = DataChunkIterator(
            data=frames.iter_frames(),
            maxshape=(frame_count, height, width),
            dtype=np.dtype(np.uint16),
            buffer_size=1,
        )
    else:
        frame_count = len(frames)
        height, width = frames.shape[1:]
        frame_payload = frames
    series = ImageSeries(
        name="camera_frames",
        description=(
            "Original unnormalized monochrome camera frames in [time, y, x] orientation. "
            "Control values encode excitation wavelength."
            + (
                " Frames from both cameras are interleaved in exposure order; "
                "events/camera_frames.camera_index names each frame's camera."
                if device is None
                else ""
            )
        ),
        data=H5DataIO(
            frame_payload,
            chunks=(1, height, width),
            compression="gzip",
            compression_opts=1,
            shuffle=True,
        ),
        unit="counts",
        format="raw",
        timestamps=_series_data(data.frame_timestamps_s, np.float64),
        control=controls,
        control_description=_control_descriptions(profile),
        num_samples=np.uint64(frame_count),
        device=device,
    )
    nwbfile.add_acquisition(series)


_VERIFY_BLOCK_ROWS = 1 << 18
"""Rows read back at a time when verifying: 2 MiB of a 64-bit column, whatever its length."""


def _verify_blocks(stored, expected, message: str, *, column: int | None = None) -> None:
    """Compare a stored dataset with ``expected`` a block of rows at a time.

    Verification must not hold a whole stored column: a day-long recording has millions
    of rows in every per-exposure column of every ROI file. ``expected`` is sliced the
    same way, so a narrow held column is widened only a block at a time. ``column``
    compares one column of a 2-D dataset. The caller checks the lengths match.
    """

    rows = len(expected)
    for start in range(0, rows, _VERIFY_BLOCK_ROWS):
        stop = min(start + _VERIFY_BLOCK_ROWS, rows)
        got = np.asarray(stored[start:stop] if column is None else stored[start:stop, column])
        if got.dtype.kind == "S":
            got = np.char.decode(got, "ascii")
        wanted = np.asarray(expected[start:stop])
        floats = got.dtype.kind in "fc" and wanted.dtype.kind in "fc"
        if got.shape != wanted.shape or not np.array_equal(got, wanted, equal_nan=floats):
            raise RuntimeError(message)


def _verify_columns(table, expected: Mapping[str, Iterable], name: str) -> None:
    """Compare every cell of each column, including absent/extra tables and rows.

    Columns are read back in blocks (``_verify_blocks``) rather than whole.
    """

    for column, values in expected.items():
        wanted = values if hasattr(values, "__getitem__") else list(values)
        if table is None:
            if len(wanted):
                raise RuntimeError(f"NWB round-trip {name} count mismatch")
            continue
        if len(table) != len(wanted):
            raise RuntimeError(f"NWB round-trip {name} count mismatch")
        if isinstance(wanted, (list, tuple)):
            wanted = np.asarray(wanted)
        _verify_blocks(table[column], wanted, f"NWB round-trip {name}.{column} mismatch")
    if table is not None and not expected and len(table):
        raise RuntimeError(f"NWB round-trip {name} count mismatch")


def _verify_rows(table, columns: tuple[str, ...], rows: Iterable[tuple], name: str) -> None:
    """Compare every cell, given expected rows; see ``_verify_columns``."""

    materialized = list(rows)
    if not materialized:
        if table is not None and len(table):
            raise RuntimeError(f"NWB round-trip {name} count mismatch")
        return
    _verify_columns(table, dict(zip(columns, zip(*materialized, strict=True), strict=True)), name)


def _round_trip_verify(
    path: Path,
    config: SessionConfig,
    data: AcquisitionData,
    frames: NDArray[np.uint16] | FrameStream | None,
    wavelength_images: Mapping[Wavelength, NDArray[np.uint16]] | None,
    roi_index: int,
    calibration_image: NDArray[np.uint16] | None = None,
    additional_system_events: tuple[str, ...] = (),
) -> None:
    with NWBHDF5IO(path, mode="r", load_namespaces=True) as io:
        nwbfile = io.read()
        roi = config.enabled_rois[roi_index]
        if nwbfile.session_start_time != config.session_start_time:
            raise RuntimeError("NWB round-trip session start time mismatch")
        if nwbfile.session_id != f"{config.session_id}__{roi.fiber_id}":
            raise RuntimeError("NWB round-trip ROI session identity mismatch")
        if nwbfile.subject is None or nwbfile.subject.subject_id != roi.animal_id:
            raise RuntimeError("NWB round-trip subject identity mismatch")
        if NWB_SETTINGS_SCRATCH_NAME not in nwbfile.scratch:
            raise RuntimeError("NWB round-trip settings snapshot is missing")
        stored_settings = json.loads(str(nwbfile.get_scratch(NWB_SETTINGS_SCRATCH_NAME)))
        expected_settings = json.loads(settings_json(config))
        if (
            stored_settings.get("format") != expected_settings["format"]
            or stored_settings.get("settings") != expected_settings["settings"]
        ):
            raise RuntimeError("NWB round-trip settings snapshot mismatch")
        if NWB_RUNTIME_PROVENANCE_SCRATCH_NAME not in nwbfile.scratch:
            raise RuntimeError("NWB round-trip runtime provenance is missing")
        expected_provenance = data.runtime_provenance or capture_runtime_provenance(
            adapter_name="not supplied",
            protocol_version="native_acquisition_v1",
        )
        stored_provenance = json.loads(
            str(nwbfile.get_scratch(NWB_RUNTIME_PROVENANCE_SCRATCH_NAME))
        )
        if stored_provenance != expected_provenance.to_document():
            raise RuntimeError("NWB round-trip runtime provenance mismatch")
        frame_events = nwbfile.events["camera_frames"]
        if len(frame_events) != len(data.frame_ids):
            raise RuntimeError("NWB round-trip camera event count mismatch")
        excitation_events = nwbfile.events["excitation_events"]
        if len(excitation_events) != len(data.frame_ids):
            raise RuntimeError("NWB round-trip excitation event count mismatch")
        intensity = _intensity(config)
        # The held columns, unwidened: each block is compared by value.
        exact_columns = {
            "camera_frame_id": np.asarray(data.frame_ids),
            "camera_index": np.asarray(data.frame_camera_indices),
            "camera_timestamp_ns": np.asarray(data.frame_camera_timestamps_ns),
            "controller_sequence": np.asarray(data.frame_sequences),
            "wavelength_nm": np.asarray(data.frame_wavelengths_nm),
            "wavelength_source": _wavelength_source_codes(data),
            "controller_tick_us": np.asarray(data.frame_ticks_us),
            "timestamp": np.asarray(data.frame_timestamps_s),
            intensity.column: intensity.stored(data),
            "host_received_s": np.asarray(data.frame_host_received_s),
            "roi_saturation_fraction": _saturation(data, len(config.enabled_rois))[:, roi_index],
        }
        _verify_columns(frame_events, exact_columns, "camera_frames")
        saved_indices = np.asarray(data.frame_saved_indices)
        _verify_columns(
            frame_events,
            {"raw_saved": saved_indices >= 0, "raw_image_index": saved_indices},
            "camera_frames",
        )
        _verify_columns(
            excitation_events,
            {
                column: exact_columns[column]
                for column in (
                    "timestamp",
                    "controller_sequence",
                    "wavelength_nm",
                    "wavelength_source",
                    "controller_tick_us",
                    intensity.column,
                )
            },
            "excitation_events",
        )
        _verify_rows(
            nwbfile.events.get("ttl_edges"),
            (
                "timestamp",
                "line",
                "label",
                "edge",
                "new_level",
                "controller_tick_us",
                "controller_sequence",
            ),
            (
                (
                    e.timestamp_s,
                    e.line,
                    e.label,
                    e.edge,
                    e.new_level,
                    e.controller_tick_us,
                    e.sequence,
                )
                for e in _edges_for_roi(config, data, roi.fiber_id)
            ),
            "ttl_edges",
        )
        _verify_rows(
            nwbfile.events.get("event_marks"),
            ("timestamp", "event_name", "source", "detail", "fiber_id", "duration"),
            (
                (m.timestamp_s, m.name, m.source, m.detail, m.fiber_id, m.duration_s)
                for m in _marks_for_roi(config, data, roi.fiber_id)
            ),
            "event_marks",
        )
        _verify_rows(
            nwbfile.events.get("dropped_frame_events"),
            ("timestamp", "expected_sequence", "observed_sequence", "missing_count", "reason"),
            (
                (e.timestamp_s, e.expected_sequence, e.observed_sequence, e.missing_count, e.reason)
                for e in data.dropped_frames
            ),
            "dropped_frame_events",
        )
        _verify_rows(
            nwbfile.intervals.get("invalid_times"),
            ("start_time", "stop_time", "reason", "source_event"),
            ((e.start_time_s, e.stop_time_s, e.reason, e.source_event) for e in data.invalid_times),
            "invalid_times",
        )
        system_rows = [
            (0.0, "recording_started", ""),
            (data.frame_timestamps_s[-1], "recording_stopped", ""),
        ]
        system_rows.extend((e.timestamp_s, e.event, e.detail) for e in data.system_events)
        # A normal acquisition may have promoted some ROI files before interruption.
        # Those files predate recovery and legitimately have no recovery marker.
        original_complete = additional_system_events == ("spool_recovered_complete",) and len(
            nwbfile.events["system_events"]
        ) == len(system_rows)
        if not original_complete:
            system_rows.extend(
                (data.frame_timestamps_s[-1], e, "") for e in additional_system_events
            )
        _verify_rows(
            nwbfile.events.get("system_events"),
            ("timestamp", "event", "detail"),
            system_rows,
            "system_events",
        )
        roi_table = nwbfile.processing["photometry"]["camera_rois"]
        roi_columns = ("fiber_id", "label", "center_x_px", "center_y_px", "radius_px")
        if profile_for(config.source).camera_count > 1:
            roi_columns += ("camera2_center_x_px", "camera2_center_y_px", "camera2_radius_px")
        _verify_rows(
            roi_table,
            roi_columns,
            [
                tuple(
                    _or_nan(getattr(roi, c)) if c.startswith("camera2_") else getattr(roi, c)
                    for c in roi_columns
                )
            ],
            "camera_rois",
        )
        if calibration_image is not None:
            stored_reference = (
                nwbfile.processing["photometry"]["calibration_images"]
                .images["reference_frame"]
                .data
            )
            if not np.array_equal(stored_reference, calibration_image):
                raise RuntimeError("NWB round-trip calibration image mismatch")
        if wavelength_images:
            stored_images = nwbfile.processing["photometry"]["wavelength_roi_images"].images
            for wavelength, expected in wavelength_images.items():
                raw_name = f"raw_reference_{int(wavelength)}nm"
                overlay_name = f"roi_overlay_{int(wavelength)}nm"
                if not np.array_equal(stored_images[raw_name].data, expected):
                    raise RuntimeError(f"NWB round-trip reference mismatch for {raw_name}")
                overlay = render_annotated_rois(
                    expected,
                    rois_for_camera((roi,), profile_for(config.source).camera_for(wavelength)),
                    bit_depth=config.camera.bit_depth,
                )
                if not np.array_equal(stored_images[overlay_name].data, overlay):
                    raise RuntimeError(f"NWB round-trip overlay mismatch for {overlay_name}")
                mean = data.mean_reference_images.get(wavelength)
                mean_name = f"mean_reference_{int(wavelength)}nm"
                if mean is not None and not np.array_equal(
                    stored_images[mean_name].data, mean.image
                ):
                    raise RuntimeError(f"NWB round-trip mean reference mismatch for {mean_name}")
        if frames is not None:
            stored = nwbfile.acquisition["camera_frames"].data
            if isinstance(frames, FrameStream):
                expected_shape = (frames.count, *frames.frame_shape)
                expected_frames = frames.iter_frames()
            else:
                expected_shape = frames.shape
                expected_frames = iter(frames)
            if tuple(stored.shape) != tuple(expected_shape):
                raise RuntimeError("NWB round-trip raw frame shape mismatch")
            if stored.dtype != np.uint16:
                raise RuntimeError("NWB round-trip raw frame dtype mismatch")
            count = 0
            for count, expected in enumerate(expected_frames, 1):
                if count > len(stored) or not np.array_equal(stored[count - 1], expected):
                    raise RuntimeError("NWB round-trip raw frame values mismatch")
            if count != len(stored):
                raise RuntimeError("NWB round-trip raw frame count mismatch")
            series = nwbfile.acquisition["camera_frames"]
            frame_timestamps = np.asarray(data.frame_timestamps_s)
            if len(series.timestamps) != len(frame_timestamps):
                raise RuntimeError("NWB round-trip raw frame timestamps mismatch")
            _verify_blocks(
                series.timestamps,
                frame_timestamps,
                "NWB round-trip raw frame timestamps mismatch",
            )
            expected_controls = _wavelength_controls(
                data, _control_codes(profile_for(config.source))
            )
            if len(series.control) != len(expected_controls):
                raise RuntimeError("NWB round-trip raw frame wavelength control mismatch")
            _verify_blocks(
                series.control,
                expected_controls,
                "NWB round-trip raw frame wavelength control mismatch",
            )
        table = nwbfile.lab_meta_data["FiberPhotometry"].fiber_photometry_table
        expected_rows = len(config.enabled_channels)
        if len(table) != expected_rows:
            raise RuntimeError("NWB round-trip FiberPhotometryTable row count mismatch")
        for channel in config.enabled_channels:
            name = f"raw_fluorescence_{int(channel.wavelength_nm)}"
            expected_samples = len(data.traces[channel.wavelength_nm])
            if name not in nwbfile.acquisition:
                raise RuntimeError(f"NWB round-trip response series {name} is missing")
            if nwbfile.acquisition[name].data.shape != (expected_samples, 1):
                raise RuntimeError(f"NWB round-trip trace shape mismatch for {name}")
            if expected_samples:
                samples = data.traces[channel.wavelength_nm]
                response = nwbfile.acquisition[name]
                if len(response.timestamps) != expected_samples:
                    raise RuntimeError(f"NWB round-trip trace timestamps mismatch for {name}")
                _verify_blocks(
                    response.timestamps,
                    trace_timestamps(samples),
                    f"NWB round-trip trace timestamps mismatch for {name}",
                )
                _verify_blocks(
                    response.data,
                    samples.roi_values(roi_index),
                    f"NWB round-trip trace values mismatch for {name}",
                    column=0,
                )
            suffix = "commanded_power" if intensity.unit == "percent" else "commanded_voltage"
            command_name = f"led_{int(channel.wavelength_nm)}_{suffix}"
            selected = _frames_of(data, channel.wavelength_nm)
            if np.any(selected):
                stored_commands = nwbfile.stimulus[command_name]
                expected_commands = intensity.stored(data)[selected].astype(np.float32)
                if len(stored_commands.data) != len(expected_commands):
                    raise RuntimeError(f"NWB round-trip intensity mismatch for {command_name}")
                _verify_blocks(
                    stored_commands.data,
                    expected_commands,
                    f"NWB round-trip intensity mismatch for {command_name}",
                )
                expected_times = np.asarray(data.frame_timestamps_s, dtype=np.float64)[selected]
                if len(stored_commands.timestamps) != len(expected_times):
                    raise RuntimeError(
                        f"NWB round-trip intensity timestamps mismatch for {command_name}"
                    )
                _verify_blocks(
                    stored_commands.timestamps,
                    expected_times,
                    f"NWB round-trip intensity timestamps mismatch for {command_name}",
                )


def _or_nan(value: float | None) -> float:
    return float("nan") if value is None else float(value)


REGION_FILENAME_MAX_CHARS = 48
"""Brain regions are free text; their part of a filename is capped so the path stays
well within Windows' 260-character limit. The full region is in the file."""


def _region_filename(region: str, fallback: str = "region") -> str:
    """The filename part for free text: filename-safe, single underscores, capped."""

    safe = "".join(
        character if character.isalnum() or character in "-." else "_" for character in region
    )
    safe = "_".join(part for part in safe.split("_") if part)[:REGION_FILENAME_MAX_CHARS]
    return safe.strip("._-") or fallback


def _roi_name_parts(roi: ROIConfig) -> tuple[str, str, str]:
    return (
        animal_name(roi),
        _region_filename(roi.brain_region),
        _region_filename(roi.label, "ROI"),
    )


def _roi_output_paths(config: SessionConfig, roi: ROIConfig) -> tuple[Path, Path]:
    """``<animal folder>/<animal>_<region>_<label>_<date>_<time>.nwb`` and its partial.

    ROIs of one recording that share animal, region, and label also carry their fiber ID,
    so every ROI keeps its own file.
    """

    output_directory = animal_folder(config, roi)
    parts = _roi_name_parts(roi)
    # Compare without letter case: Windows and macOS treat "DMS" and "dms" as one file.
    folded = tuple(part.casefold() for part in parts)
    shared = (
        sum(
            tuple(part.casefold() for part in _roi_name_parts(other)) == folded
            for other in config.enabled_rois
        )
        > 1
    )
    stem = "_".join(
        (*parts, *((_safe_filename(roi.fiber_id),) if shared else ()), session_stamp(config))
    )
    return (
        output_directory / f"{stem}.nwb",
        output_directory / f"{stem}.partial.nwb",
    )


FILE_NAME_MAX_CHARS = 255
"""The longest file or folder name Windows, macOS, and common Linux file systems take."""

WINDOWS_PATH_MAX_CHARS = 259
"""Windows' classic MAX_PATH (260) less the terminating NUL. HDF5 and many tools still
use the classic API, so DBF keeps every output path within it."""


def check_output_paths(config: SessionConfig, *, windows: bool | None = None) -> None:
    """Refuse, before a recording starts, ROI file names that could not be written.

    Checks that no two ROIs share a file, that no name is longer than a file system
    takes, that on Windows (``windows`` defaults to this computer) no path passes
    MAX_PATH, and that no file already exists. The same checks at the end of a recording
    would come too late: the data would have to be recovered by hand.
    """

    if windows is None:
        windows = os.name == "nt"
    paths = [_roi_output_paths(config, roi) for roi in config.enabled_rois]
    _require_distinct_paths(paths)
    for path in (path for pair in paths for path in pair):
        long_names = [part for part in path.parts if len(part) > FILE_NAME_MAX_CHARS]
        if long_names:
            raise ValueError(
                f"an output file or folder name would be {len(long_names[0])} characters, "
                f"over the {FILE_NAME_MAX_CHARS}-character limit; shorten the animal ID, "
                f"brain region, or ROI label: {long_names[0]}"
            )
        if windows and len(str(path)) > WINDOWS_PATH_MAX_CHARS:
            raise ValueError(
                f"an output path would be {len(str(path))} characters, over Windows' "
                f"{WINDOWS_PATH_MAX_CHARS}-character limit; choose a shorter output folder "
                f"or shorten the animal ID, brain region, or ROI label: {path}"
            )
        if path.exists():
            raise FileExistsError(f"ROI output already exists: {path}")


def _require_distinct_paths(paths: list[tuple[Path, Path]]) -> None:
    """Refuse a file set in which two ROIs would write the same file.

    On a case-insensitive volume one ROI's partial would overwrite another's, and the
    survivor would be promoted under the wrong ROI's name.
    """

    seen: dict[str, Path] = {}
    for path in (path for pair in paths for path in pair):
        first = seen.setdefault(str(path).casefold(), path)
        if first is not path:
            raise ValueError(f"two ROIs would write the same NWB file: {first} and {path}")


RAW_FRAMES_NAME = "camera_frames"


def _expected_inspector_message(
    message: InspectorMessage, empty_series: frozenset[str] = frozenset()
) -> bool:
    """Whether a critical Inspector message is a known property of DBF's raw frames.

    ``camera_frames`` is ``[time, y, x]``; a short recording has fewer frames than the
    image has rows, which the orientation check reads as a transposed array. Only that
    object is excused, with ``empty_series`` (an empty ``[0, 1]`` series has no
    orientation to get wrong): an orientation message anywhere else refuses the file.
    """

    return message.check_function_name == "check_data_orientation" and (
        message.object_name == RAW_FRAMES_NAME or message.object_name in empty_series
    )


def _write_roi_partial_nwb(
    config: SessionConfig,
    data: AcquisitionData,
    roi_index: int,
    *,
    frames: NDArray[np.uint16] | FrameStream | None = None,
    calibration_image: NDArray[np.uint16] | None = None,
    wavelength_images: Mapping[Wavelength, NDArray[np.uint16]] | None = None,
    additional_system_events: tuple[str, ...] = (),
    on_progress: Callable[[FinalizationProgress], None] | None = None,
    completed_roi_files: int = 0,
    shared: _SessionColumns | None = None,
) -> NWBWriteReport:
    """Write and validate one ROI's partial NWB without promoting it.

    ``shared`` is the session's per-exposure arrays, built once for every ROI file.
    """

    roi = config.enabled_rois[roi_index]
    final_path, partial_path = _roi_output_paths(config, roi)
    final_path.parent.mkdir(parents=True, exist_ok=True)
    if on_progress is not None:
        on_progress(
            FinalizationProgress(
                stage=FinalizationStage.WRITING,
                completed_roi_files=completed_roi_files,
                total_roi_files=len(config.enabled_rois),
                fiber_id=roi.fiber_id,
            )
        )

    if shared is None:
        shared = _SessionColumns.of(config, data, raw=frames is not None)
    nwbfile = _create_nwbfile(config, roi, data)
    _add_photometry_metadata_and_traces(nwbfile, config, data, roi_index, shared)
    _add_rois_and_calibration(
        nwbfile,
        config,
        calibration_image,
        wavelength_images,
        roi_index,
        calibration_camera=data.frame_camera_indices[0] if data.frame_camera_indices else 1,
        mean_images=data.mean_reference_images,
    )
    _add_events(nwbfile, config, data, roi_index, additional_system_events, shared)
    _add_raw_frames(nwbfile, config, data, frames, shared)

    with NWBHDF5IO(partial_path, mode="w") as io:
        io.write(nwbfile, cache_spec=True)

    if on_progress is not None:
        on_progress(
            FinalizationProgress(
                stage=FinalizationStage.VALIDATING,
                completed_roi_files=completed_roi_files,
                total_roi_files=len(config.enabled_rois),
                fiber_id=roi.fiber_id,
            )
        )
    return _validate_roi_nwb(
        partial_path,
        final_path,
        config,
        data,
        frames,
        wavelength_images,
        roi_index,
        calibration_image,
        additional_system_events,
    )


def _validate_roi_nwb(
    candidate_path: Path,
    final_path: Path,
    config: SessionConfig,
    data: AcquisitionData,
    frames: NDArray[np.uint16] | FrameStream | None,
    wavelength_images: Mapping[Wavelength, NDArray[np.uint16]] | None,
    roi_index: int,
    calibration_image: NDArray[np.uint16] | None = None,
    additional_system_events: tuple[str, ...] = (),
) -> NWBWriteReport:
    """Run the complete validation and exact round-trip gate on one candidate."""

    validation_errors = tuple(str(error) for error in validate(path=candidate_path))
    if validation_errors:
        raise RuntimeError("PyNWB validation failed: " + "; ".join(validation_errors))

    empty_series = frozenset(
        f"raw_fluorescence_{int(channel.wavelength_nm)}"
        for channel in config.enabled_channels
        if not data.traces[channel.wavelength_nm]
    )
    inspector_messages = tuple(
        str(message)
        for message in inspect_nwbfile(
            candidate_path,
            skip_validate=True,
            importance_threshold=Importance.CRITICAL,
            # DBF does not collect animal age (operator decision, 2026-11-11), and a
            # placeholder would be false data. DANDI requires an age, so it must be
            # added to the Subject before upload there.
            # Invalid-time spans may all start at one instant (two malformed controller
            # frames read together); that check, meant for placeholder start times,
            # made such a recording impossible to save or recover.
            ignore=[
                "check_subject_age",
                "check_time_intervals_start_time_not_constant",
            ],
        )
        if message is not None and not _expected_inspector_message(message, empty_series)
    )
    if inspector_messages:
        raise RuntimeError("NWB Inspector found critical issues: " + "; ".join(inspector_messages))

    _round_trip_verify(
        candidate_path,
        config,
        data,
        frames,
        wavelength_images,
        roi_index,
        calibration_image,
        additional_system_events,
    )
    trace_sample_count = sum(len(samples) for samples in data.traces.values())
    return NWBWriteReport(
        path=final_path,
        pynwb_validation_errors=validation_errors,
        inspector_messages=inspector_messages,
        frame_count=len(data.frame_ids),
        trace_sample_count=trace_sample_count,
        ttl_edge_count=len(_edges_for_roi(config, data, config.enabled_rois[roi_index].fiber_id)),
    )


def _durable_promote(partial_path: Path, final_path: Path) -> None:
    """Promote a validated partial file so that it survives a power loss.

    Callers delete the recovery spool right after promotion, so the file's data must
    be on disk first: closing an HDF5 file does not flush the OS cache, and a journaled
    rename can outlive file data that was still cached. Sync the file, rename it, then
    sync its folder (POSIX; Windows cannot open a folder for syncing, and NTFS journals
    the rename itself).

    The rename never overwrites: a file that appears under the final name, even in the
    instant after the caller checked, raises ``FileExistsError`` and both files stay.
    """

    with partial_path.open("r+b") as stream:
        os.fsync(stream.fileno())
    _rename_without_replacing(partial_path, final_path)
    if os.name != "nt":
        folder = os.open(final_path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def _rename_without_replacing(source: Path, target: Path) -> None:
    """Rename ``source`` to ``target``, failing with FileExistsError if ``target`` exists.

    ``os.replace`` would overwrite. Windows' rename refuses an existing target; on POSIX
    a hard link is made first (refused atomically if the name is taken), then the old
    name removed. A file system without hard links (exFAT, some network shares) falls
    back to a check just before the replace.
    """

    if os.name == "nt":
        os.rename(source, target)
        return
    try:
        os.link(source, target)
    except FileExistsError:
        raise
    except OSError:
        if target.exists():
            raise FileExistsError(errno.EEXIST, "file exists", str(target)) from None
        os.replace(source, target)
        return
    os.unlink(source)


def write_session_nwbs(
    config: SessionConfig,
    data: AcquisitionData,
    *,
    frames: NDArray[np.uint16] | FrameStream | None = None,
    calibration_image: NDArray[np.uint16] | None = None,
    wavelength_images: Mapping[Wavelength, NDArray[np.uint16]] | None = None,
    additional_system_events: tuple[str, ...] = (),
    on_progress: Callable[[FinalizationProgress], None] | None = None,
) -> tuple[NWBWriteReport, ...]:
    """Write one self-contained, validated NWB file per enabled ROI and animal."""

    _validate_inputs(config, data, frames, calibration_image, wavelength_images)
    output_directory = config.output_directory.expanduser().resolve()
    output_directory.mkdir(parents=True, exist_ok=True)
    paths = [_roi_output_paths(config, roi) for roi in config.enabled_rois]
    _require_distinct_paths(paths)
    collisions = [path for pair in paths for path in pair if path.exists()]
    if collisions:
        rendered = ", ".join(str(path) for path in collisions)
        raise FileExistsError(f"ROI output already exists: {rendered}")

    if on_progress is not None:
        on_progress(
            FinalizationProgress(
                stage=FinalizationStage.PREPARING,
                completed_roi_files=0,
                total_roi_files=len(config.enabled_rois),
            )
        )
    reports = []
    shared = _SessionColumns.of(config, data, raw=frames is not None)
    for roi_index in range(len(config.enabled_rois)):
        reports.append(
            _write_roi_partial_nwb(
                config,
                data,
                roi_index,
                frames=frames,
                calibration_image=calibration_image,
                wavelength_images=wavelength_images,
                additional_system_events=additional_system_events,
                on_progress=on_progress,
                completed_roi_files=roi_index,
                shared=shared,
            )
        )
    if on_progress is not None:
        on_progress(
            FinalizationProgress(
                stage=FinalizationStage.PROMOTING,
                completed_roi_files=0,
                total_roi_files=len(config.enabled_rois),
            )
        )
    for report, (_, partial_path) in zip(reports, paths, strict=True):
        try:
            _durable_promote(partial_path, report.path)
        except FileExistsError:
            # Appeared while the set was written and checked. The validated partial stays
            # for recovery to resume; the other file is never overwritten.
            raise FileExistsError(
                f"ROI output appeared while saving: {report.path}; the validated file is "
                f"kept as {partial_path}"
            ) from None
    if on_progress is not None:
        on_progress(
            FinalizationProgress(
                stage=FinalizationStage.COMPLETE,
                completed_roi_files=len(config.enabled_rois),
                total_roi_files=len(config.enabled_rois),
            )
        )
    return tuple(reports)


def recover_or_resume_session_nwbs(
    config: SessionConfig,
    data: AcquisitionData,
    *,
    frames: NDArray[np.uint16] | FrameStream | None = None,
    calibration_image: NDArray[np.uint16] | None = None,
    wavelength_images: Mapping[Wavelength, NDArray[np.uint16]] | None = None,
    additional_system_events: tuple[str, ...] = (),
    on_progress: Callable[[FinalizationProgress], None] | None = None,
) -> tuple[tuple[NWBWriteReport, ...], bool]:
    """Validate/reuse prior candidates and finish an interrupted file-set promotion."""

    _validate_inputs(config, data, frames, calibration_image, wavelength_images)
    output_directory = config.output_directory.expanduser().resolve()
    output_directory.mkdir(parents=True, exist_ok=True)
    paths = [_roi_output_paths(config, roi) for roi in config.enabled_rois]
    _require_distinct_paths(paths)
    if on_progress is not None:
        on_progress(
            FinalizationProgress(
                stage=FinalizationStage.PREPARING,
                completed_roi_files=0,
                total_roi_files=len(paths),
            )
        )
    reports: list[NWBWriteReport] = []
    reused_existing = False
    shared: _SessionColumns | None = None

    def write(roi_index: int) -> NWBWriteReport:
        nonlocal shared
        if shared is None:
            shared = _SessionColumns.of(config, data, raw=frames is not None)
        return _write_roi_partial_nwb(
            config,
            data,
            roi_index,
            frames=frames,
            calibration_image=calibration_image,
            wavelength_images=wavelength_images,
            additional_system_events=additional_system_events,
            on_progress=on_progress,
            completed_roi_files=roi_index,
            shared=shared,
        )

    for roi_index, (final_path, partial_path) in enumerate(paths):
        if final_path.exists() and partial_path.exists():
            raise FileExistsError(
                f"both canonical and partial ROI outputs exist: {final_path}, {partial_path}"
            )
        candidate = final_path if final_path.exists() else partial_path
        if candidate.exists():
            reused_existing = True
            if on_progress is not None:
                on_progress(
                    FinalizationProgress(
                        stage=FinalizationStage.VALIDATING,
                        completed_roi_files=roi_index,
                        total_roi_files=len(paths),
                        fiber_id=config.enabled_rois[roi_index].fiber_id,
                    )
                )
            try:
                report = _validate_roi_nwb(
                    candidate,
                    final_path,
                    config,
                    data,
                    frames,
                    wavelength_images,
                    roi_index,
                    calibration_image,
                    additional_system_events,
                )
            except Exception:
                if candidate == final_path:
                    raise
                candidate.unlink()
                report = write(roi_index)
        else:
            report = write(roi_index)
        reports.append(report)
    if on_progress is not None:
        on_progress(
            FinalizationProgress(
                stage=FinalizationStage.PROMOTING,
                completed_roi_files=sum(final.exists() for final, _partial in paths),
                total_roi_files=len(paths),
            )
        )
    for report, (final_path, partial_path) in zip(reports, paths, strict=True):
        if not final_path.exists():
            _durable_promote(partial_path, report.path)
    if on_progress is not None:
        on_progress(
            FinalizationProgress(
                stage=FinalizationStage.COMPLETE,
                completed_roi_files=len(paths),
                total_roi_files=len(paths),
            )
        )
    return tuple(reports), reused_existing


def write_session_nwb(
    config: SessionConfig,
    data: AcquisitionData,
    *,
    frames: NDArray[np.uint16] | FrameStream | None = None,
    calibration_image: NDArray[np.uint16] | None = None,
    wavelength_images: Mapping[Wavelength, NDArray[np.uint16]] | None = None,
    additional_system_events: tuple[str, ...] = (),
) -> NWBWriteReport:
    """Compatibility helper for callers that configure exactly one ROI."""

    if len(config.enabled_rois) != 1:
        raise ValueError("write_session_nwb requires exactly one ROI; use write_session_nwbs")
    return write_session_nwbs(
        config,
        data,
        frames=frames,
        calibration_image=calibration_image,
        wavelength_images=wavelength_images,
        additional_system_events=additional_system_events,
    )[0]


def _marks_for_roi(config: SessionConfig, data: AcquisitionData, fiber_id: str) -> list:
    """Event marks for one ROI's file: not other ROIs' notes or other ROIs' TTL inputs."""

    lines = config.ttl_lines_for(fiber_id)
    return sorted(
        (
            mark
            for mark in data.event_marks
            if mark.applies_to(fiber_id) and (not mark.ttl_line or mark.ttl_line in lines)
        ),
        key=lambda mark: mark.timestamp_s,
    )


def _edges_for_roi(config: SessionConfig, data: AcquisitionData, fiber_id: str) -> list:
    """TTL edges on the inputs assigned to ``fiber_id`` (every input unless assigned)."""

    lines = config.ttl_lines_for(fiber_id)
    return [edge for edge in data.ttl_edges if edge.line in lines]
