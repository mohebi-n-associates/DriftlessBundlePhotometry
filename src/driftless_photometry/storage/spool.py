"""Append-safe, committed acquisition spool used before NWB finalization."""

from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import threading
import time
import zipfile
from collections import deque
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import IO

import numpy as np

from driftless_photometry.config import SessionConfig, Wavelength
from driftless_photometry.diagnostics import SpoolDiagnostics
from driftless_photometry.domain import (
    MEAN_REFERENCE_FRAMES,
    MEAN_REFERENCE_START_S,
    WAVELENGTH_SOURCE_CODES,
    WAVELENGTH_SOURCE_NAMES,
    AcquisitionData,
    Column,
    DroppedFrameEvent,
    EventMark,
    FramePacket,
    InvalidTimeInterval,
    MeanReferenceImage,
    SystemEvent,
    TraceColumns,
    TraceSample,
    TTLEdge,
)
from driftless_photometry.provenance import (
    RuntimeProvenance,
    capture_runtime_provenance,
)

from .frames import FrameStream
from .nwb import _safe_filename

_SPOOL_SCHEMA_VERSION = 5
"""v5 adds the event-mark log; older DBF versions refuse a v5 spool rather than drop it."""
_SUPPORTED_SPOOL_SCHEMA_VERSIONS = {1, 2, 3, 4, _SPOOL_SCHEMA_VERSION}
_CHUNK_INDEX = "chunks.jsonl"
"""Schema v4+: one line per committed chunk, appended and fsynced. Earlier schemas kept
the list in the manifest, which made each commit rewrite every earlier entry and fell
behind at 120 frames/s after about 9000 chunks (bench, 2026-10-21)."""
_WAVELENGTH_SOURCE_CODES = WAVELENGTH_SOURCE_CODES
_WAVELENGTH_SOURCES = WAVELENGTH_SOURCE_NAMES


class SpoolError(RuntimeError):
    """Base class for spool integrity and writer errors."""


class SpoolBackpressureError(SpoolError):
    """Raised when the bounded writer queue cannot accept data in time."""


@dataclass(frozen=True, slots=True)
class _FrameWork:
    frame_id: int
    timestamp_s: float
    sequence: int
    controller_tick_us: int
    wavelength_nm: int
    commanded_voltage_v: float | None
    commanded_power_percent: float | None
    camera_index: int
    wavelength_source: str
    camera_timestamp_ns: int | None
    host_received_s: float
    values: np.ndarray
    saturation_fractions: np.ndarray
    image: np.ndarray | None


@dataclass(frozen=True, slots=True)
class _TTLWork:
    edge: TTLEdge


@dataclass(frozen=True, slots=True)
class _InvalidTimeWork:
    interval: InvalidTimeInterval


@dataclass(frozen=True, slots=True)
class _SystemEventWork:
    event: SystemEvent


@dataclass(frozen=True, slots=True)
class _EventMarkWork:
    mark: EventMark


@dataclass(frozen=True, slots=True)
class _MeanImageWork:
    wavelength_nm: int
    mean: MeanReferenceImage


@dataclass(frozen=True, slots=True)
class _StopWork:
    complete: bool


@dataclass(frozen=True, slots=True)
class _StartTimeWork:
    value: datetime


_Work = (
    _FrameWork
    | _TTLWork
    | _InvalidTimeWork
    | _SystemEventWork
    | _EventMarkWork
    | _StopWork
    | _StartTimeWork
)


@dataclass(frozen=True, slots=True)
class LoadedSpool:
    path: Path
    config: SessionConfig
    data: AcquisitionData
    frames: FrameStream | None
    calibration_image: np.ndarray
    wavelength_images: dict[Wavelength, np.ndarray]
    complete: bool
    schema_version: int
    skipped_chunks: tuple[str, ...] = ()
    """Damaged chunks left out by a salvage load; each has an invalid-time span."""


