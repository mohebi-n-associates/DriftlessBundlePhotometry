"""Explicit recovery of committed acquisition spools into canonical NWB files."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from .nwb import NWBWriteReport, recover_or_resume_session_nwbs
from .session_folder import session_log_text, without_session_folder, write_session_artifacts
from .spool import SpoolError, load_session_spool, remove_session_spool, spool_in_use


@dataclass(frozen=True, slots=True)
class SpoolInspection:
    """Validated summary shown before a recovery mutates canonical outputs."""

    path: Path
    session_id: str
    schema_version: int
    acquisition_complete: bool
    frame_count: int
    trace_sample_count: int
    ttl_edge_count: int
    invalid_time_count: int
    system_event_count: int
    roi_file_count: int


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    """Result of validating and finalizing all committed spool records."""

    nwbs: tuple[NWBWriteReport, ...]
    spool_path: Path
    acquisition_was_complete: bool
    spool_removed: bool
    inspection: SpoolInspection
    reused_existing_outputs: bool
    skipped_chunks: tuple[str, ...] = ()
    """Damaged chunks a salvage recovery left out (each marked invalid in the NWB)."""

    @property
    def nwb(self) -> NWBWriteReport:
        """Return the first ROI report for compatibility with single-ROI callers."""

        return self.nwbs[0]


def inspect_session_spool(path: Path) -> SpoolInspection:
    """Checksum and summarize committed records without creating or removing files."""

    loaded = load_session_spool(path)
    return SpoolInspection(
        path=loaded.path,
        session_id=loaded.config.session_id,
        schema_version=loaded.schema_version,
        acquisition_complete=loaded.complete,
        frame_count=len(loaded.data.frame_ids),
        trace_sample_count=sum(len(samples) for samples in loaded.data.traces.values()),
        ttl_edge_count=len(loaded.data.ttl_edges),
        invalid_time_count=len(loaded.data.invalid_times),
        system_event_count=len(loaded.data.system_events),
        roi_file_count=len(loaded.config.enabled_rois),
    )


def discover_session_spools(
    root: Path,
    *,
    incomplete_only: bool = False,
    on_error: Callable[[Path, Exception], None] | None = None,
) -> tuple[SpoolInspection, ...]:
    """Inspect explicitly suffixed spools under ``root`` and its older recording folders."""

    resolved = root.expanduser().resolve()
    if not resolved.is_dir():
        raise NotADirectoryError(f"spool discovery root is not a directory: {resolved}")
    inspections = []
    for candidate in session_spool_candidates(resolved):
        if not candidate.is_dir() or spool_in_use(candidate):
            continue  # a spool still being recorded is not interrupted
        try:
            inspection = inspect_session_spool(candidate)
        except Exception as error:
            # One damaged spool must not hide the others; the caller decides.
            if on_error is None:
                raise
            on_error(candidate, error)
            continue
        if not incomplete_only or not inspection.acquisition_complete:
            inspections.append(inspection)
    return tuple(inspections)


def recover_session_spool(
    path: Path, *, keep_spool: bool = False, salvage: bool = False
) -> RecoveryReport:
    """Recover complete or interrupted committed chunks and validate the resulting NWB.

    The spool is removed only after every ROI NWB has passed the full finalization
    gate. An incomplete acquisition remains explicitly marked in each NWB lifecycle
    event table. With ``salvage``, damaged chunks are skipped and marked invalid (see
    ``load_session_spool``); the spool is then always kept, since it still holds them.
    """

    if spool_in_use(path):
        raise SpoolError(
            f"this recording is still being written by DBF and cannot be recovered: {path}"
        )
    loaded = load_session_spool(path, salvage=salvage)
    if loaded.skipped_chunks:
        keep_spool = True
    # A spool from before 0.4.4 sits in <root>/<session ID>/; recover it under the root.
    recorded_by = (
        loaded.data.runtime_provenance.application_version
        if loaded.schema_version >= 2 and loaded.data.runtime_provenance is not None
        else "0.1.6"  # schema 1 spools came from 0.1.6 or earlier
    )
    loaded = replace(loaded, config=without_session_folder(loaded.config, recorded_by))
    inspection = SpoolInspection(
        path=loaded.path,
        session_id=loaded.config.session_id,
        schema_version=loaded.schema_version,
        acquisition_complete=loaded.complete,
        frame_count=len(loaded.data.frame_ids),
        trace_sample_count=sum(len(samples) for samples in loaded.data.traces.values()),
        ttl_edge_count=len(loaded.data.ttl_edges),
        invalid_time_count=len(loaded.data.invalid_times),
        system_event_count=len(loaded.data.system_events),
        roi_file_count=len(loaded.config.enabled_rois),
    )
    recovery_event = (
        "spool_recovered_complete" if loaded.complete else "spool_recovered_incomplete_acquisition"
    )
    if not loaded.data.session_log:
        loaded.data.session_log = session_log_text(loaded.config, loaded.data)
    reports, reused_existing_outputs = recover_or_resume_session_nwbs(
        loaded.config,
        loaded.data,
        frames=loaded.frames,
        calibration_image=loaded.calibration_image,
        wavelength_images=loaded.wavelength_images,
        additional_system_events=(recovery_event,),
    )
    write_session_artifacts(
        loaded.config,
        loaded.data,
        nwb_paths=tuple(report.path for report in reports),
        wavelength_images=loaded.wavelength_images,
    )
    if not keep_spool:
        remove_session_spool(loaded.path)
    return RecoveryReport(
        nwbs=reports,
        spool_path=loaded.path,
        acquisition_was_complete=loaded.complete,
        spool_removed=not keep_spool,
        inspection=inspection,
        reused_existing_outputs=reused_existing_outputs,
        skipped_chunks=loaded.skipped_chunks,
    )


def session_spool_candidates(root: Path) -> list[Path]:
    """Spools directly under ``root``, or in a pre-0.4.4 recording folder."""

    found = set(root.glob("*.photometry-spool"))
    # Only an old recording folder's own spool (<id>/<id>.photometry-spool), never
    # arbitrary nested directories.
    found |= {
        spool
        for spool in root.glob("*/*.photometry-spool")
        if spool.parent.name == spool.name.removesuffix(".photometry-spool")
    }
    return sorted(found)
