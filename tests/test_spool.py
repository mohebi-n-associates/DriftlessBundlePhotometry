import dataclasses
import hashlib
import json
import threading
from pathlib import Path

import numpy as np
import pytest

from driftless_photometry.config import CUSTOM_PROFILE, demo_config
from driftless_photometry.domain import (
    EventMark,
    ExposureRecord,
    FramePacket,
    InvalidTimeInterval,
    SystemEvent,
    TraceSample,
    TTLEdge,
)
from driftless_photometry.provenance import RuntimeProvenance
from driftless_photometry.storage import (
    SessionSpool,
    SpoolBackpressureError,
    SpoolError,
    load_session_spool,
)


def _submit_frames(spool: SessionSpool, count: int) -> list[np.ndarray]:
    images = []
    for index in range(count):
        image = _submit_frame(spool, index)
        images.append(image)
    return images


def _submit_frame(spool: SessionSpool, index: int) -> np.ndarray:
    wavelength = list(CUSTOM_PROFILE.wavelengths)[index % 3]
    image = np.full((24, 32), index + 10, dtype=np.uint16)
    exposure = ExposureRecord(
        index,
        index * 0.1,
        index * 100_000,
        wavelength,
        0.5 + index * 0.1,
    )
    packet = FramePacket(index + 1, image, exposure, index * 0.1 + 0.001)
    sample = TraceSample(
        timestamp_s=index * 0.1,
        frame_id=index + 1,
        sequence=index,
        controller_tick_us=index * 100_000,
        wavelength_nm=wavelength,
        values=np.asarray([100 + index, 200 + index], dtype=np.float32),
        saturation_fractions=np.asarray([index / 100, (index + 1) / 100], dtype=np.float32),
    )
    spool.submit_frame(packet, sample)
    return image


@pytest.mark.parametrize("raw_capture", [False, True])
def test_spool_commits_and_round_trips(tmp_path: Path, raw_capture: bool) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=raw_capture,
        width_px=32,
        height_px=24,
    )
    provenance = RuntimeProvenance(
        application_version="test-application",
        python_version="test-python",
        operating_system="test-os",
        adapter_name="test-adapter",
        adapter_version="4",
        protocol_version="test-protocol-v5",
        dependencies=(("numpy", "test-version"),),
    )
    spool = SessionSpool(
        config,
        chunk_size=2,
        queue_size=4,
        # A small queue, but not a backpressure test: slow CI disks may take seconds.
        submit_timeout_s=30.0,
        runtime_provenance=provenance,
    )
    images = _submit_frames(spool, 5)
    spool.submit_ttl(TTLEdge(0.1, 100_000, 1, "behavior_1", "rising", True, 1))
    interval = InvalidTimeInterval(0.1, 0.2, "test interval", "test_fault")
    spool.submit_invalid_time(interval)
    spool.close()

    loaded = load_session_spool(spool.path)
    assert loaded.complete is True
    assert loaded.config == config
    assert loaded.data.frame_ids == [1, 2, 3, 4, 5]
    assert len(loaded.data.ttl_edges) == 1
    assert loaded.data.invalid_times == [interval]
    assert loaded.data.runtime_provenance == provenance
    np.testing.assert_allclose(
        loaded.data.frame_commanded_voltages_v,
        [0.5, 0.6, 0.7, 0.8, 0.9],
    )
    np.testing.assert_allclose(
        loaded.data.frame_host_received_s,
        [0.001, 0.101, 0.201, 0.301, 0.401],
    )
    np.testing.assert_allclose(
        np.stack(loaded.data.frame_saturation_fractions),
        [[0.00, 0.01], [0.01, 0.02], [0.02, 0.03], [0.03, 0.04], [0.04, 0.05]],
    )
    np.testing.assert_array_equal(loaded.calibration_image, images[0])
    assert set(loaded.wavelength_images) == set(CUSTOM_PROFILE.wavelengths)
    for index, wavelength in enumerate(CUSTOM_PROFILE.wavelengths):
        np.testing.assert_array_equal(loaded.wavelength_images[wavelength], images[index])
    if raw_capture:
        assert loaded.frames is not None
        np.testing.assert_array_equal(loaded.frames.to_array(), np.stack(images))
        assert loaded.data.frame_saved_indices == [0, 1, 2, 3, 4]
    else:
        assert loaded.frames is None
        assert loaded.data.frame_saved_indices == [-1] * 5

    spool.cleanup()
    assert not spool.path.exists()