class SessionSpool:
    """Single-owner background writer for recoverable acquisition chunks."""

    def __init__(
        self,
        config: SessionConfig,
        *,
        chunk_size: int = 16,
        queue_size: int = 64,
        submit_timeout_s: float = 2.0,
        runtime_provenance: RuntimeProvenance | None = None,
    ) -> None:
        if chunk_size <= 0 or queue_size <= 0 or submit_timeout_s <= 0:
            raise ValueError("chunk_size, queue_size, and submit timeout must be positive")
        self.config = config
        self.path = config.output_directory.expanduser().resolve() / (
            f"{_safe_filename(config.session_id)}.photometry-spool"
        )
        if self.path.exists():
            raise FileExistsError(f"session spool already exists: {self.path}")
        self.path.mkdir(parents=True)
        (self.path / "chunks").mkdir()
        # Held until the writer has finished, so recovery or a second DBF cannot
        # finalize and delete this spool while it is still being recorded.
        self._lock = _lock_spool(self.path, create=True)
        if self._lock is None:
            raise SpoolError(f"could not lock the new session spool: {self.path}")
        self._chunk_size = chunk_size
        self._submit_timeout_s = submit_timeout_s
        self._queue: queue.Queue[_Work] = queue.Queue(maxsize=queue_size)
        self._queue_capacity = queue_size
        self._peak_queue_depth = 0
        self._last_write_latency_s = 0.0
        self._maximum_write_latency_s = 0.0
        self._diagnostics_lock = threading.Lock()
        self._error: BaseException | None = None
        self._closed = False
        self._last_manifest_write_s = 0.0
        self._wavelengths_submitted: set[Wavelength] = set()
        # Mean reference images: accumulate MEAN_REFERENCE_FRAMES frames per wavelength
        # from MEAN_REFERENCE_START_S; short recordings average their latest frames.
        self._mean_sums: dict[Wavelength, tuple[np.ndarray, int, float, float]] = {}
        self._mean_done: set[Wavelength] = set()
        self._recent: dict[Wavelength, deque[tuple[float, np.ndarray]]] = {}
        self._manifest = {
            "schema_version": _SPOOL_SCHEMA_VERSION,
            "complete": False,
            "raw_capture": config.camera.raw_capture,
            "frame_count": 0,
            "chunk_count": 0,
            "ttl_edge_count": 0,
            "invalid_time_count": 0,
            "system_event_count": 0,
            "event_mark_count": 0,
            "calibration_image": None,
            "wavelength_images": {},
        }
        _atomic_write_json(self.path / "config.json", config.model_dump(mode="json"))
        self._runtime_provenance = runtime_provenance or capture_runtime_provenance(
            adapter_name="not supplied",
            protocol_version="native_acquisition_v1",
        )
        _atomic_write_json(
            self.path / "runtime_provenance.json",
            self._runtime_provenance.to_document(),
        )
        # The event logs open on the writer thread; every manifest write syncs them first.
        self._open_logs: tuple[IO[str], ...] = ()
        # Logs written since their last fsync; only these need syncing.
        self._dirty_logs: set[int] = set()
        self._write_manifest()
        self._thread = threading.Thread(
            target=self._worker,
            name=f"spool-{config.session_id}",
            daemon=True,
        )
        self._thread.start()

    def submit_frame(self, packet: FramePacket, sample: TraceSample) -> None:
        self._ensure_open()
        if packet.frame_id != sample.frame_id or packet.exposure.sequence != sample.sequence:
            raise ValueError("frame and trace sample identities do not match")
        wavelength = sample.wavelength_nm
        retain_reference = wavelength not in self._wavelengths_submitted
        image = packet.image.copy() if self.config.camera.raw_capture or retain_reference else None
        self._wavelengths_submitted.add(wavelength)
        self._collect_mean(wavelength, sample.timestamp_s, packet.image)
        work = _FrameWork(
            frame_id=packet.frame_id,
            timestamp_s=sample.timestamp_s,
            sequence=sample.sequence,
            controller_tick_us=sample.controller_tick_us,
            wavelength_nm=int(sample.wavelength_nm),
            commanded_voltage_v=packet.exposure.commanded_voltage_v,
            commanded_power_percent=packet.exposure.commanded_power_percent,
            camera_index=packet.exposure.camera_index,
            wavelength_source=packet.exposure.wavelength_source,
            camera_timestamp_ns=packet.camera_timestamp_ns,
            host_received_s=packet.host_received_s,
            values=sample.values.astype(np.float32, copy=True),
            saturation_fractions=sample.saturation_fractions.astype(np.float32, copy=True),
            image=image,
        )
        self._put(work)

    def submit_ttl(self, edge: TTLEdge) -> None:
        self._ensure_open()
        self._put(_TTLWork(edge=edge))

    def submit_session_start(self, value: datetime) -> None:
        """Persist the actual time origin on the writer before its first frame commit."""
        self._ensure_open()
        if value.utcoffset() is None:
            raise ValueError("session start time needs a timezone")
        self._put(_StartTimeWork(value))

    def submit_invalid_time(self, interval: InvalidTimeInterval) -> None:
        self._ensure_open()
        self._put(_InvalidTimeWork(interval=interval))

    def submit_system_event(self, event: SystemEvent) -> None:
        self._ensure_open()
        self._put(_SystemEventWork(event=event))

    def submit_event_mark(self, mark: EventMark) -> None:
        self._ensure_open()
        self._put(_EventMarkWork(mark=mark))

    @property
    def diagnostics(self) -> SpoolDiagnostics:
        """Return a thread-safe snapshot without blocking the writer."""

        with self._diagnostics_lock:
            return SpoolDiagnostics(
                queue_depth=self._queue.qsize(),
                queue_capacity=self._queue_capacity,
                peak_queue_depth=self._peak_queue_depth,
                committed_frames=int(self._manifest["frame_count"]),
                committed_chunks=int(self._manifest["chunk_count"]),
                last_write_latency_s=self._last_write_latency_s,
                maximum_write_latency_s=self._maximum_write_latency_s,
            )

    def _collect_mean(self, wavelength: Wavelength, timestamp_s: float, image) -> None:
        if wavelength in self._mean_done:
            return
        if timestamp_s < MEAN_REFERENCE_START_S:
            recent = self._recent.setdefault(wavelength, deque(maxlen=MEAN_REFERENCE_FRAMES))
            recent.append((timestamp_s, image.copy()))
            return
        total, count, first_s, _last = self._mean_sums.get(
            wavelength, (np.zeros(image.shape, dtype=np.float64), 0, timestamp_s, timestamp_s)
        )
        total += image
        count += 1
        self._mean_sums[wavelength] = (total, count, first_s, timestamp_s)
        if count == MEAN_REFERENCE_FRAMES:
            self._finish_mean(wavelength, total, count, first_s, timestamp_s)

    def _finish_mean(self, wavelength, total, count, first_s, last_s) -> None:
        self._mean_done.add(wavelength)
        self._mean_sums.pop(wavelength, None)
        self._recent.pop(wavelength, None)
        mean = MeanReferenceImage(
            np.rint(total / count).astype(np.uint16), float(first_s), float(last_s), count
        )
        self._enqueue_critical(_MeanImageWork(int(wavelength), mean))

    def close(self, *, complete: bool = True) -> None:
        if self._closed:
            return
        if complete:
            # A recording too short to reach the start averages what it has.
            for wavelength in list(self._recent):
                if wavelength in self._mean_done:
                    continue
                pending = self._mean_sums.get(wavelength)
                if pending is not None:
                    self._finish_mean(wavelength, *pending)
                    continue
                recent = self._recent[wavelength]
                total = np.sum([image.astype(np.float64) for _t, image in recent], axis=0)
                self._finish_mean(wavelength, total, len(recent), recent[0][0], recent[-1][0])
            for wavelength in list(self._mean_sums):
                self._finish_mean(wavelength, *self._mean_sums[wavelength])
        self._enqueue_stop(_StopWork(complete=complete))
        self._thread.join()
        self._closed = True
        _unlock_spool(self._lock)
        self._lock = None
        self._raise_if_error()

    def abort(
        self,
        *,
        system_event: SystemEvent | None = None,
        invalid_time: InvalidTimeInterval | None = None,
    ) -> None:
        if self._closed:
            return
        if system_event is not None:
            self._enqueue_critical(_SystemEventWork(event=system_event))
        if invalid_time is not None:
            self._enqueue_critical(_InvalidTimeWork(interval=invalid_time))
        self.close(complete=False)

    def cleanup(self) -> None:
        if not self._closed:
            raise SpoolError("cannot clean up an open spool")
        remove_session_spool(self.path)

    def _ensure_open(self) -> None:
        self._raise_if_error()
        if self._closed:
            raise SpoolError("session spool is closed")

    def _put(self, work: _Work) -> None:
        try:
            self._queue.put(work, timeout=self._submit_timeout_s)
        except queue.Full as error:
            raise SpoolBackpressureError("bounded spool queue is full") from error
        with self._diagnostics_lock:
            self._peak_queue_depth = max(self._peak_queue_depth, self._queue.qsize())
        self._raise_if_error()

    def _enqueue_critical(self, work: _Work) -> None:
        """Queue a fault record during cleanup without losing it to prior pressure."""

        while True:
            self._raise_if_error()
            try:
                self._queue.put(work, timeout=0.1)
                with self._diagnostics_lock:
                    self._peak_queue_depth = max(
                        self._peak_queue_depth,
                        self._queue.qsize(),
                    )
                return
            except queue.Full:
                continue

    def _enqueue_stop(self, work: _StopWork) -> None:
        while True:
            self._raise_if_error()
            try:
                self._queue.put(work, timeout=0.1)
                return
            except queue.Full:
                continue

    def _raise_if_error(self) -> None:
        if self._error is not None:
            raise SpoolError("background spool writer failed") from self._error

    def _worker(self) -> None:
        frame_buffer: list[_FrameWork] = []
        ttl_path = self.path / "ttl_edges.jsonl"
        invalid_path = self.path / "invalid_times.jsonl"
        system_path = self.path / "system_events.jsonl"
        mark_path = self.path / "event_marks.jsonl"
        try:
            with (
                ttl_path.open("a", encoding="utf-8") as ttl_file,
                invalid_path.open("a", encoding="utf-8") as invalid_file,
                system_path.open("a", encoding="utf-8") as system_file,
                mark_path.open("a", encoding="utf-8") as mark_file,
            ):
                self._open_logs = (ttl_file, invalid_file, system_file, mark_file)
                while True:
                    work = self._queue.get()
                    if isinstance(work, _FrameWork):
                        frame_buffer.append(work)
                        if len(frame_buffer) >= self._chunk_size:
                            self._commit_timed_chunk(frame_buffer)
                            frame_buffer.clear()
                    elif isinstance(work, _TTLWork):
                        self._write_ttl(ttl_file, work.edge)
                    elif isinstance(work, _InvalidTimeWork):
                        self._write_invalid_time(invalid_file, work.interval)
                    elif isinstance(work, _SystemEventWork):
                        self._write_system_event(system_file, work.event)
                    elif isinstance(work, _MeanImageWork):
                        self._commit_mean_image(work.wavelength_nm, work.mean)
                    elif isinstance(work, _EventMarkWork):
                        self._write_line(mark_file, asdict(work.mark), "event_mark_count")
                    elif isinstance(work, _StartTimeWork):
                        # The rig reports UTC; keep the recording's own time zone.
                        zone = self.config.session_start_time.tzinfo
                        self.config = self.config.model_copy(
                            update={"session_start_time": work.value.astimezone(zone)}
                        )
                        _atomic_write_json(
                            self.path / "config.json", self.config.model_dump(mode="json")
                        )
                    else:
                        if frame_buffer:
                            self._commit_timed_chunk(frame_buffer)
                        self._manifest["complete"] = work.complete
                        self._write_manifest()  # syncs every log first
                        self._queue.task_done()
                        return
                    self._queue.task_done()
        except BaseException as error:
            self._error = error
        finally:
            self._open_logs = ()

    def _write_ttl(self, ttl_file: IO[str], edge: TTLEdge) -> None:
        ttl_file.write(json.dumps(asdict(edge), separators=(",", ":")) + "\n")
        ttl_file.flush()
        self._dirty_logs.add(id(ttl_file))
        self._manifest["ttl_edge_count"] = int(self._manifest["ttl_edge_count"]) + 1

    def _write_invalid_time(
        self,
        invalid_file: IO[str],
        interval: InvalidTimeInterval,
    ) -> None:
        invalid_file.write(json.dumps(asdict(interval), separators=(",", ":")) + "\n")
        invalid_file.flush()
        self._dirty_logs.add(id(invalid_file))
        self._manifest["invalid_time_count"] = int(self._manifest["invalid_time_count"]) + 1

    def _write_line(self, log_file: IO[str], record: dict, count_key: str) -> None:
        log_file.write(json.dumps(record, separators=(",", ":")) + "\n")
        log_file.flush()
        self._dirty_logs.add(id(log_file))
        self._manifest[count_key] = int(self._manifest[count_key]) + 1

    def _write_system_event(self, system_file: IO[str], event: SystemEvent) -> None:
        system_file.write(json.dumps(asdict(event), separators=(",", ":")) + "\n")
        system_file.flush()
        self._dirty_logs.add(id(system_file))
        self._manifest["system_event_count"] = int(self._manifest["system_event_count"]) + 1

    def _commit_timed_chunk(self, items: list[_FrameWork]) -> None:
        started = time.perf_counter()
        self._commit_chunk(items)
        elapsed = time.perf_counter() - started
        with self._diagnostics_lock:
            self._last_write_latency_s = elapsed
            self._maximum_write_latency_s = max(self._maximum_write_latency_s, elapsed)

    def _commit_chunk(self, items: list[_FrameWork]) -> None:
        chunk_index = int(self._manifest["chunk_count"])
        chunk_name = f"chunk_{chunk_index:06d}.npz"
        chunk_path = self.path / "chunks" / chunk_name
        temporary = chunk_path.with_suffix(".npz.tmp")
        arrays: dict[str, np.ndarray] = {
            "frame_ids": np.asarray([item.frame_id for item in items], dtype=np.uint64),
            "timestamps_s": np.asarray([item.timestamp_s for item in items], dtype=np.float64),
            "sequences": np.asarray([item.sequence for item in items], dtype=np.uint64),
            "controller_ticks_us": np.asarray(
                [item.controller_tick_us for item in items], dtype=np.uint64
            ),
            "wavelengths_nm": np.asarray([item.wavelength_nm for item in items], dtype=np.uint16),
            "commanded_voltages_v": np.asarray(
                [_or_nan(item.commanded_voltage_v) for item in items], dtype=np.float32
            ),
            "commanded_power_percent": np.asarray(
                [_or_nan(item.commanded_power_percent) for item in items], dtype=np.float32
            ),
            "camera_indices": np.asarray([item.camera_index for item in items], dtype=np.uint8),
            "wavelength_sources": np.asarray(
                [_WAVELENGTH_SOURCE_CODES[item.wavelength_source] for item in items],
                dtype=np.uint8,
            ),
            "camera_timestamps_ns": np.asarray(
                [
                    -1 if item.camera_timestamp_ns is None else item.camera_timestamp_ns
                    for item in items
                ],
                dtype=np.int64,
            ),
            "host_received_s": np.asarray(
                [item.host_received_s for item in items], dtype=np.float64
            ),
            "values": np.stack([item.values for item in items]).astype(np.float32, copy=False),
            "saturation_fractions": np.stack([item.saturation_fractions for item in items]).astype(
                np.float32, copy=False
            ),
        }
        if self.config.camera.raw_capture:
            arrays["frames"] = np.stack([item.image for item in items]).astype(
                np.uint16, copy=False
            )
        with temporary.open("wb") as stream:
            np.savez(stream, **arrays)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, chunk_path)
        checksum = _sha256(chunk_path)
        # Reference images go to disk, and into the manifest, before the index names the
        # chunk: a crash between the two used to leave an indexed frame with no recorded
        # calibration image, and the spool would not load.
        images_before = len(self._manifest["wavelength_images"])
        first_chunk = self._manifest["calibration_image"] is None
        if self._manifest["calibration_image"] is None:
            calibration = items[0].image
            if calibration is None:
                raise SpoolError("first frame image is required for calibration recovery")
            self._commit_calibration(calibration)
        for item in items:
            wavelength_key = str(item.wavelength_nm)
            if wavelength_key in self._manifest["wavelength_images"]:
                continue
            if item.image is None:
                raise SpoolError(
                    f"first {item.wavelength_nm} nm frame is required for wavelength recovery"
                )
            self._commit_wavelength_image(item.wavelength_nm, item.image)
        new_images = first_chunk or len(self._manifest["wavelength_images"]) != images_before
        if new_images:
            self._write_manifest()
            self._last_manifest_write_s = time.monotonic()
        entry = {"file": f"chunks/{chunk_name}", "count": len(items), "sha256": checksum}
        with (self.path / _CHUNK_INDEX).open("a", encoding="utf-8") as index:
            index.write(json.dumps(entry, separators=(",", ":")) + "\n")
            index.flush()
            os.fsync(index.fileno())
        self._manifest["chunk_count"] = chunk_index + 1
        self._manifest["frame_count"] = int(self._manifest["frame_count"]) + len(items)
        # The fsynced chunk index is authoritative; the manifest's counts may lag it by up
        # to a second, which recovery tolerates, so rewrite it at most once a second.
        now = time.monotonic()
        if now - self._last_manifest_write_s >= 1.0:
            self._write_manifest()
            self._last_manifest_write_s = now

    def _commit_calibration(self, image: np.ndarray) -> None:
        calibration_path = self.path / "calibration_frame.npy"
        temporary = calibration_path.with_suffix(".npy.tmp")
        with temporary.open("wb") as stream:
            np.save(stream, image.astype(np.uint16, copy=False), allow_pickle=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, calibration_path)
        self._manifest["calibration_image"] = {
            "file": calibration_path.name,
            "sha256": _sha256(calibration_path),
        }

    def _commit_wavelength_image(self, wavelength_nm: int, image: np.ndarray) -> None:
        image_path = self.path / f"wavelength_{wavelength_nm}_reference.npy"
        temporary = image_path.with_suffix(".npy.tmp")
        with temporary.open("wb") as stream:
            np.save(stream, image.astype(np.uint16, copy=False), allow_pickle=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, image_path)
        self._manifest["wavelength_images"][str(wavelength_nm)] = {
            "file": image_path.name,
            "sha256": _sha256(image_path),
        }

    def _commit_mean_image(self, wavelength_nm: int, mean: MeanReferenceImage) -> None:
        image_path = self.path / f"wavelength_{wavelength_nm}_mean.npy"
        temporary = image_path.with_suffix(".npy.tmp")
        with temporary.open("wb") as stream:
            np.save(stream, mean.image, allow_pickle=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, image_path)
        self._manifest.setdefault("mean_reference_images", {})[str(wavelength_nm)] = {
            "file": image_path.name,
            "sha256": _sha256(image_path),
            "first_s": mean.first_s,
            "last_s": mean.last_s,
            "frames": mean.frames,
        }
        self._write_manifest()

    def _write_manifest(self) -> None:
        # The manifest counts log lines, so the lines must be on disk before it is: after
        # a power loss a log shorter than its fsynced count made the whole spool fail to
        # load. Lines written after this sync are simply extra, which loading accepts.
        for log in self._open_logs:
            if id(log) in self._dirty_logs:
                log.flush()
                os.fsync(log.fileno())
        self._dirty_logs.clear()
        _atomic_write_json(self.path / "manifest.json", self._manifest)


