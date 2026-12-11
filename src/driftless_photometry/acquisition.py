"""Headless acquisition coordinator shared by CLI and GUI."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from driftless_photometry.config import ChannelConfig, SessionConfig, Wavelength, profile_for
from driftless_photometry.diagnostics import AcquisitionDiagnostics, FinalizationProgress
from driftless_photometry.domain import (
    NOTE_MAX_CHARACTERS,
    EventMark,
    ExposureRecord,
    InvalidTimeInterval,
    SystemEvent,
    TraceSample,
    TTLEdge,
)
from driftless_photometry.events import DffThresholdWatcher, TTLPulseClassifier
from driftless_photometry.faults import AcquisitionFault, AcquisitionFaultCode
from driftless_photometry.hardware import ExcitationCycle, RigSource, StartCondition
from driftless_photometry.provenance import capture_runtime_provenance
from driftless_photometry.roi import extract_circular_rois, rois_for_camera
from driftless_photometry.state import AcquisitionState, AcquisitionStateMachine
from driftless_photometry.storage import (
    NWBWriteReport,
    SessionSpool,
    SpoolBackpressureError,
    SpoolError,
    StorageCapacity,
    check_output_paths,
    check_storage_capacity,
    load_session_spool,
    write_session_nwbs,
)
from driftless_photometry.storage.session_folder import (
    session_log_text,
    write_session_artifacts,
)


@dataclass(frozen=True, slots=True)
class AcquisitionProgress:
    frame_count: int
    sample: TraceSample
    image: np.ndarray
    diagnostics: AcquisitionDiagnostics | None = None
    camera_index: int = 1
    event_marks: tuple[EventMark, ...] = ()
    """Marks recorded since the previous progress report, for live display."""
    ttl_edges: tuple[TTLEdge, ...] = ()
    """TTL edges recorded since the previous progress report, for live display."""
    invalid_times: tuple[InvalidTimeInterval, ...] = ()
    """Spans found invalid since the previous progress, such as sequencer restarts."""


@dataclass(frozen=True, slots=True)
class AcquisitionRunResult:
    reports: tuple[NWBWriteReport, ...]
    stopped_by_request: bool
    diagnostics: AcquisitionDiagnostics
    storage_capacity: StorageCapacity

    @property
    def report(self) -> NWBWriteReport:
        """Return the first ROI report for compatibility with single-ROI callers."""

        return self.reports[0]


@dataclass(frozen=True, slots=True)
class PreviewResult:
    """Validated, non-recording acquisition preflight summary."""

    frame_count: int
    roi_count: int
    duration_s: float
    wavelength_frame_counts: tuple[tuple[Wavelength, int], ...]
    maximum_saturation_fraction: float
    final_power_percent: tuple[tuple[Wavelength, float], ...] = ()
    """The last commanded power per wavelength, which may differ from the configuration
    when the operator changed it during the preview."""


def spool_chunk_size_for(config: SessionConfig) -> int:
    """Frames per spool commit: at least 16, and about a quarter second at high rates.

    Each commit costs about three fsyncs, so fixed 16-frame chunks commit 7.5 times per
    second at 120 frames/s; quarter-second chunks keep the rate near 4/s at any speed
    while a crash loses at most the uncommitted quarter second.
    """

    return max(16, round(config.camera.requested_fps / 4))


SPOOL_BUFFER_S = 30.0
"""Seconds of frames the spool queue holds while its writer is stalled."""
SPOOL_RAW_BUFFER_BYTES = 1_000_000_000
"""Memory cap for queued raw frames when full frames are retained."""


def spool_queue_size_for(config: SessionConfig) -> int:
    """Queue capacity in frames, so a disk stall is measured in seconds, not frames.

    A fixed 64-frame queue lasted half a second at 120 frames/s, and a single 6 s write
    stall then ended a recording (bench, 2026-10-21). Trace-only frames are small, so
    30 s costs a few megabytes; retained raw frames are capped at about 1 GB.
    """

    frames = math.ceil(config.camera.requested_fps * SPOOL_BUFFER_S)
    if config.camera.raw_capture:
        frame_bytes = config.camera.width_px * config.camera.height_px * 2
        frames = min(frames, SPOOL_RAW_BUFFER_BYTES // frame_bytes)
    return max(64, frames)


LIVE_VIEW_LIMIT_S = 600.0
"""Live view stops by itself after this long, so the LEDs are never left running."""
PREVIEW_LIMIT_S = 600.0
"""An open-ended preview (run until Stop) also stops by itself after this long."""


@dataclass(frozen=True, slots=True)
class LiveFrame:
    """One camera frame shown by live view; nothing about it is recorded."""

    frame_count: int
    camera_index: int
    wavelength_nm: Wavelength
    timestamp_s: float
    image: np.ndarray


def _exposure_problem(config: SessionConfig, exposure: ExposureRecord) -> str | None:
    """Why an exposure record cannot be part of this session, or None.

    The coordinator verifies a source's records rather than trusting them: a record
    accepted here is written to the spool, and one with a disabled wavelength or a
    non-finite time made the whole recording impossible to finalize or recover.
    """

    if not math.isfinite(exposure.timestamp_s):
        return f"exposure {exposure.sequence} has a non-finite timestamp {exposure.timestamp_s}"
    enabled = {channel.wavelength_nm for channel in config.enabled_channels}
    if exposure.wavelength_nm not in enabled:
        return (
            f"exposure {exposure.sequence} is labelled {int(exposure.wavelength_nm)} nm, "
            "which is not an enabled channel"
        )
    camera = profile_for(config.source).camera_for(exposure.wavelength_nm)
    if exposure.camera_index != camera:
        return (
            f"exposure {exposure.sequence} at {int(exposure.wavelength_nm)} nm came from "
            f"camera {exposure.camera_index}, but camera {camera} images that wavelength"
        )
    if exposure.wavelength_source == "phase_derived" and config.source.kind != "rwd":
        # The phase-derived identity exception is scoped to the RWD system alone.
        return f"exposure {exposure.sequence} has a phase-derived wavelength outside RWD"
    return None


def _start_packets(
    source: RigSource,
    stop_requested: threading.Event | None,
    *args: object,
    **kwargs: object,
):
    """Ask ``source`` for packets, keeping a Stop that arrived before the request.

    Sources clear their own stop flag when ``packets()`` is called, so that a source can
    run again. A Stop pressed in the moment before would then be erased and the session
    would run to its full length; forward it again once the packets exist.
    """

    packets = source.packets(*args, **kwargs)
    if stop_requested is not None and stop_requested.is_set():
        source.stop()
    return packets


def run_live_view(
    config: SessionConfig,
    source: RigSource,
    *,
    on_frame: Callable[[LiveFrame], None],
    duration_s: float = LIVE_VIEW_LIMIT_S,
    max_rate_hz: float = 15.0,
    stop_requested: threading.Event | None = None,
) -> int:
    """Stream frames for focusing and ROI placement until stopped; return the frame count.

    Nothing is validated or written. Each camera and wavelength is handed to
    ``on_frame`` at most ``max_rate_hz`` times per second, so the display keeps up at
    any acquisition rate.
    """

    if duration_s <= 0 or max_rate_hz <= 0:
        raise ValueError("live-view duration and display rate must be positive")
    shape = (config.camera.height_px, config.camera.width_px)
    minimum_gap_s = 1.0 / max_rate_hz
    last_shown: dict[tuple[int, Wavelength], float] = {}
    frame_count = 0
    packets = _start_packets(source, stop_requested, duration_s)
    try:
        for rig_packet in packets:
            packet = rig_packet.frame
            if packet is None:
                continue
            if tuple(packet.image.shape) != shape:
                raise RuntimeError("live-view camera frame shape does not match configuration")
            frame_count += 1
            exposure = packet.exposure
            key = (exposure.camera_index, exposure.wavelength_nm)
            previous = last_shown.get(key)
            if previous is not None and packet.host_received_s - previous < minimum_gap_s:
                continue
            last_shown[key] = packet.host_received_s
            on_frame(
                LiveFrame(
                    frame_count=frame_count,
                    camera_index=exposure.camera_index,
                    wavelength_nm=exposure.wavelength_nm,
                    timestamp_s=exposure.timestamp_s,
                    image=packet.image,
                )
            )
    finally:
        _close_source(source, packets)
    return frame_count


def preview_duration_s(config: SessionConfig) -> float:
    """Return a short duration that should exercise every enabled wavelength twice."""

    return max(0.5, 2 * len(config.enabled_channels) / config.camera.requested_fps)


def run_preview(
    config: SessionConfig,
    source: RigSource,
    *,
    duration_s: float | None = None,
    on_progress: ProgressCallback | None = None,
    allow_power_changes: bool = False,
    stop_requested: threading.Event | None = None,
) -> PreviewResult:
    """Exercise and validate acquisition inputs without creating scientific output.

    With ``allow_power_changes`` the commanded power may change during the preview (the
    operator setting LED powers) after each wavelength's first frame, which must still
    match the configuration; the result reports the last power per wavelength.
    """

    planned_duration_s = preview_duration_s(config) if duration_s is None else duration_s
    if planned_duration_s <= 0:
        raise ValueError("preview duration must be positive")
    expected_channels = {channel.wavelength_nm: channel for channel in config.enabled_channels}
    wavelength_counts = {wavelength: 0 for wavelength in expected_channels}
    frame_count = 0
    last_frame_ids: dict[int, int] = {}
    last_sequence = -1
    last_controller_tick = -1
    last_timestamp = -np.inf
    maximum_saturation = 0.0
    final_power: dict[Wavelength, float] = {}
    packets = _start_packets(source, stop_requested, planned_duration_s)
    try:
        for rig_packet in packets:
            packet = rig_packet.frame
            if packet is None:
                continue
            exposure = packet.exposure
            if packet.frame_id <= last_frame_ids.get(exposure.camera_index, -1):
                raise RuntimeError(
                    f"preview camera {exposure.camera_index} frame IDs are not strictly increasing"
                )
            if exposure.sequence <= last_sequence:
                raise RuntimeError("preview exposure sequence is not strictly increasing")
            if exposure.timestamp_s <= last_timestamp:
                raise RuntimeError("preview exposure timestamps are not strictly increasing")
            if exposure.controller_tick_us <= last_controller_tick:
                raise RuntimeError("preview controller ticks are not strictly increasing")
            if packet.image.dtype != np.uint16:
                raise TypeError("preview camera frames must preserve uint16 values")
            if exposure.wavelength_nm in expected_channels:
                problem = _exposure_problem(config, exposure)
                if problem is not None:
                    raise RuntimeError(f"preview {problem}")
            if tuple(packet.image.shape) != (
                config.camera.height_px,
                config.camera.width_px,
            ):
                raise RuntimeError("preview camera frame shape does not match configuration")
            channel = expected_channels.get(exposure.wavelength_nm)
            if channel is None:
                raise RuntimeError(
                    f"preview received disabled or unknown wavelength "
                    f"{int(exposure.wavelength_nm)} nm"
                )
            # Changes are allowed only after a wavelength's first frame, which must still
            # show the configured intensity.
            changed_later = allow_power_changes and exposure.wavelength_nm in final_power
            if exposure.commanded_power_percent is not None:
                final_power[exposure.wavelength_nm] = exposure.commanded_power_percent
            if not changed_later and not _commanded_intensity_matches(exposure, channel):
                raise RuntimeError(
                    f"preview {int(exposure.wavelength_nm)} nm commanded intensity does not "
                    "match configuration"
                )
            extracted = extract_circular_rois(
                packet.image,
                rois_for_camera(config.enabled_rois, exposure.camera_index),
                bit_depth=config.camera.bit_depth,
            )
            if not np.all(np.isfinite(extracted.values)):
                raise RuntimeError("preview produced non-finite ROI values")
            saturation = extracted.saturation_fractions
            if not np.all(np.isfinite(saturation)) or np.any((saturation < 0) | (saturation > 1)):
                raise RuntimeError("preview produced invalid ROI saturation fractions")
            if len(saturation):
                maximum_saturation = max(maximum_saturation, float(np.max(saturation)))
            sample = TraceSample(
                timestamp_s=exposure.timestamp_s,
                frame_id=packet.frame_id,
                sequence=exposure.sequence,
                controller_tick_us=exposure.controller_tick_us,
                wavelength_nm=exposure.wavelength_nm,
                values=extracted.values,
                saturation_fractions=saturation,
            )
            frame_count += 1
            wavelength_counts[exposure.wavelength_nm] += 1
            last_frame_ids[exposure.camera_index] = packet.frame_id
            last_sequence = exposure.sequence
            last_controller_tick = exposure.controller_tick_us
            last_timestamp = exposure.timestamp_s
            if on_progress is not None:
                on_progress(
                    AcquisitionProgress(
                        frame_count=frame_count,
                        sample=sample,
                        image=packet.image,
                        camera_index=exposure.camera_index,
                    )
                )
    finally:
        _close_source(source, packets)
    if frame_count == 0:
        raise RuntimeError("preview ended without receiving a camera frame")
    missing = [wavelength for wavelength, count in wavelength_counts.items() if count < 2]
    if missing:
        rendered = ", ".join(f"{int(wavelength)} nm" for wavelength in missing)
        raise RuntimeError(f"preview did not observe two frames for wavelength(s): {rendered}")
    return PreviewResult(
        frame_count=frame_count,
        roi_count=len(config.enabled_rois),
        duration_s=planned_duration_s,
        wavelength_frame_counts=tuple(wavelength_counts.items()),
        maximum_saturation_fraction=maximum_saturation,
        final_power_percent=tuple(final_power.items()),
    )


def _commanded_intensity_matches(exposure: ExposureRecord, channel: ChannelConfig) -> bool:
    if channel.voltage_v is not None:
        return exposure.commanded_voltage_v is not None and bool(
            np.isclose(exposure.commanded_voltage_v, channel.voltage_v)
        )
    return (
        exposure.commanded_power_percent is not None
        and channel.power_percent is not None
        and bool(np.isclose(exposure.commanded_power_percent, channel.power_percent))
    )


ProgressCallback = Callable[[AcquisitionProgress], None]
StateCallback = Callable[[AcquisitionState], None]
FinalizationCallback = Callable[[FinalizationProgress], None]


class AcquisitionCancelled(RuntimeError):
    """Stop came before the recording's first frame, so nothing was recorded."""


