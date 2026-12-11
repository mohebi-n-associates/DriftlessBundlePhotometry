"""Conservative storage estimates and acquisition preflight checks."""

from __future__ import annotations

import math
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from driftless_photometry.config import SessionConfig

_DEFAULT_RESERVE_BYTES = 64 * 1024 * 1024
_NWB_AND_SPOOL_OVERHEAD_FACTOR = 2.5
_FRAME_METADATA_BYTES = 128


class InsufficientStorageError(RuntimeError):
    """The output volume does not have enough conservative free space."""


@dataclass(frozen=True, slots=True)
class StorageCapacity:
    """Storage required by a planned acquisition and available on its volume."""

    estimated_frame_count: int
    estimated_session_bytes: int
    required_free_bytes: int
    available_bytes: int
    checked_path: Path


def estimate_session_bytes(config: SessionConfig, duration_s: float) -> tuple[int, int]:
    """Return conservative frame count and spool-plus-NWB byte estimate."""

    if duration_s <= 0:
        raise ValueError("duration_s must be positive")
    frame_count = math.ceil(config.camera.requested_fps * duration_s)
    roi_trace_bytes = len(config.enabled_rois) * 8
    roi_file_count = len(config.enabled_rois)
    # Shared exposure/timing metadata is copied to every independently useful NWB,
    # even for trace-only recordings. Include both spool and all ROI outputs.
    per_frame = _FRAME_METADATA_BYTES * (1 + roi_file_count) + roi_trace_bytes * 2
    if config.camera.raw_capture:
        # Raw frames exist once in the spool and once in every independently useful ROI NWB.
        per_frame += config.camera.width_px * config.camera.height_px * 2 * (1 + roi_file_count)
    estimated = math.ceil(frame_count * per_frame * _NWB_AND_SPOOL_OVERHEAD_FACTOR)
    return frame_count, estimated + _reference_image_bytes(config)


def _reference_image_bytes(config: SessionConfig) -> int:
    """Every still image a session writes, at its uncompressed size (an upper bound).

    Per wavelength, each ROI's NWB holds the raw and mean reference (uint16) and four RGB
    views (fixed-scale and auto-contrast maps and overlays), and holds one calibration
    frame. The spool keeps the calibration frame and each wavelength's raw and mean
    reference, and every animal folder gets one RGB PNG map per wavelength. Before
    0.4.31 only one uint16 image per wavelength per file was counted.
    """

    pixels = config.camera.width_px * config.camera.height_px
    wavelengths = len(config.enabled_channels)
    roi_files = len(config.enabled_rois)
    animals = len({roi.animal_id for roi in config.enabled_rois})
    spool = (1 + 2 * wavelengths) * 2
    per_nwb = 2 + wavelengths * (2 * 2 + 4 * 3)
    pngs = animals * wavelengths * 3
    return pixels * (spool + roi_files * per_nwb + pngs)


def check_storage_capacity(
    config: SessionConfig,
    duration_s: float,
    *,
    reserve_bytes: int = _DEFAULT_RESERVE_BYTES,
    disk_usage: Callable[[Path], shutil._ntuple_diskusage] = shutil.disk_usage,
) -> StorageCapacity:
    """Reject acquisition before arming when conservative free space is insufficient."""

    if reserve_bytes < 0:
        raise ValueError("reserve_bytes must be non-negative")
    checked_path = _nearest_existing_parent(config.output_directory)
    frame_count, estimated_bytes = estimate_session_bytes(config, duration_s)
    available_bytes = disk_usage(checked_path).free
    required_bytes = estimated_bytes + reserve_bytes
    capacity = StorageCapacity(
        estimated_frame_count=frame_count,
        estimated_session_bytes=estimated_bytes,
        required_free_bytes=required_bytes,
        available_bytes=available_bytes,
        checked_path=checked_path,
    )
    if available_bytes < required_bytes:
        raise InsufficientStorageError(
            "insufficient storage for acquisition: "
            f"need {required_bytes:,} free bytes including reserve, "
            f"found {available_bytes:,} on {checked_path}"
        )
    return capacity


def _nearest_existing_parent(path: Path) -> Path:
    candidate = path.expanduser().resolve()
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            raise FileNotFoundError(f"no existing parent for output path: {path}")
        candidate = parent
    if not candidate.is_dir():
        candidate = candidate.parent
    return candidate