_FRAME_FIELDS = (
    "frame_ids",
    "timestamps_s",
    "sequences",
    "controller_ticks_us",
    "wavelengths_nm",
    "commanded_voltages_v",
    "commanded_power_percent",
    "camera_indices",
    "wavelength_sources",
    "camera_timestamps_ns",
    "host_received_s",
    "values",
    "saturation_fractions",
)
_SOURCE_NAMES = np.asarray(
    [WAVELENGTH_SOURCE_NAMES[code] for code in sorted(WAVELENGTH_SOURCE_NAMES)], dtype=object
)


def _fill_frame_columns(
    data: AcquisitionData, parts: dict[str, list[np.ndarray]], config: SessionConfig
) -> None:
    """Hold every frame field as one column, and each wavelength's trace as columns.

    Per-frame Python objects took about 930 bytes per exposure, about 9 GB for a 22 h
    recording at 120 Hz; columns take under 200 bytes.
    """

    roi_count = len(config.enabled_rois)

    def joined(name: str, dtype, empty_shape=(0,)) -> np.ndarray:
        if not parts.get(name):
            return np.empty(empty_shape, dtype=dtype)
        return np.concatenate(parts[name]).astype(dtype, copy=False)

    sequences = joined("sequences", np.int64)
    timestamps = joined("timestamps_s", np.float64)
    if len(sequences):
        steps = np.diff(sequences)
        if sequences[0] < 0 or np.any(steps <= 0):
            raise SpoolError("controller sequences are not strictly increasing")
        # A gap in the controller's exposure sequence is a dropped frame, and an
        # invalid span from the frame before it (none before the first frame).
        if sequences[0] > 0:
            data.dropped_frames.append(
                DroppedFrameEvent(
                    timestamp_s=float(timestamps[0]),
                    expected_sequence=0,
                    observed_sequence=int(sequences[0]),
                    missing_count=int(sequences[0]),
                )
            )
        for index in (np.flatnonzero(steps > 1) + 1).tolist():
            expected = int(sequences[index - 1]) + 1
            observed = int(sequences[index])
            data.dropped_frames.append(
                DroppedFrameEvent(
                    timestamp_s=float(timestamps[index]),
                    expected_sequence=expected,
                    observed_sequence=observed,
                    missing_count=observed - expected,
                )
            )
            data.invalid_times.append(
                InvalidTimeInterval(
                    start_time_s=float(timestamps[index - 1]),
                    stop_time_s=float(timestamps[index]),
                    reason=f"missing {observed - expected} controller exposure record(s)",
                    source_event="controller_sequence_gap",
                )
            )
    frame_ids = joined("frame_ids", np.int64)
    ticks = joined("controller_ticks_us", np.int64)
    wavelengths = joined("wavelengths_nm", np.int64)
    values = joined("values", np.float32, (0, roi_count))
    saturation = joined("saturation_fractions", np.float32, (0, roi_count))
    codes = joined("wavelength_sources", np.int64)
    count = len(frame_ids)
    data.frame_ids = Column(frame_ids)
    data.frame_timestamps_s = Column(timestamps)
    data.frame_sequences = Column(sequences)
    data.frame_ticks_us = Column(ticks)
    data.frame_wavelengths_nm = Column(wavelengths)
    data.frame_commanded_voltages_v = Column(joined("commanded_voltages_v", np.float64))
    data.frame_commanded_power_percent = Column(joined("commanded_power_percent", np.float64))
    data.frame_camera_indices = Column(joined("camera_indices", np.int64))
    if np.any((codes < 0) | (codes >= len(_SOURCE_NAMES))):
        raise SpoolError("spool holds an unknown wavelength source code")
    data.frame_wavelength_sources = Column(_SOURCE_NAMES[codes])
    data.frame_camera_timestamps_ns = Column(joined("camera_timestamps_ns", np.int64))
    data.frame_host_received_s = Column(joined("host_received_s", np.float64))
    data.frame_saturation_fractions = Column(saturation)
    data.frame_saved_indices = Column(
        np.arange(count, dtype=np.int64)
        if config.camera.raw_capture
        else np.full(count, -1, dtype=np.int64)
    )
    for value in np.unique(wavelengths).tolist():
        wavelength = Wavelength(value)
        selected = wavelengths == value
        data.traces[wavelength] = TraceColumns(
            wavelength,
            timestamps_s=timestamps[selected],
            frame_ids=frame_ids[selected],
            sequences=sequences[selected],
            controller_ticks_us=ticks[selected],
            values=values[selected],
            saturation_fractions=saturation[selected],
        )