def _close_source(source: RigSource, packets: object) -> None:
    """Unwind the device-owning generator on its owner thread, before draining disk."""

    try:
        source.stop()
    finally:
        close = getattr(packets, "close", None)
        if close is not None:
            close()


class AcquisitionEngine:
    """Coordinate matched frames, extraction, spool, and NWB finalization."""

    def __init__(
        self, *, spool_chunk_size: int | None = None, spool_queue_size: int | None = None
    ) -> None:
        self._state = AcquisitionStateMachine()
        self._spool_chunk_size = spool_chunk_size
        self._spool_queue_size = spool_queue_size
        self._run_lock = threading.Lock()
        self._source: RigSource | None = None
        self._stop_requested = threading.Event()
        self._marks_lock = threading.Lock()
        self._pending_marks: list[tuple[float, str, str, str]] = []
        self._pending_system_events: list[SystemEvent] = []
        # Marks, notes and logged events are taken only while a run can still save them.
        self._accepting_marks = False
        self._note_fibers: frozenset[str] = frozenset()
        self.recovery_path: Path | None = None

    @property
    def state(self) -> AcquisitionState:
        return self._state.state

    def stop(self) -> None:
        self._stop_requested.set()
        source = self._source  # the run's ``finally`` may clear it at any moment
        if source is not None:
            source.stop()

    def trigger_output(self, port: int) -> None:
        """Start a manually triggered TTL output program now (thread-safe)."""

        source = self._source
        trigger = getattr(source, "trigger_output", None)
        if trigger is None:
            raise ValueError("this acquisition source has no TTL outputs to trigger")
        trigger(port, "manual")

    def mark_event(
        self, name: str, source: str = "key", *, at_monotonic_s: float | None = None
    ) -> bool:
        """Record a named operator event at ``at_monotonic_s`` (now by default).

        Thread-safe. The host instant is placed on the session clock through the most
        recently processed camera frame, as if that frame had been processed the moment
        it was exposed. So the mark lands early by that frame's delivery and processing
        delay (one exposure plus readout, typically tens of milliseconds, more if the
        acquisition loop is behind).

        Returns False, recording nothing, once the run has stopped taking marks (it is
        saving, or no run is active); marks are never kept for a later recording.
        """

        if source not in {"key", "button"}:
            raise ValueError("operator marks come from a key or a button")
        if not name:
            raise ValueError("event marks need a name")
        pressed_s = time.monotonic() if at_monotonic_s is None else at_monotonic_s
        with self._marks_lock:
            if not self._accepting_marks:
                return False
            self._pending_marks.append((pressed_s, name, source, ""))
        return True

    def add_note(
        self,
        text: str,
        fiber_ids: str | tuple[str, ...] = "",
        *,
        at_monotonic_s: float | None = None,
    ) -> bool:
        """Record a timestamped operator note for some ROIs, or for all when given "".

        Thread-safe and timed at submission like a marker. A note for several ROIs is one
        entry per ROI with the same timestamp, so each ROI's NWB file has its own.
        Returns False, recording nothing, when no run is taking notes (see ``mark_event``).
        """

        text = text.strip()
        if not text:
            raise ValueError("a note needs text")
        if len(text) > NOTE_MAX_CHARACTERS:
            raise ValueError(f"notes hold at most {NOTE_MAX_CHARACTERS} characters")
        submitted_s = time.monotonic() if at_monotonic_s is None else at_monotonic_s
        targets = (fiber_ids,) if isinstance(fiber_ids, str) else tuple(fiber_ids)
        if not targets:
            raise ValueError("a note needs at least one ROI")
        with self._marks_lock:
            if not self._accepting_marks:
                return False
            unknown = sorted(f for f in targets if f and f not in self._note_fibers)
            if unknown:
                # Such a note would reach no NWB file.
                raise ValueError(f"notes go to enabled ROIs; not enabled: {', '.join(unknown)}")
            for fiber_id in targets:
                self._pending_marks.append((submitted_s, text, "note", fiber_id))
        return True

    def log_signal_warning(self, timestamp_s: float, fiber_id: str, detail: str) -> bool:
        """Log a live signal-check warning for one ROI at session time (thread-safe)."""

        return self.log_system_event(timestamp_s, "roi_signal_warning", f"{fiber_id}: {detail}")

    def log_system_event(self, timestamp_s: float, event: str, detail: str) -> bool:
        """Log a display-derived diagnostic, such as live SNR, at session time.

        Returns False, logging nothing, when no run is taking events (see ``mark_event``);
        before 0.4.21 such an event waited and appeared in the next recording's log.
        """

        with self._marks_lock:
            if not self._accepting_marks:
                return False
            self._pending_system_events.append(SystemEvent(max(0.0, timestamp_s), event, detail))
        return True

    def run(
        self,
        config: SessionConfig,
        source: RigSource,
        *,
        duration_s: float,
        on_progress: ProgressCallback | None = None,
        on_state: StateCallback | None = None,
        on_finalization: FinalizationCallback | None = None,
        preparation_events: tuple[tuple[str, str], ...] = (),
    ) -> AcquisitionRunResult:
        """Record one session.

        ``preparation_events`` are ``(event, detail)`` pairs about setup done before the
        recording, such as a patch-cord bleach; they are logged at session time 0.
        """

        if not (math.isfinite(duration_s) and duration_s > 0):
            raise ValueError("duration_s must be a positive finite number")
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("an acquisition is already running")
        spool: SessionSpool | None = None
        packets = None
        frame_count = 0
        last_sequence = -1
        last_controller_tick = -1
        last_timestamp = -np.inf
        last_frame_ids: dict[int, int] = {}
        over_range_reported = False
        bit_maximum = (1 << config.camera.bit_depth) - 1
        first_transport_offset_s: float | None = None
        clock_residual_s = 0.0
        maximum_absolute_clock_residual_s = 0.0
        dropped_frames = 0
        storage_capacity: StorageCapacity | None = None
        self._source = source
        # The stop flag is cleared when a run ends, not here: a Stop requested while the
        # worker was starting this run must still end it.
        with self._marks_lock:
            # Anything left from before this run belongs to no recording.
            self._pending_marks.clear()
            self._pending_system_events.clear()
            self._accepting_marks = True
            self._note_fibers = frozenset(roi.fiber_id for roi in config.enabled_rois)
        last_frame_monotonic_s: float | None = None
        new_marks: list[EventMark] = []
        new_edges: list[TTLEdge] = []
        new_invalid: list[InvalidTimeInterval] = []
        trigger_output = getattr(source, "trigger_output", None)
        try:
            # Inside ``try``: anything raised from here on releases the run lock and
            # leaves the engine in ERROR rather than wedged in a half-started run.
            classifier = TTLPulseClassifier(config.ttl_events)
            dff_watchers = DffThresholdWatcher.for_config(config)
            if self.state is AcquisitionState.DISCONNECTED:
                self._transition(AcquisitionState.READY, on_state)
            if self.state is not AcquisitionState.READY:
                raise RuntimeError(f"acquisition cannot start from state {self.state}")
            # A manual stop may run up to 24 h, but the free-space check uses the expected
            # length the operator entered; running out of space later is still a fault.
            capacity_s = (
                min(duration_s, config.recording_duration_s)
                if config.recording.stop == "manual"
                else duration_s
            )
            storage_capacity = check_storage_capacity(config, capacity_s)
            check_output_paths(config)
            start = StartCondition.for_recording(config)
            prepare = getattr(source, "prepare_recording", None)
            if prepare is not None:
                prepare()
            cycle = ExcitationCycle.for_recording(config)
            # Ask for packets before reporting ARMED: a Stop from then on must be kept.
            packets = (
                _start_packets(source, self._stop_requested, duration_s)
                if start is None and cycle is None
                else _start_packets(
                    source, self._stop_requested, duration_s, start=start, cycle=cycle
                )
            )
            self._transition(AcquisitionState.ARMED, on_state)
            spool = SessionSpool(
                config,
                chunk_size=self._spool_chunk_size or spool_chunk_size_for(config),
                queue_size=self._spool_queue_size or spool_queue_size_for(config),
                runtime_provenance=capture_runtime_provenance(
                    adapter_name=str(
                        getattr(
                            source,
                            "adapter_name",
                            f"{type(source).__module__}.{type(source).__qualname__}",
                        )
                    ),
                    adapter_version=str(getattr(source, "adapter_version", "not supplied")),
                    protocol_version=str(getattr(source, "protocol_version", "not supplied")),
                ),
            )
            recording = config.recording
            self.recovery_path = spool.path
            stop_on_ttl = recording.stop == "ttl"
            if start is None:
                self._transition(AcquisitionState.RECORDING, on_state)
            # Otherwise waiting for the start condition stays ARMED until the first frame.

            def submit_mark(mark: EventMark) -> None:
                spool.submit_event_mark(mark)
                new_marks.append(mark)

            def flush_operator_marks(*, final: bool = False) -> None:
                with self._marks_lock:
                    pending = self._pending_marks[:]
                    self._pending_marks.clear()
                    system_events = self._pending_system_events[:]
                    self._pending_system_events.clear()
                    if final:
                        # Later submissions could not reach the spool; refuse them.
                        self._accepting_marks = False
                for event in system_events:
                    spool.submit_system_event(event)
                for pressed_s, name, mark_source, fiber_id in pending:
                    if last_frame_monotonic_s is None:
                        submit_mark(
                            EventMark(
                                0.0,
                                name,
                                mark_source,
                                "set before the first exposure",
                                fiber_id=fiber_id,
                            )
                        )
                        continue
                    at_s = last_timestamp + (pressed_s - last_frame_monotonic_s)
                    submit_mark(EventMark(max(0.0, at_s), name, mark_source, fiber_id=fiber_id))

            def submit_edges(edges: tuple[TTLEdge, ...]) -> None:
                nonlocal stop_on_ttl
                for edge in edges:
                    spool.submit_ttl(edge)
                    new_edges.append(edge)
                    named = classifier.observe(edge)
                    if named is not None:
                        submit_mark(named)
                    if (
                        stop_on_ttl
                        and edge.line == recording.stop_ttl_line
                        and edge.edge == recording.stop_ttl_edge
                    ):
                        stop_on_ttl = False
                        spool.submit_system_event(
                            SystemEvent(
                                timestamp_s=edge.timestamp_s,
                                event="recording_stop_trigger",
                                detail=f"TTL {edge.edge} edge on input {edge.line} "
                                f"({edge.label}) stopped the recording",
                            )
                        )
                        self.stop()

            observed_session_start = None
            for rig_packet in packets:
                if rig_packet.stop_requested:
                    self._stop_requested.set()
                if (
                    rig_packet.session_start_time is not None
                    and rig_packet.session_start_time != observed_session_start
                ):
                    if frame_count:
                        raise AcquisitionFault(
                            AcquisitionFaultCode.CLOCK_DISCONTINUITY,
                            "source changed session time origin after recording started",
                        )
                    observed_session_start = rig_packet.session_start_time
                    spool.submit_session_start(rig_packet.session_start_time)
                    spool.submit_system_event(
                        SystemEvent(0.0, "session_prepared", config.session_start_time.isoformat())
                    )
                    for event, detail in preparation_events:
                        spool.submit_system_event(SystemEvent(0.0, event, detail))
                for interval in rig_packet.invalid_times:
                    spool.submit_invalid_time(interval)
                    new_invalid.append(interval)
                for event in rig_packet.system_events:
                    spool.submit_system_event(event)
                for mark in rig_packet.event_marks:
                    submit_mark(mark)
                packet = rig_packet.frame
                if packet is None:
                    submit_edges(rig_packet.ttl_edges)
                    continue
                if self.state is AcquisitionState.ARMED:
                    self._transition(AcquisitionState.RECORDING, on_state)
                sequence = packet.exposure.sequence
                timestamp = packet.exposure.timestamp_s
                problem = _exposure_problem(config, packet.exposure)
                if problem is not None:
                    raise AcquisitionFault(
                        AcquisitionFaultCode.MALFORMED_CONTROLLER_STREAM, problem
                    )
                camera = packet.exposure.camera_index
                if packet.frame_id <= last_frame_ids.get(camera, -1):
                    raise AcquisitionFault(
                        AcquisitionFaultCode.CLOCK_DISCONTINUITY,
                        f"camera {camera} frame IDs are not strictly increasing",
                    )
                last_frame_ids[camera] = packet.frame_id
                if sequence <= last_sequence:
                    raise AcquisitionFault(
                        AcquisitionFaultCode.CLOCK_DISCONTINUITY,
                        "controller exposure sequence is not strictly increasing",
                    )
                if timestamp <= last_timestamp:
                    raise AcquisitionFault(
                        AcquisitionFaultCode.CLOCK_DISCONTINUITY,
                        "camera exposure timestamps are not strictly increasing",
                    )
                if packet.exposure.controller_tick_us <= last_controller_tick:
                    raise AcquisitionFault(
                        AcquisitionFaultCode.CLOCK_DISCONTINUITY,
                        "controller ticks are not strictly increasing",
                    )
                if tuple(packet.image.shape) != (
                    config.camera.height_px,
                    config.camera.width_px,
                ):
                    raise RuntimeError("camera frame shape changed during acquisition")
                if not over_range_reported and int(packet.image.max()) > bit_maximum:
                    # MSB-aligned or wrong-depth data reads as saturated everywhere; say so
                    # once rather than let every ROI look silently clipped.
                    over_range_reported = True
                    spool.submit_system_event(
                        SystemEvent(
                            timestamp,
                            "camera_values_over_bit_depth",
                            f"camera {packet.exposure.camera_index} frame {packet.frame_id} "
                            f"holds {int(packet.image.max())}, above the configured "
                            f"{config.camera.bit_depth}-bit maximum {bit_maximum}; check the "
                            "camera's pixel format",
                        )
                    )
                extracted = extract_circular_rois(
                    packet.image,
                    rois_for_camera(config.enabled_rois, packet.exposure.camera_index),
                    bit_depth=config.camera.bit_depth,
                )
                sample = TraceSample(
                    timestamp_s=timestamp,
                    frame_id=packet.frame_id,
                    sequence=sequence,
                    controller_tick_us=packet.exposure.controller_tick_us,
                    wavelength_nm=packet.exposure.wavelength_nm,
                    values=extracted.values,
                    saturation_fractions=extracted.saturation_fractions,
                )
                spool.submit_frame(packet, sample)
                submit_edges(rig_packet.ttl_edges)
                for watcher in dff_watchers:
                    reason = watcher.observe(sample, packet.exposure.camera_index)
                    notice = watcher.take_notice()
                    if notice is not None:
                        spool.submit_system_event(
                            SystemEvent(timestamp, "ttl_output_dff_trigger_off", notice)
                        )
                    if reason is not None and trigger_output is not None:
                        spool.submit_system_event(
                            SystemEvent(timestamp, "ttl_output_dff_trigger", reason)
                        )
                        trigger_output(watcher.port, reason)
                frame_count += 1
                if last_sequence >= 0 and sequence > last_sequence + 1:
                    dropped_frames += sequence - last_sequence - 1
                transport_offset_s = packet.host_received_s - timestamp
                if first_transport_offset_s is None:
                    first_transport_offset_s = transport_offset_s
                clock_residual_s = transport_offset_s - first_transport_offset_s
                maximum_absolute_clock_residual_s = max(
                    maximum_absolute_clock_residual_s,
                    abs(clock_residual_s),
                )
                # Marks set before this frame arrived are placed through the previous one.
                flush_operator_marks()
                last_sequence = sequence
                last_controller_tick = packet.exposure.controller_tick_us
                last_timestamp = timestamp
                last_frame_monotonic_s = time.monotonic()
                marks = tuple(new_marks)
                new_marks.clear()
                edges = tuple(new_edges)
                new_edges.clear()
                invalid = tuple(new_invalid)
                new_invalid.clear()
                if on_progress is not None:
                    on_progress(
                        AcquisitionProgress(
                            frame_count=frame_count,
                            sample=sample,
                            image=packet.image,
                            diagnostics=AcquisitionDiagnostics(
                                spool=spool.diagnostics,
                                dropped_frames=dropped_frames,
                                clock_residual_s=clock_residual_s,
                                maximum_absolute_clock_residual_s=(
                                    maximum_absolute_clock_residual_s
                                ),
                            ),
                            camera_index=packet.exposure.camera_index,
                            event_marks=marks,
                            ttl_edges=edges,
                            invalid_times=invalid,
                        )
                    )
                # After stop(), keep reading until the source ends so that it can hand
                # over the events it observed while shutting down.
            if frame_count:
                flush_operator_marks(final=True)
            if frame_count == 0:
                if self._stop_requested.is_set():
                    spool.close(complete=False)
                    spool.cleanup()
                    self.recovery_path = None
                    spool = None
                    if self.state is AcquisitionState.RECORDING:
                        self._transition(AcquisitionState.DRAINING, on_state)
                    self._transition(AcquisitionState.READY, on_state)
                    raise AcquisitionCancelled(
                        "the recording was stopped before its first frame; nothing was recorded"
                    )
                raise RuntimeError("recording ended without receiving a camera frame")

            self._transition(AcquisitionState.DRAINING, on_state)
            spool.close(complete=True)
            loaded = load_session_spool(spool.path)
            if not loaded.complete:
                raise RuntimeError("spool did not reach a complete state")
            loaded.data.session_log = session_log_text(loaded.config, loaded.data)
            reports = write_session_nwbs(
                loaded.config,
                loaded.data,
                frames=loaded.frames,
                calibration_image=loaded.calibration_image,
                wavelength_images=loaded.wavelength_images,
                on_progress=on_finalization,
            )
            diagnostics = AcquisitionDiagnostics(
                spool=spool.diagnostics,
                dropped_frames=dropped_frames,
                clock_residual_s=clock_residual_s,
                maximum_absolute_clock_residual_s=maximum_absolute_clock_residual_s,
            )
            write_session_artifacts(
                loaded.config,
                loaded.data,
                nwb_paths=tuple(report.path for report in reports),
                wavelength_images=loaded.wavelength_images,
            )
            spool.cleanup()
            self.recovery_path = None
            self._transition(AcquisitionState.READY, on_state)
            return AcquisitionRunResult(
                reports=reports,
                stopped_by_request=self._stop_requested.is_set(),
                diagnostics=diagnostics,
                storage_capacity=storage_capacity,
            )
        except AcquisitionCancelled:
            raise
        except BaseException as error:
            try:
                _close_source(source, packets)
            except BaseException as shutdown_error:
                error.add_note(f"Hardware cleanup failed: {shutdown_error}")
            finally:
                packets = None
            if spool is not None:
                fault_code = _fault_code(error)
                event_timestamp = max(0.0, last_timestamp) if np.isfinite(last_timestamp) else 0.0
                invalid_time = None
                if frame_count:
                    invalid_time = InvalidTimeInterval(
                        start_time_s=event_timestamp,
                        stop_time_s=event_timestamp,
                        reason=str(error) or type(error).__name__,
                        source_event=fault_code.value,
                    )
                with suppress(BaseException):
                    spool.abort(
                        system_event=SystemEvent(
                            timestamp_s=event_timestamp,
                            event=f"acquisition_fault:{fault_code.value}",
                            detail="\n".join((str(error), *getattr(error, "__notes__", ()))),
                        ),
                        invalid_time=invalid_time,
                    )
            if self.state is not AcquisitionState.ERROR:
                self._transition(AcquisitionState.ERROR, on_state)
            raise
        finally:
            try:
                _close_source(source, packets)
            finally:
                self._source = None
                self._stop_requested.clear()
                with self._marks_lock:
                    self._accepting_marks = False
                self._run_lock.release()

    def reset_error(self, on_state: StateCallback | None = None) -> None:
        if self.state is not AcquisitionState.ERROR:
            raise RuntimeError("reset_error is only valid from ERROR")
        self._transition(AcquisitionState.READY, on_state)

    def _transition(
        self,
        target: AcquisitionState,
        callback: StateCallback | None,
    ) -> None:
        self._state.transition(target)
        if callback is not None:
            callback(target)


def _fault_code(error: BaseException) -> AcquisitionFaultCode:
    if isinstance(error, AcquisitionFault):
        return error.code
    if isinstance(error, SpoolBackpressureError):
        return AcquisitionFaultCode.QUEUE_BACKPRESSURE
    if isinstance(error, SpoolError | OSError):
        return AcquisitionFaultCode.STORAGE_WRITE_FAILURE
    return AcquisitionFaultCode.ACQUISITION_FAILURE