def test_spool_detects_corrupted_committed_chunk(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=True,
        width_px=32,
        height_px=24,
    )
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 2)
    spool.close()
    chunk = next((spool.path / "chunks").glob("*.npz"))
    with chunk.open("ab") as stream:
        stream.write(b"corrupt")
    with pytest.raises(SpoolError, match="checksum mismatch"):
        load_session_spool(spool.path)


def test_salvage_skips_a_damaged_chunk_and_marks_its_time_invalid(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=2, raw_capture=True, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 6)
    spool.close()
    damaged = sorted((spool.path / "chunks").glob("*.npz"))[1]  # frames 3 and 4
    with damaged.open("ab") as stream:
        stream.write(b"corrupt")

    with pytest.raises(SpoolError, match="checksum mismatch"):
        load_session_spool(spool.path)  # still refused unless salvage is asked for
    loaded = load_session_spool(spool.path, salvage=True)

    assert loaded.skipped_chunks == (damaged.name,)
    assert loaded.data.frame_ids == [1, 2, 5, 6]
    assert loaded.frames is not None and loaded.frames.count == 4
    (interval,) = loaded.data.invalid_times  # the sequence gap the chunk leaves
    assert (interval.start_time_s, interval.stop_time_s) == pytest.approx((0.1, 0.4))
    (event,) = [e for e in loaded.data.system_events if e.event == "spool_chunk_skipped"]
    assert damaged.name in event.detail


def test_spool_detects_corrupted_wavelength_reference(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=False,
        width_px=32,
        height_px=24,
    )
    spool = SessionSpool(config, chunk_size=3)
    _submit_frames(spool, 3)
    spool.close()
    reference = spool.path / "wavelength_470_reference.npy"
    with reference.open("ab") as stream:
        stream.write(b"corrupt")

    with pytest.raises(SpoolError, match="470 nm reference image checksum mismatch"):
        load_session_spool(spool.path)


def test_aborted_spool_remains_recoverable(tmp_path: Path) -> None:
    config = demo_config(
        tmp_path,
        fiber_count=2,
        raw_capture=False,
        width_px=32,
        height_px=24,
    )
    spool = SessionSpool(config, chunk_size=4)
    _submit_frames(spool, 3)
    spool.abort()
    loaded = load_session_spool(spool.path)
    assert loaded.complete is False
    assert loaded.data.frame_ids == [1, 2, 3]