def load_session_spool(path: Path, *, salvage: bool = False) -> LoadedSpool:
    """Load and checksum all committed chunks, including an incomplete spool.

    Normally any damaged chunk refuses the whole spool. With ``salvage`` a chunk that
    fails its checksum or cannot be read is left out instead: the time it covered is
    marked invalid (by the sequence gap it leaves, or a ``spool_chunk_skipped`` interval
    for a final chunk), a ``spool_chunk_skipped`` system event names it, and
    ``skipped_chunks`` lists it, so the loss is recorded rather than hidden.
    """

    path = path.expanduser().resolve()
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    schema_version = int(manifest.get("schema_version", -1))
    if schema_version not in _SUPPORTED_SPOOL_SCHEMA_VERSIONS:
        raise SpoolError("unsupported spool schema version")
    config = SessionConfig.model_validate_json((path / "config.json").read_text(encoding="utf-8"))
    data = AcquisitionData()
    raw_chunk_paths: list[Path] = []
    first_frame: np.ndarray | None = None
    last_frame: np.ndarray | None = None
    channel_voltages = {
        int(channel.wavelength_nm): float(channel.voltage_v or 0.0)
        for channel in config.enabled_channels
    }
    parts: dict[str, list[np.ndarray]] = {}
    loaded_frames = 0
    skipped: list[tuple[int, str, int, str]] = []  # (frames before, file, count, reason)
    entries = _chunk_entries(path, manifest, schema_version)
    unindexed = _unindexed_chunk_entries(path, entries) if schema_version >= 4 else []
    spool_notices: list[tuple[str, str]] = []  # (kind, detail), stamped once frames load
    for entry in entries + unindexed:
        chunk_path = path / entry["file"]
        try:
            if entry.get("unindexed") and not entry["follows_index"]:
                raise SpoolError("it does not follow the indexed chunks")
            chunk, chunk_frames = _read_chunk(chunk_path, entry, config.camera.raw_capture)
        except (SpoolError, OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
            if entry.get("unindexed"):
                spool_notices.append(
                    (
                        "spool_unindexed_chunk",
                        f"spool chunk {chunk_path.name} was written but never indexed, and "
                        f"it was not loaded, so its frames are lost: {error}",
                    )
                )
                continue
            if not salvage:
                raise
            skipped.append((loaded_frames, chunk_path.name, int(entry["count"]), str(error)))
            continue
        if entry.get("unindexed"):
            spool_notices.append(
                (
                    "spool_unindexed_chunk_recovered",
                    f"spool chunk {chunk_path.name} was written but the crash came before "
                    f"its index line; its {len(chunk['frame_ids'])} frame(s) were recovered "
                    "without a recorded checksum",
                )
            )
        count = len(chunk["frame_ids"])
        loaded_frames += count
        if chunk_frames is not None:
            raw_chunk_paths.append(chunk_path)
            if first_frame is None:
                first_frame = chunk_frames[0]
            last_frame = chunk_frames[1]
        if schema_version < 2:
            chunk["commanded_voltages_v"] = np.asarray(
                [channel_voltages[int(w)] for w in chunk["wavelengths_nm"]], dtype=np.float64
            )
            chunk["host_received_s"] = chunk["timestamps_s"]
        if schema_version < 3:
            chunk["commanded_power_percent"] = np.full(count, np.nan)
            chunk["camera_indices"] = np.ones(count, dtype=np.int64)
            chunk["wavelength_sources"] = np.full(
                count, WAVELENGTH_SOURCE_CODES["controller"], dtype=np.uint8
            )
            chunk["camera_timestamps_ns"] = np.full(count, -1, dtype=np.int64)
        for name in _FRAME_FIELDS:
            parts.setdefault(name, []).append(chunk[name])
    _fill_frame_columns(data, parts, config)
    complete = bool(manifest["complete"])
    data.ttl_edges.extend(
        TTLEdge(**record) for record in _log_records(path / "ttl_edges.jsonl", complete)
    )
    invalid_records = _log_records(path / "invalid_times.jsonl", complete)
    data.invalid_times.extend(InvalidTimeInterval(**record) for record in invalid_records)
    explicit_invalid_count = len(invalid_records)
    data.system_events.extend(
        SystemEvent(**record) for record in _log_records(path / "system_events.jsonl", complete)
    )
    if schema_version >= 5:
        data.event_marks.extend(
            EventMark(**record) for record in _log_records(path / "event_marks.jsonl", complete)
        )

    if schema_version >= 2:
        provenance_document = json.loads(
            (path / "runtime_provenance.json").read_text(encoding="utf-8")
        )
        data.runtime_provenance = RuntimeProvenance.from_document(provenance_document)
    else:
        data.runtime_provenance = capture_runtime_provenance(
            adapter_name="legacy_spool_v1",
            adapter_version="0.1.6-or-earlier",
            protocol_version="missing_per_frame_host_receipt_and_intensity_provenance",
        )
        if data.frame_timestamps_s:
            data.invalid_times.append(
                InvalidTimeInterval(
                    start_time_s=data.frame_timestamps_s[0],
                    stop_time_s=data.frame_timestamps_s[-1],
                    reason=(
                        "legacy spool schema v1 did not persist actual per-frame commanded "
                        "voltage or host-receipt time"
                    ),
                    source_event="legacy_spool_schema_v1",
                )
            )

    calibration_entry = manifest.get("calibration_image")
    if calibration_entry:
        calibration_path = path / calibration_entry["file"]
        if _sha256(calibration_path) != calibration_entry["sha256"]:
            raise SpoolError("calibration image checksum mismatch")
        calibration_image = np.load(calibration_path, allow_pickle=False)
    elif data.frame_ids and (path / "calibration_frame.npy").exists():
        # Spools written before 0.4.62 indexed a chunk before recording its calibration
        # image, so a crash between the two left the image on disk but not in the
        # manifest. The image was fsynced before it was renamed into place.
        calibration_image = np.load(path / "calibration_frame.npy", allow_pickle=False)
        spool_notices.append(
            (
                "spool_reference_unverified",
                "the calibration image was written but the crash came before the manifest "
                "recorded it; it was recovered without a recorded checksum",
            )
        )
    else:
        raise SpoolError("spool has no committed calibration image")
    wavelength_images: dict[Wavelength, np.ndarray] = {}
    for wavelength_text, image_entry in manifest.get("wavelength_images", {}).items():
        wavelength = Wavelength(int(wavelength_text))
        image_path = path / image_entry["file"]
        if _sha256(image_path) != image_entry["sha256"]:
            raise SpoolError(f"{int(wavelength)} nm reference image checksum mismatch")
        wavelength_images[wavelength] = np.load(image_path, allow_pickle=False)
    for image_path in sorted(path.glob("wavelength_*_reference.npy")):
        wavelength_text = image_path.name.split("_")[1]
        if not wavelength_text.isdigit() or wavelength_text in manifest.get(
            "wavelength_images", {}
        ):
            continue
        if int(wavelength_text) not in {int(w) for w in data.frame_wavelengths_nm}:
            continue
        wavelength_images[Wavelength(int(wavelength_text))] = np.load(
            image_path, allow_pickle=False
        )
        spool_notices.append(
            (
                "spool_reference_unverified",
                f"the {wavelength_text} nm reference image was written but the crash came "
                "before the manifest recorded it; it was recovered without a recorded "
                "checksum",
            )
        )
    for partial in sorted((path / "chunks").glob("*.npz.tmp")):
        spool_notices.append(
            (
                "spool_partial_chunk",
                f"spool chunk {partial.name} was still being written when the recording "
                "was interrupted; the frames it held are lost",
            )
        )
    for wavelength_text, entry in manifest.get("mean_reference_images", {}).items():
        mean_path = path / entry["file"]
        if _sha256(mean_path) != entry["sha256"]:
            raise SpoolError(f"{wavelength_text} nm mean reference image checksum mismatch")
        data.mean_reference_images[Wavelength(int(wavelength_text))] = MeanReferenceImage(
            np.load(mean_path, allow_pickle=False),
            float(entry["first_s"]),
            float(entry["last_s"]),
            int(entry["frames"]),
        )
    if not wavelength_images and data.frame_wavelengths_nm:
        wavelength_images[Wavelength(data.frame_wavelengths_nm[0])] = calibration_image.copy()
    frames = None
    if raw_chunk_paths:
        if first_frame is None or last_frame is None:
            raise SpoolError("raw spool has no readable frame endpoints")
        chunk_paths = tuple(raw_chunk_paths)

        def iter_frames() -> Iterator[np.ndarray]:
            for raw_chunk_path in chunk_paths:
                with np.load(raw_chunk_path, allow_pickle=False) as chunk:
                    for frame in chunk["frames"]:
                        yield frame.astype(np.uint16, copy=True)

        frames = FrameStream(
            count=len(data.frame_ids),
            frame_shape=(config.camera.height_px, config.camera.width_px),
            iterator_factory=iter_frames,
            first_frame=first_frame,
            last_frame=last_frame,
        )
    indexed_frames = len(data.frame_ids) + sum(count for _at, _name, count, _why in skipped)
    if schema_version >= 4:
        # A crash between the index append and the manifest rewrite leaves the index one
        # chunk ahead; the checksummed index is authoritative.
        if indexed_frames < manifest["frame_count"]:
            raise SpoolError("chunk index is missing frames the manifest recorded")
    elif indexed_frames != manifest["frame_count"]:
        raise SpoolError("manifest frame count does not match committed chunks")
    # A complete spool must match its manifest exactly. An interrupted one may hold
    # log lines written after the last manifest update; fewer means lines were lost.
    shortfalls: list[str] = []
    for observed, expected, what, name in (
        (
            len(data.ttl_edges),
            int(manifest["ttl_edge_count"]),
            "TTL count does not match edge log",
            "TTL edges",
        ),
        (
            explicit_invalid_count,
            int(manifest.get("invalid_time_count", 0)),
            "invalid-time count does not match interval log",
            "invalid intervals",
        ),
        (
            len(data.system_events),
            int(manifest.get("system_event_count", 0)),
            "system-event count does not match event log",
            "system events",
        ),
        (
            len(data.event_marks),
            int(manifest.get("event_mark_count", 0)),
            "event-mark count does not match mark log",
            "event marks",
        ),
    ):
        if complete and observed != expected:
            raise SpoolError(f"manifest {what}")
        if observed < expected:
            # Only an interrupted spool gets here: lines the manifest counted were lost
            # with the crash (spools before 0.4.12 synced their logs only at stop). Keep
            # every frame recoverable and say what is missing rather than refuse it.
            shortfalls.append(f"{expected - observed} of {expected} {name}")
    _mark_skipped_chunks(data, skipped)  # after the counts, which cover the logs only
    notice_time_s = data.frame_timestamps_s[-1] if data.frame_timestamps_s else 0.0
    data.system_events.extend(
        SystemEvent(notice_time_s, kind, detail) for kind, detail in spool_notices
    )
    if any(kind == "spool_partial_chunk" for kind, _detail in spool_notices):
        data.invalid_times.append(
            InvalidTimeInterval(
                start_time_s=notice_time_s,
                stop_time_s=notice_time_s,
                reason="frames after this time were lost in a partly written spool chunk",
                source_event="spool_partial_chunk",
            )
        )
    if shortfalls:
        data.system_events.append(
            SystemEvent(
                data.frame_timestamps_s[-1] if data.frame_timestamps_s else 0.0,
                "spool_log_shortfall",
                "the interrupted recording lost log lines its manifest had counted: "
                + "; ".join(shortfalls),
            )
        )
    return LoadedSpool(
        path=path,
        config=config,
        data=data,
        frames=frames,
        calibration_image=calibration_image,
        wavelength_images=wavelength_images,
        complete=bool(manifest["complete"]),
        schema_version=schema_version,
        skipped_chunks=tuple(name for _at, name, _count, _why in skipped),
    )


def _read_chunk(
    chunk_path: Path, entry: dict, raw_capture: bool
) -> tuple[dict[str, np.ndarray], tuple[np.ndarray, np.ndarray] | None]:
    """One checksummed chunk's columns and, with raw capture, its first and last frames."""

    if entry["sha256"] is not None and _sha256(chunk_path) != entry["sha256"]:
        raise SpoolError(f"spool chunk checksum mismatch: {chunk_path.name}")
    endpoints = None
    with np.load(chunk_path, allow_pickle=False) as npz:
        # Read each array once: an NpzFile lookup unpacks its array again every time,
        # and looking fields up per frame took minutes for an hour-long recording.
        chunk = {name: npz[name] for name in npz.files if name != "frames"}
        if entry["count"] is not None and len(chunk["frame_ids"]) != entry["count"]:
            raise SpoolError(f"spool chunk count mismatch: {chunk_path.name}")
        if entry.get("unindexed") and any(name not in chunk for name in _FRAME_FIELDS):
            raise SpoolError(f"spool chunk is missing columns: {chunk_path.name}")
        if raw_capture:
            frames = npz["frames"]
            endpoints = (
                frames[0].astype(np.uint16, copy=True),
                frames[-1].astype(np.uint16, copy=True),
            )
    return chunk, endpoints


def _mark_skipped_chunks(data: AcquisitionData, skipped: list[tuple[int, str, int, str]]) -> None:
    times = data.frame_timestamps_s
    for frames_before, name, count, reason in skipped:
        start_s = times[frames_before - 1] if frames_before > 0 and times else 0.0
        detail = f"damaged spool chunk {name} ({count} frame(s)) was skipped: {reason}"
        data.system_events.append(SystemEvent(start_s, "spool_chunk_skipped", detail))
        if frames_before < len(times):
            # Frames follow, so the sequence gap already has its invalid interval.
            continue
        data.invalid_times.append(
            InvalidTimeInterval(
                start_time_s=start_s,
                stop_time_s=start_s,
                reason=detail,
                source_event="spool_chunk_skipped",
            )
        )


def _log_records(path: Path, complete: bool) -> list[dict]:
    """Read a JSON-lines log; an interrupted spool may end in one torn line."""

    if not path.exists():
        return []
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line]
    records = []
    for number, line in enumerate(lines):
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            if not complete and number == len(lines) - 1:
                break
            raise SpoolError(f"{path.name} line {number + 1} is corrupt") from None
    return records


def _chunk_entries(path: Path, manifest: dict, schema_version: int) -> list[dict]:
    if schema_version < 4:
        return list(manifest["chunks"])
    index_path = path / _CHUNK_INDEX
    if not index_path.exists():
        return []
    entries = []
    lines = index_path.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(lines):
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            if number == len(lines) - 1:
                break  # a torn final line from a crash mid-append
            raise SpoolError(f"chunk index line {number + 1} is corrupt") from None
    return entries


def _unindexed_chunk_entries(path: Path, entries: list[dict]) -> list[dict]:
    """Chunk files on disk that the index does not name, in write order.

    A chunk is fsynced and renamed into place before its index line is appended, so a
    crash between the two (or mid-append) leaves a complete chunk the index never
    names. Loading used to ignore it without a word.
    """

    named = {Path(entry["file"]).name for entry in entries}
    following = f"chunk_{len(entries):06d}.npz"
    return [
        {
            "file": f"chunks/{chunk.name}",
            "count": None,
            "sha256": None,
            "unindexed": True,
            # Only the chunk straight after the indexed ones continues the recording.
            "follows_index": chunk.name == following,
        }
        for chunk in sorted((path / "chunks").glob("chunk_*.npz"))
        if chunk.name not in named
    ]


_LOCK_NAME = "writer.lock"