def test_legacy_v1_spool_is_recoverable_with_missing_provenance_marked(
    tmp_path: Path,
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

    manifest_path = spool.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["chunks"] = _move_index_into_manifest(spool.path)
    for entry in manifest["chunks"]:
        chunk_path = spool.path / entry["file"]
        with np.load(chunk_path, allow_pickle=False) as chunk:
            legacy_arrays = {
                name: chunk[name].copy()
                for name in chunk.files
                if name not in {"commanded_voltages_v", "host_received_s"}
            }
        with chunk_path.open("wb") as stream:
            np.savez(stream, **legacy_arrays)
        entry["sha256"] = hashlib.sha256(chunk_path.read_bytes()).hexdigest()
    manifest["schema_version"] = 1
    manifest.pop("invalid_time_count")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (spool.path / "runtime_provenance.json").unlink()

    loaded = load_session_spool(spool.path)

    assert loaded.schema_version == 1
    assert loaded.data.frame_commanded_voltages_v == [1.0, 1.0, 1.0]
    assert loaded.data.frame_host_received_s == loaded.data.frame_timestamps_s
    assert loaded.data.runtime_provenance is not None
    assert loaded.data.runtime_provenance.adapter_name == "legacy_spool_v1"
    assert loaded.data.invalid_times[-1].source_event == "legacy_spool_schema_v1"


def test_background_writer_failure_is_surfaced_and_spool_is_preserved(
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
    spool = SessionSpool(config, chunk_size=1, queue_size=2)

    def fail_chunk(items) -> None:
        del items
        raise OSError("simulated spool disk failure")

    monkeypatch.setattr(spool, "_commit_chunk", fail_chunk)
    with pytest.raises(SpoolError, match="background spool writer failed"):
        _submit_frames(spool, 1)
        spool.close()
    assert spool.path.exists()
    assert (spool.path / "manifest.json").exists()


def test_bounded_queue_saturation_is_surfaced_and_fault_record_is_recoverable(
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
    spool = SessionSpool(
        config,
        chunk_size=1,
        queue_size=1,
        submit_timeout_s=0.02,
    )
    entered = threading.Event()
    release = threading.Event()
    original_commit = spool._commit_chunk

    def blocked_commit(items) -> None:
        entered.set()
        assert release.wait(2.0)
        original_commit(items)

    monkeypatch.setattr(spool, "_commit_chunk", blocked_commit)
    _submit_frame(spool, 0)
    assert entered.wait(1.0)
    _submit_frame(spool, 1)

    with pytest.raises(SpoolBackpressureError, match="queue is full"):
        _submit_frame(spool, 2)

    assert spool.diagnostics.queue_capacity == 1
    assert spool.diagnostics.peak_queue_depth == 1
    release.set()
    spool.abort(
        system_event=SystemEvent(
            timestamp_s=0.1,
            event="acquisition_fault:queue_backpressure",
            detail="bounded spool queue is full",
        )
    )
    loaded = load_session_spool(spool.path)
    assert loaded.complete is False
    assert loaded.data.frame_ids == [1, 2]
    assert loaded.data.system_events[-1].event == "acquisition_fault:queue_backpressure"
    assert spool.diagnostics.committed_frames == 2
    assert spool.diagnostics.maximum_write_latency_s > 0


def _move_index_into_manifest(spool_path: Path) -> list[dict]:
    """Rewrite a v4 spool's chunk index the way schema 1-3 manifests stored it."""

    index = spool_path / "chunks.jsonl"
    entries = [json.loads(line) for line in index.read_text(encoding="utf-8").splitlines()]
    index.unlink()
    return entries


def test_spool_manifest_stays_small_however_many_chunks_commit(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=1, queue_size=512)
    _submit_frames(spool, 300)
    spool.close()

    manifest = json.loads((spool.path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 5
    assert manifest["chunk_count"] == 300
    assert "chunks" not in manifest
    assert (spool.path / "manifest.json").stat().st_size < 2_000
    lines = (spool.path / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 300
    assert spool.diagnostics.committed_chunks == 300
    assert len(load_session_spool(spool.path).data.frame_ids) == 300


def test_spool_index_tolerates_only_a_torn_final_line(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=1)
    _submit_frames(spool, 4)
    spool.close()
    index = spool.path / "chunks.jsonl"
    complete = index.read_text(encoding="utf-8")

    index.write_text(complete + '{"file":"chunks/chunk_0000', encoding="utf-8")
    assert len(load_session_spool(spool.path).data.frame_ids) == 4

    lines = complete.splitlines()
    lines[1] = lines[1][:10]
    index.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(SpoolError, match="chunk index line 2 is corrupt"):
        load_session_spool(spool.path)


def test_schema_v3_spools_with_manifest_chunk_lists_still_load(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 5)
    spool.close()
    manifest_path = spool.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["chunks"] = _move_index_into_manifest(spool.path)
    manifest["schema_version"] = 3
    del manifest["chunk_count"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    loaded = load_session_spool(spool.path)

    assert loaded.schema_version == 3
    assert len(loaded.data.frame_ids) == 5


def test_interrupted_spool_keeps_log_lines_written_after_its_last_manifest(tmp_path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 4)
    spool.close(complete=False)
    edge = TTLEdge(0.35, 350_000, 1, "behavior_1", "rising", True, 0)
    ttl_log = spool.path / "ttl_edges.jsonl"
    ttl_log.write_text(
        json.dumps(dataclasses.asdict(edge)) + "\n" + '{"timestamp_s": 0.4', encoding="utf-8"
    )

    loaded = load_session_spool(spool.path)

    assert [e.timestamp_s for e in loaded.data.ttl_edges] == [0.35]

    manifest_path = spool.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["complete"] = True
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(SpoolError, match=r"ttl_edges\.jsonl line 2 is corrupt"):
        load_session_spool(spool.path)
    ttl_log.write_text(json.dumps(dataclasses.asdict(edge)) + "\n", encoding="utf-8")
    with pytest.raises(SpoolError, match="TTL count does not match"):
        load_session_spool(spool.path)


def test_interrupted_spool_with_lost_log_lines_still_loads_and_says_so(tmp_path) -> None:
    # A power loss could leave a log shorter than the count in the fsynced manifest.
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 4)
    for index in range(3):
        spool.submit_ttl(TTLEdge(0.05 + index * 0.1, index, 1, "behavior_1", "rising", True, 0))
    spool.close(complete=False)
    ttl_log = spool.path / "ttl_edges.jsonl"
    ttl_log.write_text(ttl_log.read_text(encoding="utf-8").splitlines()[0] + "\n")

    loaded = load_session_spool(spool.path)

    assert loaded.data.frame_ids == [1, 2, 3, 4]
    assert len(loaded.data.ttl_edges) == 1
    (event,) = [e for e in loaded.data.system_events if e.event == "spool_log_shortfall"]
    assert "2 of 3 TTL edges" in event.detail


def test_spool_syncs_its_event_logs_before_every_manifest_write(
    tmp_path: Path, monkeypatch
) -> None:
    import os

    from driftless_photometry.storage import spool as spool_module

    holder: dict[str, SessionSpool] = {}
    unsynced_ttl = {"lines": 0}
    violations: list[int] = []
    real_fsync, real_write_ttl = os.fsync, SessionSpool._write_ttl
    real_write = spool_module._atomic_write_json

    def fsync(fd: int) -> None:
        logs = getattr(holder.get("spool"), "_open_logs", ())
        if logs and fd == logs[0].fileno():
            unsynced_ttl["lines"] = 0
        real_fsync(fd)

    def write_ttl(self, ttl_file, edge) -> None:
        real_write_ttl(self, ttl_file, edge)
        unsynced_ttl["lines"] += 1

    def atomic_write(path: Path, payload) -> None:
        if path.name == "manifest.json" and unsynced_ttl["lines"]:
            violations.append(unsynced_ttl["lines"])  # counted lines not yet on disk
        real_write(path, payload)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(SessionSpool, "_write_ttl", write_ttl)
    monkeypatch.setattr(spool_module, "_atomic_write_json", atomic_write)
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=1)
    holder["spool"] = spool
    for index in range(6):
        spool.submit_ttl(TTLEdge(index * 0.1, index, 1, "behavior_1", "rising", True, 0))
        _submit_frame(spool, index)
    spool.close()

    assert not violations


def test_spool_queue_absorbs_a_writer_stall(tmp_path: Path, monkeypatch) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=4, queue_size=200, submit_timeout_s=0.5)
    release = threading.Event()
    original = spool._commit_chunk
    stalled = {"once": False}

    def stalling_commit(items):
        if not stalled["once"]:
            stalled["once"] = True
            release.wait(5.0)
        original(items)

    monkeypatch.setattr(spool, "_commit_chunk", stalling_commit)
    _submit_frames(spool, 150)  # all queue up while the writer is stuck
    assert spool.diagnostics.queue_depth > 100
    release.set()
    spool.close()

    assert len(load_session_spool(spool.path).data.frame_ids) == 150


def test_spool_round_trips_event_marks(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 4)
    marks = [
        EventMark(0.05, "Tone", "key"),
        EventMark(0.1, "Lever", "ttl", "TTL input 1 (lever) pulse of 52 ms"),
    ]
    for mark in marks:
        spool.submit_event_mark(mark)
    spool.close()

    loaded = load_session_spool(spool.path)

    assert loaded.schema_version == 5
    assert loaded.data.event_marks == marks


def test_schema_v4_spools_without_an_event_mark_log_still_load(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=2)
    _submit_frames(spool, 3)
    spool.close()
    (spool.path / "event_marks.jsonl").unlink()
    manifest_path = spool.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["schema_version"] = 4
    del manifest["event_mark_count"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    loaded = load_session_spool(spool.path)

    assert loaded.schema_version == 4
    assert loaded.data.event_marks == []


def test_loading_reads_each_chunk_array_once(tmp_path: Path, monkeypatch) -> None:
    """Regression: the loader looked every field up per frame, and an NpzFile lookup
    unpacks the array again each time; a 70-minute recording took minutes to load."""

    config = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=8, queue_size=64)
    _submit_frames(spool, 40)
    spool.close()
    lookups = []
    original = np.lib.npyio.NpzFile.__getitem__

    def counting(self, key):
        lookups.append(key)
        return original(self, key)

    monkeypatch.setattr(np.lib.npyio.NpzFile, "__getitem__", counting)
    loaded = load_session_spool(spool.path)

    assert loaded.data.frame_ids == list(range(1, 41))
    first_wavelength = next(iter(loaded.data.traces))
    assert [s.sequence for s in loaded.data.traces[first_wavelength]][:2] == [0, 3]
    chunks = len(list((spool.path / "chunks").glob("chunk_*.npz")))
    fields = len(lookups) / chunks
    assert fields <= 16, f"{fields:.0f} array reads per chunk of 8 frames"


def _crash_copy(spool: SessionSpool) -> Path:
    """The spool as an interrupted recording leaves it (manifest says incomplete)."""

    manifest_path = spool.path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["complete"] = False
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return spool.path


def test_chunk_written_but_never_indexed_is_recovered_and_reported(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=1)
    _submit_frames(spool, 4)
    spool.close()
    path = _crash_copy(spool)
    index = path / "chunks.jsonl"
    # The crash came after the last chunk was renamed into place, before its index line.
    index.write_text("".join(index.read_text().splitlines(keepends=True)[:3]), "utf-8")

    loaded = load_session_spool(path)

    assert len(loaded.data.frame_ids) == 4
    kinds = [event.event for event in loaded.data.system_events]
    assert "spool_unindexed_chunk_recovered" in kinds


def test_unindexed_chunk_that_does_not_follow_the_index_is_reported(tmp_path: Path) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=1)
    _submit_frames(spool, 3)
    spool.close()
    path = _crash_copy(spool)
    stray = path / "chunks" / "chunk_000099.npz"
    stray.write_bytes((path / "chunks" / "chunk_000000.npz").read_bytes())
    (path / "chunks" / "chunk_000003.npz.tmp").write_bytes(b"partial")

    loaded = load_session_spool(path)

    assert len(loaded.data.frame_ids) == 3
    events = {event.event: event.detail for event in loaded.data.system_events}
    assert "chunk_000099.npz" in events["spool_unindexed_chunk"]
    assert "chunk_000003.npz.tmp" in events["spool_partial_chunk"]
    assert "spool_partial_chunk" in {i.source_event for i in loaded.data.invalid_times}


def test_calibration_image_is_in_the_manifest_before_the_first_index_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    states: list[tuple[bool, int]] = []
    original = SessionSpool._write_manifest

    def recording(self: SessionSpool) -> None:
        index = self.path / "chunks.jsonl"
        lines = len(index.read_text().splitlines()) if index.exists() else 0
        states.append((self._manifest["calibration_image"] is not None, lines))
        original(self)

    monkeypatch.setattr(SessionSpool, "_write_manifest", recording)
    spool = SessionSpool(config, chunk_size=1)
    _submit_frames(spool, 2)
    spool.close()

    first_with_calibration = next(lines for has, lines in states if has)
    assert first_with_calibration == 0


def test_older_spool_with_calibration_missing_from_the_manifest_still_loads(
    tmp_path: Path,
) -> None:
    config = demo_config(tmp_path, fiber_count=1, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=1)
    _submit_frames(spool, 2)
    spool.close()
    path = _crash_copy(spool)
    manifest_path = path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["calibration_image"] = None
    manifest["wavelength_images"] = {}
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    loaded = load_session_spool(path)

    assert len(loaded.data.frame_ids) == 2
    assert loaded.calibration_image.dtype == np.uint16
    assert len(loaded.wavelength_images) == 2
    kinds = [event.event for event in loaded.data.system_events]
    assert kinds.count("spool_reference_unverified") == 3


def test_loading_a_spool_holds_a_bounded_amount_of_memory_per_frame(tmp_path: Path) -> None:
    # Audit S7: finalization memory grows with recording length. Loading peaked at about
    # 240 B per frame for one ROI (0.4.98), with every column widened to 64 bits and each
    # wavelength's trace copied; with narrow columns and traces as views it is about 120
    # (0.4.102). A regression past this budget would make day-long recordings run out of
    # memory while saving.
    import tracemalloc

    from driftless_photometry.config import CUSTOM_PROFILE
    from driftless_photometry.storage import load_session_spool

    def load_peak(frames: int) -> int:
        folder = tmp_path / f"n{frames}"
        config = demo_config(folder, fiber_count=1, width_px=16, height_px=12)
        spool = SessionSpool(config, chunk_size=4096)
        image = np.zeros((12, 16), dtype=np.uint16)
        wavelengths = list(CUSTOM_PROFILE.wavelengths)
        for i in range(frames):
            wavelength = wavelengths[i % 3]
            exposure = ExposureRecord(i, i / 120, i * 8333, wavelength, 1.0)
            spool.submit_frame(
                FramePacket(i + 1, image, exposure, i / 120),
                TraceSample(
                    i / 120,
                    i + 1,
                    i,
                    i * 8333,
                    wavelength,
                    np.full(1, 100.0, np.float32),
                    np.zeros(1, np.float32),
                ),
            )
        spool.close()
        tracemalloc.start()
        try:
            loaded = load_session_spool(spool.path)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert len(loaded.data.frame_ids) == frames
        return peak

    per_frame = (load_peak(6_000) - load_peak(1_000)) / 5_000
    assert per_frame < 160, f"loading holds {per_frame:.0f} B per frame"


def test_a_loaded_spool_keeps_narrow_columns_and_shares_them_with_its_traces(
    tmp_path: Path,
) -> None:
    config = demo_config(tmp_path, fiber_count=2, width_px=32, height_px=24)
    spool = SessionSpool(config, chunk_size=4)
    _submit_frames(spool, 9)
    spool.close()

    data = load_session_spool(spool.path).data

    assert np.asarray(data.frame_wavelengths_nm).dtype == np.uint16
    assert np.asarray(data.frame_camera_indices).dtype == np.uint8
    assert np.asarray(data.frame_commanded_voltages_v).dtype == np.float32
    assert data.frame_wavelength_sources.codes.dtype == np.uint8
    assert data.frame_wavelength_sources == ["controller"] * 9
    assert np.asarray(data.frame_values).shape == (9, 2)
    first = data.traces[CUSTOM_PROFILE.wavelengths[0]]
    assert first.sequences.tolist() == [0, 3, 6]
    assert first.roi_values(1).tolist() == [200.0, 203.0, 206.0]