def _lock_spool(path: Path, *, create: bool) -> IO[bytes] | None:
    """Take the spool's exclusive OS lock; None if another writer holds it.

    The operating system releases the lock if the process dies, so a crashed recording
    never leaves its spool looking busy.
    """

    handle = (path / _LOCK_NAME).open("a+b" if create else "r+b")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def _unlock_spool(handle: IO[bytes] | None) -> None:
    if handle is None:
        return
    with suppress(OSError):
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    handle.close()


def spool_in_use(path: Path) -> bool:
    """Whether a DBF writer is still recording into this spool (it holds the lock)."""

    resolved = path.expanduser().resolve()
    if not (resolved / _LOCK_NAME).is_file():
        return False  # written before 0.4.28, or not a spool
    try:
        handle = _lock_spool(resolved, create=False)
    except OSError:
        return False
    if handle is None:
        return True
    _unlock_spool(handle)
    return False


def remove_session_spool(path: Path) -> None:
    """Remove only a recognizable session spool after successful recovery/finalization."""

    resolved = path.expanduser().resolve()
    if spool_in_use(resolved):
        raise SpoolError(f"refusing to remove a spool that is still being recorded: {resolved}")
    manifest_path = resolved / "manifest.json"
    config_path = resolved / "config.json"
    if (
        resolved.name.endswith(".photometry-spool")
        and manifest_path.is_file()
        and config_path.is_file()
    ):
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("schema_version") in _SUPPORTED_SPOOL_SCHEMA_VERSIONS:
            shutil.rmtree(resolved)
            return
    raise SpoolError(f"refusing to remove unrecognized spool path: {resolved}")


def _or_nan(value: float | None) -> float:
    return float("nan") if value is None else float(value)


def _atomic_write_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
