# Independent Software Audit — Driftless Bundle Photometry (DBF)

| | |
|---|---|
| **Audit date** | 2026-12-11 |
| **Audited revision** | `main` at `53a1ba4` (version 0.4.5), working tree clean |
| **Also checked** | `origin/main` at `ce1fbe4` (v0.4.7, one commit ahead, 15 files). Every finding below was checked against the 0.4.7 diff. Findings in code that 0.4.7 changed were re-run against 0.4.7 (§1.3). |
| **Scope** | All of `src/driftless_photometry` (≈21.8 k lines), `tests/` (≈10.3 k lines), CI and release workflows, Windows packaging, `tools/`, and the docs, measured against the project's own contract (`CLAUDE.md`/`AGENTS.md`) |
| **Out of scope** | Physical hardware behaviour (no rig, camera, controller, or meter was available) and the legacy `old mescoscope/` archive (looked at only as history) |
| **Repository changes made by this audit** | This file only. All tests and reproductions ran in an exported copy (`git archive`) in a temporary directory. |

---

## Contents

1. [Executive summary](#1-executive-summary)
2. [Method, evidence levels and severity scale](#2-method-evidence-levels-and-severity-scale)
3. [Baseline measurements](#3-baseline-measurements)
4. [Contract compliance matrix](#4-contract-compliance-matrix)
5. [Findings: data integrity and storage (S)](#5-findings-data-integrity-and-storage-s)
6. [Findings: acquisition core, config and domain (C)](#6-findings-acquisition-core-config-and-domain-c)
7. [Findings: RWD hardware stack (R)](#7-findings-rwd-hardware-stack-r)
8. [Findings: Custom hardware layer (H)](#8-findings-custom-hardware-layer-h)
9. [Findings: GUI and threading (G)](#9-findings-gui-and-threading-g)
10. [Findings: release, CI, packaging and supply chain (P)](#10-findings-release-ci-packaging-and-supply-chain-p)
11. [Findings: tests (T)](#11-findings-tests-t)
12. [Findings: documentation and process (D)](#12-findings-documentation-and-process-d)
13. [Strengths](#13-strengths)
14. [Prioritised remediation plan](#14-prioritised-remediation-plan)
15. [Appendix: reproduction notes](#15-appendix-reproduction-notes)

---

## 1. Executive summary

### 1.1 Overall assessment

DBF is a carefully engineered, well-documented codebase with an unusually explicit
scientific contract. Many of its safety mechanisms are real and tested:

- strict configuration validation;
- a bounded, checksummed recovery spool;
- an exact NWB round-trip check before promotion;
- LEDs-off on almost every exit path;
- honest separation of simulator evidence from bench evidence in the docs.

All 502 tests pass. Lint and format are clean, and line coverage is 91 %.

The audit still found **defects that break the project's own core invariants**. Most sit on
rare or fault paths, which the suite does not cover:

- **Wavelength identity (RWD):** in three-LED mode, if camera 1 misses the first trigger of
  a run, the first exposure is recorded as **valid 410 nm data when it is really 470 nm**.
  The invalid span starts one frame too late. This was reproduced on both 0.4.5 and 0.4.7.
- **"Never silently drop data"** fails in three places:
  - TTL edges on inputs assigned only to disabled ROIs reach no NWB file, and the spool is
    then deleted.
  - RWD TTL edges more than 2 s from any camera frame are dropped. This hits the advertised
    sequential-excitation "dark" windows.
  - The Custom controller stream decoder discards valid messages that precede a corrupt line.
- **Crash durability:**
  - The spool's event logs are flushed but not fsynced, while the fsynced manifest counts
    their lines. One OS crash or power loss therefore makes the **whole spool unloadable**.
  - Finished NWB files are not fsynced before the spool is deleted.
- **Operator safety and feedback:**
  - If finalization fails while the window is closing, the error is **swallowed and the app
    exits**, so the operator believes the data were saved.
  - The "stop overdue" advice tells RWD operators to kill DBF without warning that the LEDs
    may stay on. The RWD board has no watchdog.
- **Release process:** v0.4.5 was published to PyPI and as a Windows installer **while CI
  for that exact commit was failing**. The `pypi` environment has none of the required
  reviewers the release docs describe.
- **The Custom system is simulator-only.** No firmware exists, there is no Thorlabs camera
  adapter, and the serial transport is unused. The docs and GUI mostly say this honestly.
  However, simulated NWB files describe a real Thorlabs CS505MU camera.

There are **no Critical findings**. Nothing found would corrupt already-validated NWB files
in normal operation, and LED shutdown is robust on every exit path that software can catch.

### 1.2 Findings by severity

| Severity | Count | IDs |
|---|---|---|
| Critical | 0 | — |
| High | 9 | R1, R2, S1, S2, S3, G1, G2, P1, H1 |
| Medium | 33 | S4–S8, C1–C5, R3–R8, H2–H6, G3–G8, P2–P5, T1, D1 |
| Low | 69 | S-L1–9, C-L1–12, R-L1–8, H-L1–8, G-L1–11, P-L1–9, T-L1–6, D2–D7 |
| Info | — | Noted inline |

### 1.3 Status on v0.4.7 (`origin/main`)

v0.4.7 changes `rwd_timing.py`, `rwd_rig.py`, `config.py` and `main_window.py`
(frame-rate limits and "first-frame phase proof"). R1 and R3 were re-run against an export of
`ce1fbe4`, and **both still reproduce unchanged**. No other finding is in code that 0.4.7
changed, apart from cosmetic GUI edits. The flaky test (T1) is unchanged in 0.4.7.

---

## 2. Method, evidence levels and severity scale

**Method.**

1. Read the contract, architecture, roadmap and all design docs.
2. Ran the full test suite with coverage, plus `ruff check` and `ruff format --check`, in an
   isolated Python 3.13 virtualenv. Resolved versions: pynwb 4.2.0, hdmf 6.2.0,
   ndx-fiber-photometry 0.2.4, ndx-ophys-devices 0.3.1, nwbinspector 0.7.2, PySide6 6.8.3,
   pyqtgraph 0.14.0, numpy 2.5.5, pydantic 2.14.4.
3. Reviewed six areas in depth: core, storage, Custom hardware, RWD stack, GUI, and project
   hygiene. Each suspected defect was checked with a small script against the exported copy
   and the project's own simulators.
4. Re-ran the reproductions for every High finding independently, and re-ran the RWD High
   findings against v0.4.7.
5. Queried GitHub read-only (`gh run list`, environments, rulesets) for release and CI
   evidence.

**Evidence levels used below.**

| Label | Meaning |
|---|---|
| **Reproduced** | A script demonstrated the failure against the audited code. |
| **Code-confirmed** | Follows unambiguously from the code; no script needed or possible. |
| **Suspected** | Inferred. Depends on hardware, OS or firmware behaviour not measured here. |

**Severity scale.**

| Severity | Meaning |
|---|---|
| Critical | Likely to corrupt or lose validated scientific data, or cause unsafe hardware state, in normal operation. |
| High | Breaks a core contract invariant, risks permanent data loss or mislabelled data, or misleads the operator about data/LED safety; realistic on a fault path. |
| Medium | Contract gap, recoverable data-availability problem, aborts a recording, or a significant robustness or maintainability risk. |
| Low | Narrow edge case, diagnostics or quality issue, or a minor contract drift. |
| Info | Observation; no action strictly required. |

---

## 3. Baseline measurements

| Check | Result |
|---|---|
| `pytest` (502 tests, offscreen Qt) | **502 passed, 0 failed, 0 skipped** in this run (197 s). The suite has one platform skip, the Thorlabs probe on non-Windows, and no xfails. |
| Line coverage | **91 %** (12 190 statements, 1 080 missed). Branch coverage is not measured, and CI enforces no coverage threshold. |
| Lowest-covered modules | `gui/worker.py` 63 %, `gui/app.py` 54 %, `gui/trace_markers.py` 69 %, `hardware/thorlabs.py` 75 %, `gui/recovery.py` 78 %, `settings.py` 81 % |
| `ruff check .` | Clean |
| `ruff format --check .` | Clean (130 files) |
| `AGENTS.md` vs `CLAUDE.md` | Byte-identical (checked by both a test and CI) |
| Security primitives | No `pickle`, `eval`, `shell=True` or `yaml.load`. All `np.load` calls use `allow_pickle=False`. No secrets or tokens in tracked files. Publishing uses OIDC. |
| CI history for the 0.4.5 commit | `CI push main`: **failure**. `CI push v0.4.5`: **failure**. `Release v0.4.5`: **success** (published). |
| Size and complexity hot spots | `gui/main_window.py` 5 320 lines, 220 methods, ≈308 private attributes. `storage/nwb.py` 1 821 lines. `hardware/rwd_rig.py` 1 182 lines. |

---

## 4. Contract compliance matrix

How the code measures against the invariants in `CLAUDE.md`.

| Contract requirement | Status | Notes / findings |
|---|---|---|
| 1–9 circular ROIs with stable IDs | ✅ Compliant | Validated in `config.py`. Degenerate ROIs (no pixels) pass validation (C-L3). |
| Wavelength sets: 405/470/565 Custom, 410/470/560 RWD, never relabelled | ✅ Compliant | Exact per-system sets enforced by a discriminated union. |
| One wavelength per exposure | ✅ By design | — |
| Raw `uint16` frames preserved; no per-frame normalisation | ✅ Compliant | `FramePacket` enforces uint16. The round-trip check compares raw values and dtype. |
| One raw `uint16` reference per observed wavelength | ✅ Compliant | Plus fixed-scale annotated views. |
| Four TTL inputs, both edges retained | ⚠️ Partial | Config allows `rising`/`falling` only, and RWD discards the unselected polarity without counting (R-L5). Edges on disabled-ROI inputs are lost (S2). RWD dark-window edges are lost (R2). |
| Never infer wavelength from parity (RWD exception scoped and safe) | ⚠️ Partial | The RWD exception is implemented with gap detection, but the first-frame gap lets one mislabelled exposure through as valid (R1). `run()` does not reject a non-RWD source that claims `phase_derived` (C1). |
| Raw preserved; derived datasets separate | ✅ Compliant | — |
| dF/F display-only, baseline per ROI and wavelength | ✅ Compliant | The display baseline drifts after history thinning (G-L1); display only. |
| Never silently drop data | ❌ Not met | S2, R2, H3, S3, C5, R-L5, and slot exceptions that drop display batches (G4). |
| Controller is the timing authority; protocol versioned with HELLO/READY, ACK, ARM/START/STOP, error, LED-off on watchdog | ⚠️ Partial (Custom) | Message types exist, but the handshake, config-ACK gating, heartbeat and watchdog are not implemented (H2). No firmware exists (H1). |
| RWD: full off sequence on connect and every exit path | ✅ Mostly | Verified on every catchable path. Ctrl+C during the off loop cuts it short (R-L1). The operator message on stop-hang omits the power switch (G2). |
| RWD: codec refuses LED-calibration, model, restore-defaults and firmware commands | ⚠️ Partial | Refused only for message type COMMAND; other types encode (R5). |
| One self-contained NWB per ROI; partial → validate → reopen → atomic promotion of the set | ⚠️ Mostly | Strong round-trip verification. Case-insensitive name collision (S1), no fsync before spool deletion (S4), per-file promotion rather than set-atomic (S-L2). |
| Full settings snapshot embedded in every file | ✅ Compliant | `--bench-record` snapshot may fail to re-import (C-L1). |
| Bounded queues | ✅ Mostly | Custom queue size scales with an unbounded `requested_fps` (C-L6). |
| GUI thread never polls hardware, writes frames or blocks | ✅ Mostly | No joins or sleeps in `gui/`. Heavy rolling dF/F computation (G5) and small synchronous file I/O (G-L5). |
| State machine with explicit transitions; invalid transitions raise | ⚠️ Partial | Self-transitions are silently accepted. CALIBRATING is never used. Preview and live view run outside the state machine (C-L4). |
| Architecture boundaries | ✅ Mostly | No GUI imports in core. `rwd_devices.py` drives hardware but is not in the contract's list (R-L6). The contract names modules (`hardware.camera`, `hardware.controller`) that do not exist (D-L4). |
| Test the exact NWB/PyNWB/NDX combination | ❌ Not met | No lockfile or constraints. `hdmf` and `ndx-ophys-devices` are undeclared (P2). |
| WHATS_NEW and roadmap kept current and honest | ⚠️ Partial | Roadmap status inconsistencies. Phase 1 is "Complete" despite the unmet dependency-set criterion (D1). |

---

## 5. Findings: data integrity and storage (S)

### S1 — High — Two ROIs can be written to the same file on case-insensitive filesystems (Reproduced)

**Where:** `storage/nwb.py:1471-1487` (`_roi_output_paths`; the uniqueness check at `:1480`
is case-sensitive), `:1531` (`NWBHDF5IO(partial_path, mode="w")` overwrites),
`:1626` (collision check), `:1662-1663` (promotion).

**What happens.** Take ROIs with animal IDs `m1` and `M1`, the same region and the same label.
They get paths that differ only in case, which are the same file on default Windows (NTFS) and
macOS (APFS) volumes:

1. ROI 0's partial file is written and validated.
2. ROI 1's partial file overwrites it and is validated.
3. Promoting ROI 0 publishes **ROI 1's data (subject `M1`) under ROI 0's file name**.
4. Promoting ROI 1 fails with `FileNotFoundError`.

Recovery then fails permanently with `NWB round-trip ROI session identity mismatch`. ROI 0's
data are in no NWB file, and a complete-looking file carries the wrong animal. The spool
survives, which is the only reason the data are not lost.

**Fix:**

- Compare name parts with `casefold()`.
- Before writing, assert that all final and partial paths are unique after casefolding.
- Open partials with `mode="w-"`.
- Add a regression test.

### S2 — High — TTL edges on inputs assigned only to disabled ROIs are permanently lost (Reproduced)

**Where:** `storage/nwb.py:1817-1821` (`_edges_for_roi`); `config.py:576-582`. The validator
checks `ttl.fiber_ids` against *all* ROIs, not just the enabled ones.

**What happens.** Assign TTL input 1 to `fiber_02`, then disable `fiber_02`. The rig still
records the edges; the reproduction spooled 5 of them. The only NWB file receives 1. The
round-trip check uses the same filter, so it passes. `acquisition.py:746` then deletes the
spool, and the 4 edges are gone for good. Event marks tied to a disabled ROI behave the same
way (`_marks_for_roi`).

This breaks two contract rules: "never silently drop data", and shared TTL records
"copied into every ROI file".

**Fix:** do one of the following:

- Reject TTL assignments to disabled ROIs in `validate_contract`.
- Fall back to all enabled ROIs when none of an input's ROIs is enabled.

In either case, assert at finalization that every spooled edge appears in at least one output.

### S3 — High — Event logs are not fsynced, but the fsynced manifest counts their lines; after a power loss the spool will not load (Reproduced by simulated truncation)

**Where:**

- `storage/spool.py:443-465`. `_write_ttl`, `_write_line` and `_write_system_event` only
  `flush()`; `fsync` runs only at stop (`:427-434`).
- `_write_manifest` (`:547-553`, fsynced) records `ttl_edge_count`, `system_event_count`,
  `invalid_time_count` and `event_mark_count` up to once per second.
- `load_session_spool` (`:857-876`) raises if a log holds fewer lines than the manifest
  says, even for incomplete spools.

**What happens.** A BSOD or power cut loses the un-synced tail of `ttl_edges.jsonl`. Loading
then fails with `manifest TTL count does not match edge log`, and **no frames at all can be
recovered**, even though every frame chunk was fsynced. This is exactly the case the journal
exists for.

**Fix:**

- fsync the four logs before every manifest write, ideally on every chunk commit.
- For incomplete spools, turn a log shortfall into a warning plus an `invalid_times` span
  instead of a fatal error.

### S4 — Medium — Finished NWB files are not made durable before the spool is deleted (Code-confirmed; impact Suspected)

**Where:**

- `storage/nwb.py:1531-1532` and `:1663`: HDF5 close does not fsync, `os.replace` is not
  followed by an fsync, and the directory is never fsynced.
- The spool is then removed by `acquisition.py:746` (`spool.cleanup()`) and by
  `recovery.py:127-128`.

**What happens.** NTFS journals metadata (the rename and the `rmtree`) while file data may
still sit in the cache. A power loss shortly after "complete" can leave truncated NWB files
with the spool already gone. The impact is high but the window is short, so this is rated
Medium.

**Fix:**

1. fsync each partial after the round-trip check.
2. `os.replace`.
3. On POSIX, fsync the directory.
4. Only then delete the spool.

### S5 — Medium — No exclusive lock on an active spool (Reproduced)

**Where:** `storage/recovery.py:65-136`, `storage/spool.py:924-939`. There is no lock file
or PID marker, and no single-instance guard in the GUI.

**What happens.** `--recover-spool` from the CLI, or a second DBF instance, lists the
recording spool as "incomplete". It finalizes a partial recording and then `rmtree`s the
spool, so the live writer fails and the rest of the session is lost.

**Fix:** hold an OS-level exclusive lock (`msvcrt.locking` / `fcntl`) for the writer's
lifetime. Make discovery, recovery and removal refuse a locked spool.

### S6 — Medium — Spool loading is all-or-nothing; there is no salvage mode (Code-confirmed)

**Where:** `storage/spool.py:734-735` (chunk checksum), `:803-805` (calibration entry
missing), `:642-643` (sequence regression), `:931` (unreadable chunk).

**What happens.** One bad block in one chunk of a 22-hour recording makes the whole session
unrecoverable with the shipped tools. The refusal is not silent, but nothing can be salvaged.

**Fix:** add an explicit salvage option to recovery. It should skip bad chunks, writing
`dropped_frame_events` and `invalid_times` rows plus a system event that gives the reason.

### S7 — Medium — Finalization memory and time grow with recording length (Measured)

**Measured:** 100 000 frames with 9 ROIs, trace only:

- loading peaks at about 434 B/frame;
- writing the 9 files peaks at about 916 B/frame and takes 41 s.

**Extrapolated** to 22 h at 120 Hz (about 9.5 M frames): **about 8.7 GB peak and about
65 min of finalization**.

**Causes:**

- widening to int64/float64 in `_fill_frame_columns`;
- per-wavelength copies;
- an object array for wavelength sources;
- whole-column read-back in `_verify_columns`, repeated per ROI file;
- per-row `add_row` for TTL, dropped-frame and mark tables (`nwb.py:957-1019`).

Raw frames stream correctly, but the raw spool is read about 2N+2 times. The roadmap
acknowledges this ("storage scale" gate), but no memory budget is enforced and there is no
long-recording test.

**Fix:**

- Keep narrow dtypes.
- Verify in chunks.
- Build tables column-wise.
- Add a peak-RSS regression test.

### S8 — Medium — Free-space preflight underestimates output size (Measured)

**Where:** `storage/capacity.py:48-55`. It counts 2 B/px of reference image per wavelength
per file. Each wavelength actually writes 2 uint16 images and 4 RGB uint8 images
(≈16 B/px), plus a calibration image and PNG maps.

**Measured** (4 ROIs, 1224×1024, trace only): estimate 125.5 MB, including the 2.5× margin;
actual 167 MB.

Free space is not monitored during the recording. A full disk does surface as a writer
fault, and the spool is kept.

**Fix:** model the real per-file image set and the PNGs, and add a periodic free-space check
during the recording.

### S — Low findings

| ID | Finding | Where | Fix |
|---|---|---|---|
| S-L1 | **Crash windows inside a chunk commit.** A crash after `os.replace(chunk)` but before the index line is written leaves an orphan chunk that loading ignores without any event, so up to `chunk_size` frames are silently lost. A crash between the first index line and `_commit_calibration` leaves the spool unloadable. | `spool.py:518-546` | Report un-indexed `chunks/*.npz`; commit the calibration before the first index line |
| S-L2 | **Promotion is resumable but not set-atomic, and overwrite protection is check-then-act.** `os.replace` overwrites a final file that appears after the check at `:1626`. On Windows, a final file held open (for example in HDFView) makes promotion fail partway through the set (recoverable). | `nwb.py:1662-1663`, `:1766-1768` | Re-check immediately before each replace; write a set-complete marker |
| S-L3 | **Path hazards.** The animal-ID part (≤128 chars, used twice) is not capped, so paths can exceed `MAX_PATH`. `CON`, `NUL`, `COM1` and similar names are allowed. IDs made only of `.` or `_` collapse to `NA`. `session_stamp` uses the local timezone, so recovery on a machine in another timezone writes a duplicate set rather than resuming. `without_session_folder` can misfire when the output root's name equals the session ID. | `session_folder.py:76,86,95-106`, `nwb.py:1478-1486` | Cap the part, reject reserved names, stamp from the stored UTC time and timezone, and tighten the heuristic |
| S-L4 | **CLI `--inspect-spools` aborts on the first corrupt spool.** The GUI already isolates errors per spool. | `recovery.py:76-81` | Catch errors per spool |
| S-L5 | **`rig_validation` robustness.** It aborts on the first non-RWD `.nwb` in a folder. `ttl_alternation` fails falsely on rising-only inputs. `flash_offsets` raises `IndexError` on an empty trace (`:653`). Confirmed read-only (every open is `mode="r"`). | `rig_validation.py` | Skip foreign files, honour `EdgeSelection`, guard empty traces |
| S-L6 | **Session-folder artifacts** (log, settings JSON, PNG maps) are written non-atomically and overwrite existing files. | `storage/session_folder.py` | Write to a partial file, then replace |
| S-L7 | **NWB Inspector runs at `CRITICAL` only**, and `check_data_orientation` is ignored globally, which could hide a real orientation bug outside `camera_frames`. | `nwb.py:1573-1586` | Scope the ignore to `camera_frames`; consider the `BEST_PRACTICE_VIOLATION` level in tests |
| S-L8 | **No response series for an enabled but unobserved wavelength.** The commanded-voltage series is written empty instead, which is inconsistent. `recording_started` and `recording_stopped` rows are synthesized even for faulted recordings. | `nwb.py` | Document, or write empty response series consistently |
| S-L9 | **Runtime provenance omits the h5py and HDF5 library versions**, which are relevant to file reproducibility. | `provenance.py:13-21` | Add them |

---

## 6. Findings: acquisition core, config and domain (C)

### C1 — Medium — `run()` trusts exposure records that preview validates; one bad record makes the whole recording unrecoverable (Reproduced)

**Where:** `acquisition.py:612-650`, compared with `run_preview` at `acquisition.py:230-262`;
`domain.py:47-51`.

**The gap.** `run_preview` rejects disabled wavelengths, mismatched commanded intensity, and
non-increasing frame IDs per camera. `run()` checks only that sequence, timestamp and tick
increase strictly. `ExposureRecord.__post_init__` does not validate:

- that the timestamp is finite;
- that the wavelength is enabled;
- that the camera index fits the system;
- that `wavelength_source` is legal for the system.

**What happens.**

- **Disabled wavelength.** One exposure labelled 565 nm in a 405+470 session is accepted for
  the whole recording. Finalization then fails with
  `565 nm reference image is not an enabled channel`, and **`recover_session_spool` fails
  with the same error**. The session cannot be finalized without a code change.
- **NaN timestamp.** A NaN passes `timestamp <= last_timestamp`, because the comparison is
  False. It also disables the check for the next frame. Finalization then fails the
  round-trip check.

No current source emits such records, so this is a latent defence-in-depth gap: rated Medium
today, High once a physical Custom adapter exists.

**Fix:**

- Share a per-exposure validator between preview and `run()`.
- Fault live, or invalidate the span, on a bad record.
- Allow `phase_derived` only for `rwd`.
- Make finalization and recovery invalidate a stray wavelength rather than raise.

### C2 — Medium — A Stop requested before `source.packets()` is called is lost (Reproduced)

**Where:**

- `acquisition.py:471-505`: `_stop_requested.clear()`, the storage check and
  `prepare_recording()` all run before `packets()`.
- `hardware/simulator.py:76` and `hardware/rwd_rig.py:266`: `packets()` calls
  `self._stop.clear()`.
- The engine loop never polls `_stop_requested`.
- `gui/worker.py:192-195,242-245` behave the same way for preview and live view.

**What happens.** A Stop pressed in the first moments after Start is erased. The recording
runs to its configured length: up to 24 h for a manual stop, 600 s for preview and live view.
On RWD the LEDs stay on throughout. The GUI disables both Stop buttons after the first press
(`main_window.py:4157-4158`). After about 61 s, the "stop overdue" message appears, which is
misleading here.

**Reproduced:** a 3 s simulator recording stopped during the storage check still ran 3.6 s
and recorded 90 frames. Preview and live view ran their full duration after an early
`request_stop()`.

**Fix:**

- Give each run a fresh stop `Event`, and do not clear it inside `packets()`.
- After `packets()` returns, `if stop_requested: source.stop()`.
- Add regression tests.

### C3 — Medium — `DffThresholdWatcher` divides by zero on an exactly-zero baseline and aborts the recording (Reproduced)

**Where:** `events.py:90-95`. The first call after a zero median returns None but leaves
`_f0 = 0.0`. The next call computes `/ self._f0`, which raises `ZeroDivisionError`. That
becomes `ACQUISITION_FAILURE`, which ends a live recording.

A zero baseline is plausible with a disconnected patch cord, an LED at 0 %, or a zero black
level.

**Fix:**

- Stay disabled, with a system event, when |F0| is tiny.
- Make sure a display-derived trigger can never abort acquisition.

### C4 — Medium — `DffThresholdWatcher.for_config` raises for valid RWD configs and leaks the engine's run lock (Reproduced)

**Where:** `events.py:66-69`; `acquisition.py:458-482`.

**What happens.** An RWD 410+470 configuration whose ROIs have no camera-2 circles is valid
(`config.py:679-694`). With a `dff_threshold` output, `rois_for_camera(..., 2)` still raises.
The call runs after `_run_lock.acquire()` and `self._source = source`, but **before the
`try:`**. As a result:

- the lock is never released;
- `_source` stays set;
- the state is never set to ERROR.

A second `run()` on the same engine then raises "an acquisition is already running". The
GUI creates a new engine per worker, so it shows only a confusing start failure. CLI and
library reuse of the engine is broken.

**Fix:**

- Only index camera 2 when the ROI has camera-2 geometry.
- Move all per-run setup inside `try:`.

### C5 — Medium — Pending system events leak across runs; events logged during draining are dropped (Reproduced)

**Where:** `acquisition.py:473-474` clears `_pending_marks` but not `_pending_system_events`.
The final flush happens when the loop exits (`:704-705`).

**What happens.** A system event logged between runs (for example an SNR log entry) appears
in the *next* session's log. Marks, notes and SNR events submitted during DRAINING or
finalization are discarded with no record.

**Fix:**

- Clear both lists at the start of a run.
- Reject or report submissions outside RECORDING.

### C — Low findings

| ID | Finding | Where | Fix |
|---|---|---|---|
| C-L1 | **`--bench-record` overrides skip validation.** It uses `model_copy(update=…)`. Reproduced: `recording_duration_s=200000` is accepted, and the embedded snapshot then **fails to re-import** (`≤ 86400`), which breaks "any NWB restores the setup". | `cli.py:240-245` | `SessionConfig.model_validate({**dump, **updates})` |
| C-L2 | **Settings JSON silently ignores unknown or misspelled keys** (Pydantic default `extra="ignore"`). For example, `"recording_duration"` silently becomes the default 5 s. A naive `session_start_time` without a timezone is accepted. | `config.py` models | `extra="forbid"` or collect the keys into warnings; use `AwareDatetime` |
| C-L3 | **Degenerate ROIs validate** (for example r=0.5 at a half-pixel centre has no pixels) and fail only at the first frame. Pixel values above `2**bit_depth-1` are not detected, so MSB-aligned data shows saturation 1.0 silently. | `config.py:70`, `roi.py:103-104` | Require a minimum pixel count; add an over-range QC event |
| C-L4 | **State machine gaps.** `transition()` silently accepts self-transitions (for example RECORDING→RECORDING), although the contract says invalid transitions raise. CALIBRATING is never entered. Preview and live view run outside the machine. `test_state.py` has only 2 tests. | `state.py:50-55` | Raise on self-transitions; add a full transition-matrix test |
| C-L5 | **`roi_bounding_box` is off by one on the right and bottom edges.** It drops boundary pixels (2 of 81 for r=5). Currently dead code, but it is the documented crop calculation. | `roi.py:126-127` | Use `floor(cx+r)+1`; test that the crop contains the whole mask |
| C-L6 | **Custom profile has no frame-rate bound.** `requested_fps=1e6` validates, and `spool_queue_size_for` then sizes a 30-million-entry queue ("bounded" in name only). The 410+470 rate cap is enforced only in the GUI (`main_window.py:1670`), not in `SessionConfig`, so CLI-loaded settings bypass it. 0.4.7 moves RWD rate limits into `config.py`; this was not re-verified. | `config.py:473` | Bound the Custom rate; enforce caps in the model |
| C-L7 | **`AcquisitionEngine.stop()` has a check-then-use race on `self._source`.** The worker's `finally` can set it to None in between, causing an `AttributeError` in the GUI slot. | `acquisition.py:372-373` | Copy to a local first (as `trigger_output` already does) |
| C-L8 | **Operator-mark timing uses the processing time of the last frame**, not its arrival time, so marks are placed early by the backlog amount. The docstring states the opposite direction. | `acquisition.py:554,675,389-392` | Map through `host_received_s`; fix the docstring |
| C-L9 | **CLI input errors produce raw tracebacks** (`--inspect-spools /missing`, `--duration -1`). `engine.run` accepts NaN or inf durations; they are only rejected by accident downstream. | `cli.py`, `acquisition.py:456` | `parser.error`; `math.isfinite` |
| C-L10 | **Legacy NWB sibling lookup uses an unescaped `glob`** on the session ID, so IDs containing `[`, `]` or `*` miss siblings while the warning still claims all were restored. | `settings.py:356-357` | `glob.escape` |
| C-L11 | **Live SNR uses a Welch PSD that assumes uniform sampling**, but sequential-excitation and restart gaps fall inside the 120 s window. The value is display-only but is also logged as a system event. | `snr.py` | Skip or segment windows with gaps |
| C-L12 | **Dead or misleading code and typing slips.** `LinearClockMapper` is unused and refits on every call. `_pending_marks` is typed as 3-tuples but holds 4-tuples. `AcquisitionProgress` field docstrings are misplaced. `add_note` accepts unknown fiber IDs, which then land in no file. | `timing.py`, `acquisition.py:57-60,362` | Clean up |

---

## 7. Findings: RWD hardware stack (R)

### R1 — High — Three-LED mode: a mislabelled first exposure is recorded as valid data (Reproduced on 0.4.5 and 0.4.7)

**Where:**

- `hardware/rwd_timing.py:103-123`: `first_frame_phase_needs_arrival_bound` returns False for
  camera 1 in three-LED mode ("the tracker restarts anyway").
- `hardware/rwd_rig.py:847-849`, `938-952`: `_emit_ready` releases slot 0 immediately.
- `rwd_rig.py:807`, `821-826`: `_restart` opens the invalid span at `_first_unemitted_s()`.

**What happens.**

1. Camera 1 misses the first trigger of a run.
2. Its first delivered frame, really slot 1 at 470 nm, is assigned slot 0 (410 nm) and
   **yielded at once**.
3. The step-pattern or cross-camera check fires only on the *next* frame.
4. The invalid span therefore starts *after* the bad frame.

**Reproduced** (simulated R821, 3-LED, 120 Hz):
`MISLABELED seq=0 t=0.0000 cam=1 label=410 true=470`, with the invalid span at
0.0083–0.1686 s, which excludes it. The same happens at 20 Hz. The identical result on v0.4.7
shows that the new "first-frame phase proof" (which covers the arrival-bound modes) does not
cover this case.

This breaks the scoped RWD exception, which allows phase-derived identity only with gap
detection that "invalidates the span". 410+470 mode handles the same scenario correctly.

**Fix:**

- Hold back each run's frames until every camera in `plan.cameras` has delivered at least
  two frames that pass continuity, or invalidate from `_run_start_s` when a break occurs
  before that.
- Add rig-level tests for a missed first trigger in three-LED and 470+560 modes.

### R2 — High — RWD TTL edges are dropped when no camera frame lies within 2 s (Reproduced)

**Where:** `rwd_timing.py:451-476` (`window_s=2.0`); `rwd_rig.py:1091-1097` catches the
`ValueError`, logs `rwd_ttl_edges_unaligned` with no count, and returns.

**Reproduced:** sequential excitation with 1 s on and 8 s off, and 8 behaviour edges during
the dark window. Result: **0 edges recorded**.

Sequential duty-cycle excitation with "dark TTL" is an advertised feature, and typical
settings (for example 60 s on, 240 s off) put most behavioural edges out of reach. This
directly breaks "retain both edges" and "never silently drop data".

**Fix:**

- Widen the alignment window. Board-to-host drift is only about 32 ppm.
- On failure, still write the edges with their raw board ticks and a flagged or estimated
  time.
- Include the count in the event, and bound `_pending`.

### R3 — Medium — One bad run-0 first frame makes every later restart fail (Reproduced on 0.4.5 and 0.4.7)

**Where:** `rwd_rig.py:856-874`. `_baseline_start_delay_s` is taken from run 0's first
slot-0 frame before that run has passed any check.

**What happens.** At 50 Hz and below, every later restart is compared against this baseline.
In the reproduction (3-LED, 20 Hz), a run-0 first frame 30 ms late on the host plus one later
missed trigger gave `AcquisitionFault … after 3 sequencer restarts` and the session aborted.
The control run completed with 1 restart. Each resume of sequential excitation is checked
against the same baseline.

**Fix:**

- Set the baseline only after the run passes the R1 hold-back.
- Use a robust estimate, such as a median or camera timestamps.
- Re-baseline after N consistent runs.

### R4 — Medium — One out-of-order or late-retransmitted TTL edge aborts the recording (Reproduced in simulation; board behaviour Suspected)

**Where:** `rwd_transport.py:192` (retransmission filter = the last 64 messages, by count);
`rwd_timing.py:434` (`TickUnwrapper` raises on a backwards tick); `rwd_rig.py:1073-1079`
(turns that into `MALFORMED_CONTROLLER_STREAM`).

**What happens:**

- (a) The first copy of edge A is corrupted, edge B arrives, then A's retransmission arrives.
  Result: `TTL ticks went backwards` and the recording aborts.
- (b) After more than 64 edges, a retransmission is no longer recognised as a repeat. A host
  stall of about 1 s with an edge rate above about 64/s is enough, and a full spool queue
  causes such stalls.

**Fix:**

- Deduplicate by time (for example 5 s) and by the exact (line, tick, edge).
- Sort pending edges by tick.
- Record late edges with an event instead of faulting.

### R5 — Medium — The forbidden-command refusal covers only message type COMMAND (Reproduced)

**Where:** `rwd_controller_protocol.py:226-231`.

**What happens.** INFO, ACK, REPLY and ERROR frames carrying `SET_MODEL`, `RESTORE_DEFAULTS`
and the other refused IDs all encode. `transport.command(RWDCommand(RESTORE_DEFAULTS, …,
INFO))` reached the simulated board. No production caller does this, but the contract says
"the codec refuses them", and whether the firmware acts on non-COMMAND frames is unknown.

**Fix:**

- Refuse the IDs for every host-sent type (allowing only an ACK that echoes a received
  frame).
- Add a second guard in `RWDControllerTransport._write`.
- Add tests for each message type.

### R6 — Medium — Firmware and build are not gated (Code-confirmed; impact Suspected)

**Where:** `rwd_rig.py:68,350`. The rig refuses unknown models but accepts any firmware or
build.

**Why it matters.** All the bench evidence the wavelength exception rests on comes from
firmware 2.0.0, build 37619: the phase-start behaviour, the confirmation layouts and the
period rule. A firmware that starts its cycle on 470 nm would mislabel every 410+470 run
undetected, because brightness QC never checks run 0.

**Fix:** refuse unvalidated firmware without an explicit override, and record the result in
provenance.

### R7 — Medium — The cross-camera alignment check can be fooled and also fires falsely at high rates (Reproduced with injected host latency)

**Where:** `rwd_timing.py:348-359` compares first-frame **host arrival** times within half a
period.

**What happens.**

- **Fooled:** at 470+560 and 100 Hz, camera 2 misses its first trigger while camera 1's first
  frame arrives 20 ms late. No restart happens, and every 560 nm timestamp is 20 ms early.
  The wavelength labels stay correct, so this is a timing error.
- **False alarms:** the check fired 3 times during the bench's 2.5 h, 120 Hz run. The
  analogous start-delay check was already disabled above 50 Hz for host-scatter reasons.

**Fix:** after run 0, check alignment with camera hardware timestamps against each camera's
previous-run anchor.

### R8 — Medium — Alvium camera diagnostics and state hygiene (Code-confirmed)

**Where:** `hardware/alvium.py:269-292`, `:28`, `:235`.

**Issues:**

- The `_incomplete`, `_delivered` and `_overflows` counters are incremented with `+=` from
  two vendor callback threads without a lock.
- A frame whose `get_id()` returns None, or whose conversion raises, is re-queued without
  being counted. A frame-ID gap catches the loss, but the cause is not diagnosed.
- `TriggerSelector`, `ExposureAuto`, `GainAuto`, `ExposureMode` and
  `AcquisitionFrameRateEnable` are changed but not restored on close, which leaves cameras
  reconfigured for other software.
- A duplicate `DeviceUserID` is closed silently.

**Fix:**

- Lock the counters and add an error counter.
- Restore the full feature set.
- Report duplicates.

### R — Low findings

| ID | Finding | Where | Fix |
|---|---|---|---|
| R-L1 | **Ctrl+C during the off sequence cuts it short.** The loop catches `Exception` only. Reproduced: after close, LEDs 470 and 560 were still enabled at 50 % power. `DEVICE_ENABLE(False)` goes first, so light output is already off. This affects CLI and `--bench-record`. | `rwd_transport.py:286-292` | Catch `BaseException` per command, re-raise after the loop |
| R-L2 | **The off sequence is sent to a port that never proved to be an RWD board** (22 frames, about 4.4 s of retries to a foreign FT232R device). The operator then sees a misleading "shutdown unconfirmed" message. | `rwd_transport.py:214-223` | Skip when no valid RWD frame was ever received |
| R-L3 | **Board ERROR-type frames and unexpected INFO/REPLY frames are ignored silently.** | `rwd_transport.py:414-431` | Surface them as system or malformed events |
| R-L4 | **A resent `DEVICE_ENABLE(True)` after a lost ACK** may restart the LED cycle on the firmware (not measured). The timestamp check catches only phase errors larger than a quarter period. | `rwd_transport.py:234-238` | `resends=0` for enable; on failure, disable and restart; add to the bench list |
| R-L5 | **Edges of the unselected polarity are discarded without a count** when an input is configured `rising` or `falling` (unconfigured lines and early edges *are* counted). This conflicts with the contract's "retain both edges". | `rwd_rig.py:1112-1113` | Retain both and filter for display only, or at least count |
| R-L6 | **Module-boundary drift.** `rwd_devices.py` (LED power measurement, output tests) and `rwd_outputs.py` drive hardware but are not in the contract's hardware-module list. No test enforces that the codec, USB-capture and timing modules stay pure. Runtime check: importing them loads no `serial`, `vmbpy`, `pyvisa` or `PySide6`. | `CLAUDE.md`, tests | Update the contract; add an import-boundary test |
| R-L7 | **Malformed pcap and pcapng files raise raw `struct.error` / `ValueError`** instead of `RWDUSBCaptureError`. | `rwd_usb_capture.py:176,187` | Wrap |
| R-L8 | **Exposure sent in 10 µs units with banker's rounding**, while the config does not require a multiple of 10 µs, so the LED pulse and the camera exposure can differ slightly. The RWD `controller_tick_us` is synthesized from slot time, and the NWB field carries no flag saying so. The handshake sequence is not masked to 16 bits (harmless per session). | `rwd_controller_protocol.py:366`, `rwd_rig.py:962`, `rwd_transport.py:330` | Validate the multiple; add a provenance flag |

### RWD exit-path trace: is the LED off sequence sent?

| Exit path | Off sequence sent? |
|---|---|
| Handshake or initial all-off fails, including Ctrl+C | Yes. `open()` catches `BaseException` → `close()` → `all_off()`. |
| Unsupported model | Yes |
| Camera open or settings fail | Yes, via the `_session_packets` `finally` |
| Exception in the acquisition loop | Yes. Disable, then the full sequence. |
| Consumer abandons the generator | Yes. `packets.close()` runs on the owner thread (tested). |
| GUI window close | Yes. Close waits for worker threads. |
| Device check, output test, power measurement | Yes, in `finally` |
| Ctrl+C *during* the off sequence | Partly (R-L1) |
| Process kill, Task Manager or power loss of the PC | No. Software cannot catch it; the unit's power switch is the only fail-safe (see G2). |

---

## 8. Findings: Custom hardware layer (H)

### H1 — High (capability) — The Custom system cannot run physical hardware (Code-confirmed; honestly documented)

**What is missing.**

- There is no firmware implementing the `DBP1` protocol anywhere in the repository.
- `hardware/thorlabs.py` (56 lines) only tests that `thorlabs_tsi_sdk.tl_camera` can be
  imported. There is no camera open, trigger, frame read, crop or frame-ID handling.
- `SerialControllerTransport`, `ControllerLifecycleGuard` and `MessageStreamDecoder` are used
  only by tests.
- Selecting Custom always builds `SimulatedRig` (`gui/worker.py:33-38`, `cli.py:418`).
- Nothing matches controller exposure records to camera frames.

The roadmap, the architecture doc's "Known hardware boundary", and the GUI's "Simulator"
badge are honest about this. It is rated High because the contract's Mission, "reliable
multichannel acquisition", has only one of its two systems physically real.

**Recommendation:** keep Custom described as simulator-only everywhere (see H6 and D3), and
do not treat any Custom-related gate as closed until roadmap Phases 3–5 deliver firmware, a
CS505MU adapter and a matcher.

### H2 — Medium — Protocol lifecycle contract not enforced on the host (Reproduced)

**What is missing.**

- `controller_serial.py:63-80`: `open()` sends HELLO and returns. It never waits for READY,
  never checks the firmware's protocol version, and has no timeout.
- `controller_protocol.py:146-153`: the guard allows `READY → ARM` without a CONFIG/ACK.
  Reproduced: "ARM without ACK → ARMED". An empty ACK payload is accepted.
- Nobody sends HEARTBEAT, and there is no receive watchdog. `leds_must_be_off` (`:141-143`)
  is never read.
- `docs/controller-protocol.md:20-24` promises "ACK must refer to the accepted configuration"
  and "HEARTBEAT maintains the watchdog".
- The guard mixes host commands with controller reports without a direction model:
  - it rejects TTL edges while ARMED, which a TTL-start condition needs;
  - it ignores HELLO mid-run, which may mean a controller reboot;
  - it has no recovery from ERROR other than `disconnected()`.

**Fix:**

- Implement `handshake(timeout)` (READY plus version plus firmware ID).
- Implement `configure()` requiring an ACK that carries the CONFIG sequence and a hash.
- Use a direction-tagged state table with a CONFIGURED state.
- Add a heartbeat sender and a receive watchdog that raises
  `AcquisitionFault(CONTROLLER_DISCONNECT)`.

### H3 — Medium (latent) — Stream decoder discards valid messages that precede a corrupt line (Reproduced)

**Where:** `controller_protocol.py:124-132`. Each line is deleted from the buffer and then
`decode_message` raises, which throws away the decoded messages in the local `messages` list.
A related problem is at `controller_serial.py:96-99`: `read_available()` returns `()` when
`in_waiting == 0` *without* draining lines already buffered, so after an error the final
STOP or ERROR report can sit undelivered.

**Reproduced:** feeding good(1) + corrupt(2) + good(3) lost seq 1 permanently. Seq 3 was then
never returned by `read_available()`.

This breaks "never silently drop data" for the Custom path as soon as it is wired up.

**Fix:**

- Return `(messages, errors)`, or yield typed malformed-line records as the RWD codec does.
- Always drain the decoder.

### H4 — Medium — Serial port and power-meter resources leak on failed open (Reproduced)

**Serial port** (`controller_serial.py:71-80`): `_serial` is assigned before `send(HELLO)`,
with no cleanup on failure. After a write timeout or short write, the port stays open, the
next `open()` raises "already open", and `__exit__` is never reached. On Windows this holds
the COM port until the process exits.

**Power meter** (`hardware/power_meter.py`):

- `*IDN?` failure leaves the opened instrument unclosed (`:73-78`).
- `list_resources()` errors escape untyped and leak the manager (`:68`).
- A configuration failure in `__init__` leaks both (`:92-94`).
- The SCPI over-range sentinel `9.91E+37` is returned as watts and then averaged by
  `rwd_devices.py:248` without a finiteness or range check.
- No `SYST:ERR?` check (Suspected impact).

**Fix:**

- Close in `finally` and wrap enumeration.
- Reject readings above 1e30 or that are not finite.
- Check the error queue after configuring.

### H5 — Medium — The simulator does not exercise the faults the gates require (Reproduced)

**Where:** `hardware/simulator.py:100-159`.

**What it does not do.**

- Timestamps are perfectly periodic.
- Ticks are Python ints that never wrap, whereas a firmware `uint32` µs counter wraps every
  71.6 min.
- It produces no dropped frames, camera loss, malformed bytes, or camera/controller split.
  Frames arrive already paired, so no matcher is exercised.
- It never goes through `encode_message`/`decode_message`, so `controller-protocol.md`'s
  "simulator-tested" claim is inaccurate.
- In sequential excitation, `frame_id = slot + 1` jumps across dark windows while `sequence`
  stays contiguous. A real camera would not skip IDs, so a future frame-ID gap check would
  report false drops.

(The engine's gap handling is tested via a subclass in `test_acquisition.py:177`.)

**Fix:** add seeded fault injection (drop, jitter, tick wrap, corrupt bytes, camera loss)
and an optional mode that goes through the codec.

### H6 — Medium — Simulated Custom NWB files describe a real Thorlabs CS505MU (Code-confirmed)

**Where:** `storage/nwb.py:680-697` always writes a `PhotodetectorModel` with
manufacturer *Thorlabs*, model *CS505MU*, and device `cs505mu_camera` for Custom sessions.
Today all Custom data are simulated. The only marker is `adapter_name="driftless_simulator"`
inside a `scratch` JSON blob.

A file from a non-demo run with an edited experimenter and description looks like a real
CS505MU recording to any reader.

**Fix:** write a `Simulator` device, and mark `session_description` or `data_collection` as
SIMULATED.

### H — Low findings

| ID | Finding | Where |
|---|---|---|
| H-L1 | **No sequence-gap, duplicate or wrap detection; the sequence width is undefined.** The docs promise independent EXPOSURE and TTL sequences, but the envelope has only one field. Controller ticks on the Custom path are not passed through `TickUnwrapper`. | `controller_protocol.py:99-102` |
| H-L2 | **Payloads have no schema.** EXPOSURE does not need sequence, wavelength, tick or intensity. NaN and Infinity are accepted. `ControllerMessage.payload` stays mutable despite `frozen=True`. | `controller_protocol.py:103-104` |
| H-L3 | **Lenient parsing.** A 4 400-digit integer raises a bare `ValueError` that escapes `ProtocolError` handling. `int(x, 16)` accepts `0x`, `_` and whitespace. `version: true` or `1.0` passes. Non-canonical JSON is accepted. | `controller_protocol.py:80-98` |
| H-L4 | **The decoder buffer is bounded only when no newline is present.** `b"\n" + 1 MB` stays buffered. Leading noise without a newline makes the next valid line fail, with no resync on `DBP1\|`. | `controller_protocol.py:120` |
| H-L5 | **The "single-owner" transport takes a write lock, but read and close are unlocked.** A cross-thread `close()` races `read_available()`. Serial errors surface as raw `OSError`, not typed faults. | `controller_serial.py` |
| H-L6 | **`close()` swallows STOP failures** (`suppress(OSError, RuntimeError)`), with no event and no LED-off confirmation. | `controller_serial.py:101-112` |
| H-L7 | **The Thorlabs SDK probe may report success when the native DLLs are missing** (they load at `TLCameraSDK()`, not at import; Suspected). It only catches `ImportError` and `OSError`. | `thorlabs.py:35-47` |
| H-L8 | **The legacy Arduino firmware is not a viable base.** It selects the wavelength by parity, has no handshake or watchdog, has ISR/loop data races on 32-bit values, and can light two LEDs at once on fast strobes. Its compiled `.hex` is committed. | `old mescoscope/Arduino Codes/` |

---

## 9. Findings: GUI and threading (G)

Overall, the threading model is sound:

- no Qt object is touched off the GUI thread;
- all cross-thread signals are queued;
- GUI-to-worker calls go through locks and Events;
- there are no `wait()`, `join()`, `sleep()` or `processEvents()` calls in `gui/`.

The defects are in lifecycle handling, error surfacing and cost.

### G1 — High — A failure during close-while-recording is swallowed and the app exits (Reproduced)

**Where:** `gui/main_window.py:5137` (`if not self._close_pending:` guards the error dialog),
`:5165-5167` (`_on_thread_finished` re-closes when a close is pending), `:5230-5242`
(`closeEvent`).

**What happens.** The operator closes the window during a recording, so stop and
finalization run. Finalization then fails (disk full, validation failure, writer error). No
dialog appears and the window closes. The operator believes the data were saved. The error
and spool path exist only in `logs/dbf-errors.log`.

**Reproduced:** the engine was patched to raise `OSError(28)`, and the window was closed
100 ms after Start. The window closed with no message box.

The same suppression applies to device-check, output-test and power-measurement failures.

**Fix:** on failure with a close pending:

1. Clear `_close_pending`.
2. Show the failure dialog with the recovery spool path.
3. Let the operator close again.

### G2 — High — "Stop overdue" advice tells RWD operators to kill DBF without warning that the LEDs may stay on (Code-confirmed)

**Where:** `main_window.py:4182-4199`. The message says "…close it (End task in Task Manager
if needed), restart it and use Recover…".

**What happens.** If the hang is in camera or controller shutdown before the off sequence,
killing DBF leaves the RWD LEDs on indefinitely: the board has no watchdog (contract,
measured 2026-10-20). That can mean continuous illumination of an implanted animal. The
contract requires operator documentation to name the unit's power switch as the only
fail-safe, and this is the moment the operator needs it. The message appears only in the
status bar and the live-status label.

**Fix:**

- In RWD mode, add something like "The LEDs may still be on — switch the RWD unit off at its
  power switch before ending DBF".
- Show it in a modal dialog or a persistent banner.

### G3 — Medium — Closing the window during a recording stops it without confirmation (Reproduced)

**Where:** `main_window.py:5236-5242`. A stray close-button click or Alt+F4 ends a multi-hour
experiment. Data are finalized and the LEDs go off.

**Fix:** `QMessageBox.question` when a recording is running or armed, defaulting to *No*.

### G4 — Medium — Exceptions in Qt slots are invisible in the packaged app and drop display batches (Code-confirmed)

**Where:**

- There is no `sys.excepthook` in `src/`.
- `packaging/windows/DriftlessBundlePhotometry.spec:77` sets `console=False`, so stderr goes
  nowhere.
- `_append_live_trace_points` raises `ValueError` mid-batch (`main_window.py:4758,4769,4775`),
  as does `_on_progress` (`:4902`).

**What happens.** One bad point aborts `_drain_display` part-way. The rest of the batch's
points, marks, TTL edges, invalid spans and images are dropped from the display, and nothing
is shown or logged. The live-view path skips non-increasing timestamps (`:4077`) while the
recording path raises, which is inconsistent. Recorded data are unaffected.

**Fix:**

- Install an excepthook in `run_gui` that logs to `dbf-errors.log` and shows a banner.
- Make the display path skip and count bad points.

### G5 — Medium — Rolling dF/F on the GUI thread can take about 1 s per refresh (per-call cost measured; total Suspected)

**Where:** `main_window.py:4524-4533`. `rolling_f0` is evaluated at every history point in
view, not at the decimated display points.

**Measured:** about 43 ms per curve at the 32 000-point cap. With 9 ROIs × 3 wavelengths on
the Full horizon, that is about 1.15 s of GUI-thread work per 1 s refresh. `trace_display.py`'s
own comment (`:212-213`) notes that long GIL-holding work starved camera delivery.

**Fix:**

- Evaluate F0 only at the downsampled times, or cache bin means incrementally.
- Skip hidden rows.
- Move the computation to a worker.

### G6 — Medium — The TTL output program dialog silently truncates values and can raise (Reproduced)

**Where:** `gui/output_program.py:227-236`, `:276-281`.

**What happens.**

- Width `10.9` ms is programmed as 10 ms, and `2.9` cycles as 2, so **stimulation hardware is
  programmed differently from what the operator typed**, with no warning.
- `inf` raises `OverflowError`, which escapes `_accept` (only `ValueError` is caught), so the
  dialog silently does nothing.

**Fix:**

- Use integer spin boxes, or parse strictly and reject fractions.
- Check `math.isfinite`.
- Catch `(ValueError, OverflowError)`.

### G7 — Medium — An empty or whitespace output folder is accepted (Reproduced)

**Where:** `main_window.py:3574`; `config.py:540` (`output_directory: Path` has no
validator).

**What happens.** `""` becomes `.`, the process's working directory; for the frozen app that
may be the install folder. `"   "` creates a folder named three spaces. Relative paths are
accepted.

**Fix:** reject empty, whitespace-only and relative paths in the model, and resolve to an
absolute path.

### G8 — Medium — `main_window.py` is a 5 320-line god object (Maintainability)

**Size and coupling.** 220 methods, about 308 private attributes, and 57 defensive
`hasattr` / `getattr(self, …)` lookups, which point to init-order coupling. Several
attributes are first assigned outside `__init__`.

**Duplication:**

- QThread and worker wiring is repeated 6× (plus once in `recovery.py`).
- The `try: self._build_config() except Exception: QMessageBox.critical` block appears 10×.
- The SNR initialisation block is duplicated verbatim (`:519-531`, `:4205-4217`).
- `request_led_power`, `run` and `hand_back` are duplicated across workers.

**Dead code:**

- `kind = getattr(self, "_operation_kind", None)` in `__init__` is always None.
- The `_on_progress(append_samples=True)` branch is never used.
- `progress = Signal(object)` always emits None.
- `_camera_frame_counts` counts displayed images, not frames, yet tests treat it as a frame
  count.

`tests/test_gui.py` (2 441 lines) touches 83 private attributes 379 times, which locks in
the current structure.

**Suggested split:**

- an `OperationController` (thread lifecycle, stop, close, watchdog);
- a Qt-free `TraceHistory`/`TraceRenderer` (buffers, compaction, dF/F) with headless unit
  tests;
- separate panels for calibration/ROI, RWD hardware, events and settings binding;
- one `_start_worker()` helper.

### G — Low findings

| ID | Finding | Where | Fix |
|---|---|---|---|
| G-L1 | **Live dF/F is biased after history thinning.** The control fit is fitted on bucket extrema: measured slope 1.767 against a true 1.963, giving a spurious +2.2 % dF/F. The static median baseline drifts (−0.2/−1.8/−3.4 % at 0.5/1/3 h on a flat trace). It is display-only and labelled "approximate". | `main_window.py:4517,4535` | Use the stored bucket means and weights; freeze an exact baseline from raw samples |
| G-L2 | **"dF/F, control fit" without a 405/410 channel falls back silently to the median baseline**, while the hint still says "control fitted". | `main_window.py:4496,4534` | Show a hint or NaN |
| G-L3 | **A cancelled LED power measurement never calls `_warmup.leds_off()`**, so warm-up credit keeps growing (the warm-up prompt can be skipped) and the label stays "Measuring…". | `main_window.py:1389,1399` | Route cancel to the cleanup |
| G-L4 | **Preview and live-view rigs are constructed on the GUI thread, the recording rig on the worker thread.** Safe today (no hardware access in `__init__`), but fragile against the one-owner rule. | `gui/worker.py:87,165,220` | Construct in `_work()` |
| G-L5 | **Small synchronous file I/O on the GUI thread** (error log, watchdog arm, theme preferences). Documents folders are often on OneDrive or network shares. | `main_window.py:5169-5179`, `stop_watchdog.py` | Use a `QueueHandler` or background writer |
| G-L6 | **GC policy.** `gc_thread.py` disables automatic GC process-wide and collects on a 1 Hz GUI timer. A stalled event loop stops all collection, including garbage from the NWB writer thread. Full collections run about every 121 s. The test suite leaves GC disabled after the first window. The rationale (Qt objects freed off-thread) is sound. | `gui/gc_thread.py` | Add heap-growth heuristics and a lag watchdog; restore GC in test teardown |
| G-L7 | **A worker-constructor failure leaves `_operation_kind`/`_operation_uses_leds` set** and an unstarted `QThread(self)` parented to the window. | `main_window.py:3714-3723,3945-3948` | Build the worker first |
| G-L8 | **The stop watchdog arms only on an operator Stop.** Hangs at the end of a duration-limited run or inside finalization are not covered. `faulthandler`'s timer is process-global. Dumps and `dbf-errors.log` are never rotated. Re-arming in the same second appends to a kept dump and later deletes it. The overdue message claims "every frame recorded so far is on disk", which is untrue if the writer is the stalled part. | `gui/stop_watchdog.py`, `main_window.py:4190` | Arm for every stop; rotate; say "committed chunks" |
| G-L9 | **The recovery dialog does not log failures** and shows only the last traceback line. | `gui/recovery.py:163-165` | Log the full traceback |
| G-L10 | **Event marks are one `InfiniteLine` plus a label per mark per row** (up to 4 608 items). TTL edges were batched for exactly this repaint cost. | `main_window.py:2518-2562` | Batch like TTL edges |
| G-L11 | **Display decimation edge cases** (fuzz-tested as otherwise correct): a single-sample bucket emits a duplicate point; NaNs inside decimated buckets disappear; `break_at_gaps` can exceed the budget by one point per gap. Mailbox thinning re-enters extrema as weight-1 samples, which skews smoothing. | `gui/trace_display.py`, `gui/display_mailbox.py:72-80` | Minor |

---

## 10. Findings: release, CI, packaging and supply chain (P)

### P1 — High — Releases are not gated on CI, and the PyPI approval gate does not exist (Confirmed from GitHub)

**Evidence:**

- `.github/workflows/release.yml:3-5` triggers on `release: published` with no dependency
  on the CI workflow. Its only tests run on Ubuntu with Python 3.13 (`:21,39-42`), a
  platform DBF does not support.
- `gh run list` for `53a1ba4` (v0.4.5): `CI push main` **failure**, `CI push v0.4.5`
  **failure**, `Release v0.4.5` **success**. The wheel, sdist and Windows installer were
  published on 2026-12-01.
- `gh api …/environments`: `pypi` has `protection_rules: []`.
- `docs/releasing.md:15,49-50` instructs "require a trusted reviewer" and "Approve the
  `pypi` deployment".

**Impact:** immutable PyPI releases and the rig-PC installer can ship without the supported
Windows/macOS × 3.11–3.13 matrix passing and without human approval. The documented gate is
fictional.

**Fix:**

- Add required reviewers and a tag-only deployment policy to `pypi`.
- Add a release job that fails unless CI succeeded for `github.sha`, or run the full matrix
  inside `release.yml`.
- Run `pytest` in the Windows installer job before freezing.

### P2 — Medium — The "exact NWB/PyNWB/NDX combination" is neither pinned nor tested (Confirmed)

**Where:** `pyproject.toml:27-36` uses ranges (`pynwb>=4.0,<5`, `nwbinspector>=0.6,<1`,
`ndx-fiber-photometry>=0.2.3,<0.3`). `hdmf` and `ndx-ophys-devices` are directly relied on
(the latter is bundled in the `.spec`) but **not declared**, so they are unbounded. There is
no lockfile or constraints file. The CI step named "Install exact project constraints"
(`ci.yml:56`) installs none.

**Impact:** CI, the release build and the installer can each resolve a different NWB stack.
This breaks a contract rule, and the roadmap's Phase 1 is marked Complete although its exit
criterion "documentation identifies the tested dependency set" is unmet.

**Fix:**

- Declare and bound `hdmf` and `ndx-ophys-devices`.
- Commit per-OS/Python constraints and install with `-c` everywhere.
- Document the tested set.
- Reopen or annotate Phase 1.

### P3 — Medium — Branch and tag protection are weak (Confirmed)

**Branch:** the only ruleset (`Default`, active, on the default branch) requires PRs with
**0 approvals** and **no required status checks**, so PRs can merge with red CI.

**Tags:** there is no tag ruleset, and v0.3.15 was force-moved after a failed release.
`docs/releasing.md:4-5` nonetheless calls tags "immutable".

**Fix:**

- Require all CI jobs as status checks.
- Protect `v*` tags against update and deletion.

### P4 — Medium — Supply-chain hardening (Confirmed)

- All actions are pinned by mutable tags (`@v7`, `@v8`, `@v1.14.2`) in jobs holding
  `id-token: write` and `contents: write`.
- Build-provenance attestation is `continue-on-error: true` (`release.yml:183-184`).
- `SHA256SUMS.txt` is hosted next to the assets it covers, so it adds no independent
  integrity.
- There is no Dependabot configuration.
- The Windows installer is unsigned (acknowledged in `readme.md:152-153`).

**Fix:**

- Pin actions to commit SHAs.
- Make attestation fatal.
- Add Dependabot for actions and pip.
- Plan code signing.

### P5 — Medium — The frozen Windows build and upgrade path are tested only at release time (Confirmed)

- PyInstaller and Inno Setup run only in `release.yml:64-139`, so a PR that breaks freezing
  (for example a new dynamic import) is found only when publishing.
- The 0.4.5 "clean installer upgrades" fix (`[InstallDelete] {app}\_internal`) has no
  automated install-over-previous test.

**Fix:**

- Freeze and run `--desktop-smoke` on `windows-latest` in CI, at least on `main`.
- Add an upgrade test that installs the previous release and then the new one, and asserts
  a single `dist-info`.

### P — Low findings

| ID | Finding | Where |
|---|---|---|
| P-L1 | **CI runs twice per PR push** (`push` on all branches plus `pull_request`). Wheel smoke runs on 3.13 only. | `ci.yml:3-6,62-85` |
| P-L2 | **Release asset handling.** `gh release upload --clobber` silently replaces GitHub assets while PyPI files stay immutable. The release is public before any artifact exists, so a failed run leaves an empty public release. | `release.yml:194` |
| P-L3 | **`tools/wheel_smoke.py` uses `check=True` with captured output**, so a failure shows only `CalledProcessError` without the subprocess output. | `tools/wheel_smoke.py:27-38` |
| P-L4 | **The sdist ships the legacy archive** (`.mlapp` binaries, the compiled `.hex`, machine paths) and repository internals. Only the wheel target is configured. | `pyproject.toml:73-74` |
| P-L5 | **`upx=True` in the `.spec`.** A no-op on CI, but on a developer machine with UPX it can corrupt Qt or VmbC DLLs and trigger antivirus. | `.spec:76,91` |
| P-L6 | **No third-party licence notices** for bundled Qt (LGPL), VmbC (Allied Vision terms), HDF5 and others. Redistribution terms for VmbC are unverified (Suspected). | `.iss:30`, `.spec` |
| P-L7 | **No downgrade guard** in the installer. | `.iss` |
| P-L8 | **`.gitignore` gaps.** `*.pcap` and `*.pcapng` (the contract forbids committing USB captures), plus `*.hex`, `*.asv`, `*.dll`, `*.exe`, `wheelhouse/`, `coverage.xml`, `.idea/`, `.vscode/`. | `.gitignore` |
| P-L9 | **No static type checker in CI** although the contract requires annotations throughout, and no coverage threshold. | CI |

---

## 11. Findings: tests (T)

**Overall.** The suite is behaviour-focused: 430 test functions, and an AST scan found none
without an assertion. The RWD tests use a deterministic virtual clock and a simulated board.

**Fault gate.** All seven fault categories required by contract gate 4 have real tests: stop,
queue full, disk error, malformed controller data, dropped frame, camera loss and clock
rollover. Two qualifications:

- Disk errors are injected by monkeypatching private methods; a real ENOSPC is left to bench
  check V6.
- Clock rollover is tested at unit level only.

**Golden-NWB gate.** The gate (gate 2) is met: `test_nwb.py:102-218` checks PyNWB validation,
exact counts, dtypes and the settings round-trip. NWB Inspector runs in the finalizer.
However, the "golden" file is generated at test time rather than committed, so cross-version
read drift is only partly covered.

### T1 — Medium — A wall-clock-flaky test is what turned the v0.4.5 CI red (Confirmed)

**Where:** `tests/test_acquisition.py:716-760`. `session_stamp(config)` is computed *before*
`engine.run`, which re-stamps the session at run time. Crossing a second boundary during
setup changes the file names. The v0.4.5 CI failed exactly this way on windows/3.12 and
macos/3.13 (`…754.nwb` vs `…753.nwb`). It is unchanged in v0.4.7.

**Fix:** derive the stamp from the finalized config or `result.reports`, or inject a clock.

### T — Low findings and coverage gaps

| ID | Finding |
|---|---|
| T-L1 | **Other timing-sensitive tests.** `test_trace_display.py:161-171` asserts a wall time under 0.1 s on shared runners. `test_stop_watchdog.py:33-34` relies on a sleep-based race. Fixed `qtbot.wait(50)` calls in `test_gui.py` would be better as `waitUntil`. |
| T-L2 | **Bare `pytest` fails collection** (`ModuleNotFoundError: tools`); only `python -m pytest` works. Add `pythonpath = ["."]`. |
| T-L3 | **The version-rejection test never reaches the version check.** It edits the version but keeps the old CRC, so it asserts "checksum mismatch" (`test_controller_protocol.py:41-45`). Most `decode_message` validation branches are unexecuted. |
| T-L4 | **Version strings are hard-coded** (`test_cli.py:15`, `test_gui.py:179`), so every release edits tests. `test_release.py` never checks the real repository's metadata. |
| T-L5 | **`test_review_fixes.py` is a cross-module grab-bag**; its tests belong in their module files. `tests/rwd_bench.py:97-100` ignores its `run` parameter. |
| T-L6 | **No branch coverage, and no tests for the defects in this report**, among them: case-colliding names (S1), TTL on disabled ROIs (S2), short event logs after a crash (S3), concurrent recovery (S5), early Stop (C2), a zero dF/F baseline (C3), RWD missed first trigger in three-LED and 470+560 modes (R1), dark-window TTL (R2), the out-of-order edge window (R4), non-COMMAND forbidden IDs (R5), failure during close (G1), slot exceptions (G4), output-program input (G6), long-recording memory (S7), an end-to-end close → NWB → LEDs-off test with a real worker (the close test uses stubs), the full state-transition matrix (C-L4), and import-boundary purity (R-L6). |

---

## 12. Findings: documentation and process (D)

**Hardware-validation honesty is good.** The RWD validation results log is correctly empty.
The roadmap calls the rig validated only after V1–V8 pass. The readme scopes RWD as
"bench-tested on one R821", and no unsupported validation claim was found. The issues below
are accuracy and consistency.

| ID | Severity | Finding |
|---|---|---|
| D1 | Medium | **Roadmap status inconsistencies.** Phase 1 is "Complete" despite the unmet dependency-set criterion (P2) and "migration pending" in deliverable 4. Phase 2 is "Next" in the table but "Planned" in its section. Phase 8 is "Planned" in the table but "In progress" in its section. Phase 8 deliverable 1 says "publisher approval pending", while releases exist and approval is not actually configured (P1). |
| D2 | Low | **`docs/rwd-direct-control.md` contradicts itself.** It says no DBF code sends commands to RWD hardware yet (`:3-9`) and "nothing below has run on hardware yet" (`:168`) next to bench results. The period tolerance is given as 0.02 %, 0.2 % and 0.05 % (`:200,240,661`); the code uses 0.02 %. It says no hardware restart has happened (`:380`, `rwd-rig-validation.md:87`) while recording 103 restarts at 120 Hz (`:709-711`). It describes the output/sequencer start order backwards (`:149-150` vs `rwd_rig.py:474-475`). |
| D3 | Low | **Overclaims for the Custom protocol.** `readme.md:89-90` calls the lifecycle guard "fail-safe". `controller-protocol.md` promises canonical JSON, eight-digit checksums, ACK binding, independent sequences, heartbeat and watchdog, and "simulator-tested", none of which the code enforces (H2, H5). |
| D4 | Low | **Contract drift.** `CLAUDE.md`/`AGENTS.md` name `hardware.camera` and `hardware.controller` and "simulator and Thorlabs implementations", but the modules are `hardware/base.py`, `simulator.py`, `thorlabs.py` (probe only), `controller_protocol.py` and `controller_serial.py`. The RWD module list omits `rwd_devices` and `rwd_outputs`. |
| D5 | Low | **Stale code docstrings.** `rwd_rig.py:236-238` (`request_led_power`) describes a stop/restart with an invalid span, but the implementation changes power live. `rwd_controller_protocol.py:5-6` says nothing has been validated against hardware. `rwd_timing.py:148-149` says the board is silent with the sequencer off, which the bench log contradicts. |
| D6 | Low | **`docs/releasing.md`** still references `v0.2.1` (`:43`) and says "annotated tag", but v0.4.3 and v0.4.5 are lightweight tags. Only 0.2.0 and 0.2.1 have notes in `docs/releases/`. |
| D7 | Low | **`readme.md:57` promises "exact per-exposure commanded voltage"**, but RWD stores percent power. The PC-preparation section comes before the project introduction. |
| D8 | Info | **Version history.** 0.4.1–0.4.3 were squashed into one commit without tags. 0.4.6 was skipped. The local checkout is one release behind `origin/main`. |
| D9 | Info | **Untracked local residue.** `src/driftless_photometry/rwd/` contains only stale `__pycache__` from the removed TCP bridge, which makes `driftless_photometry.rwd` importable as an empty namespace package on this machine. It is ignored by git and harmless. |

---

## 13. Strengths

The defects above should be read against a codebase that does most things well.

- **Contract-driven design.** An explicit scientific contract, enforced identity between
  `AGENTS.md` and `CLAUDE.md`, and design records that keep code-derived and bench-confirmed
  confidence separate.
- **Configuration validation.** A discriminated `source.kind`; exact per-system wavelength
  sets with no 405/410 or 560/565 relabelling; 1–9 ROIs; unique TTL inputs; per-camera
  circle bounds; RWD exposure limits. Settings migrations are explicit, name dropped fields,
  and exports are atomic.
- **Raw-data preservation.** `uint16` is enforced, extraction never mutates frames,
  annotated views use fixed bit-depth scaling, and auto-contrast is a derived copy.
- **Recovery spool.** Chunks are fsynced, renamed into place and SHA-256 indexed. The index
  is append-only. Queues are bounded with typed back-pressure faults, and fault records are
  queued even under pressure.
- **Finalization rigour.** PyNWB validation, NWB Inspector, and an exact cell-by-cell
  round-trip of events, settings, provenance, raw frames, images and traces all run before
  promotion. Recovery resumes interrupted promotions and refuses to overwrite a mismatched
  canonical file.
- **Fault path.** On error, the source is unwound on its owner thread before disk work, a
  machine-readable fault event and invalid marker are written, and ERROR is set. Cleanup
  failures are attached, not swallowed.
- **RWD safety engineering.** `DEVICE_ENABLE(False)` goes first, every off command is
  attempted even after failures, an unconfirmed shutdown names the power switch, and the off
  sequence runs on connect. The CRC-checked codec survived a 20 000-chunk random fuzz.
  Wavelength provenance and camera index are recorded per exposure.
- **GUI architecture.** Workers own all hardware and I/O, and cross-thread calls are
  lock- or Event-based. Display history is bounded with extremum-preserving decimation
  (fuzz-verified) and never mutates acquired data.
- **Lazy vendor imports** (vmbpy, pyserial, pyvisa, the Thorlabs SDK) and dependency-injected
  factories make the hardware layer testable without SDKs.
- **Release tooling.** OIDC trusted publishing, least-privilege job permissions, a SHA-256
  manifest, frozen-app install/launch/uninstall smoke tests, and `tools/release.py`
  consistency checks.
- **Honesty.** The readme, roadmap and GUI consistently distinguish simulator evidence from
  hardware evidence.

---

## 14. Prioritised remediation plan

### Immediate (before the next animal recording or release)

1. **R1:** hold back RWD frames until every camera proves continuity, or invalidate from the
   run start. Add three-LED and 470+560 missed-first-trigger tests.
2. **R2:** never drop RWD TTL edges for lack of a nearby frame; widen the window and write
   flagged edges. **S2:** reject TTL inputs assigned only to disabled ROIs.
3. **S3:** fsync the event logs before each manifest write, and tolerate log shortfalls in
   incomplete spools. **S4:** fsync NWB files (and the directory) before deleting the spool.
4. **G1:** never close silently after a failure. **G2:** add the RWD power-switch warning to
   the stop-overdue path, as a modal or banner.
5. **P1/P3:** gate releases on green CI, add the `pypi` reviewer, require status checks on
   `main`, and protect `v*` tags. **T1:** fix the flaky stamp test.
6. **S1:** casefold output-name uniqueness and open partials with `w-`.

### Short term

7. **C2:** fix early-Stop loss. **C3/C4:** harden the dF/F watcher and move setup inside
   `try`. **C1:** validate every exposure in `run()`.
8. **R3, R4, R5, R6, R7:** robust RWD baselines, time-based edge dedup, refusal of forbidden
   IDs for all message types, firmware gating, and timestamp-based cross-camera checks.
9. **S5:** spool lock. **S6:** salvage mode. **S8:** correct the capacity estimate.
10. **P2:** declare and bound `hdmf` and `ndx-ophys-devices`, commit constraints, and
    document the tested NWB stack. **P4/P5:** pin action SHAs and freeze/upgrade-test the
    Windows build in CI.
11. **G3–G7:** close confirmation, excepthook, cheaper dF/F, strict output-program input,
    and output-folder validation.
12. **H6:** mark simulated NWB files as simulated.

### Medium term

13. **S7:** streaming or columnar finalizer with an enforced memory budget, per the
    roadmap's storage-scale gate.
14. **H1–H5:** Custom path. Implement the handshake, config-ACK, heartbeat and watchdog
    against a direction-tagged state table; fix the decoder; add fault injection to the
    simulator. Then build firmware, the CS505MU adapter and the matcher (Phases 3–5).
15. **G8:** split `main_window.py` into an operation controller, a Qt-free trace model and
    panels, with headless unit tests.
16. **D1–D7:** reconcile roadmap statuses and the RWD design record; update the contract's
    module list.
17. Add branch coverage, a coverage floor, a type checker, and an import-boundary test.

---

## 15. Appendix: reproduction notes

All reproductions ran against `git archive` exports in a temporary directory (Python 3.13,
the dependency versions in §2), using the project's own simulators. The scripts were not
added to the repository. Each can be rebuilt from the descriptions below.

| Finding | Reproduction summary | Observed |
|---|---|---|
| C1 | Subclass `SimulatedRig` to relabel frame 5 as 565 nm in a 405+470 config; run the engine; then `recover_session_spool` | `ValueError: 565 nm reference image is not an enabled channel` from both the run and recovery |
| C2 | Patch `check_storage_capacity` to call `engine.stop()`; run a 3 s realtime simulator recording | Ran 3.6 s, 90 frames, `stopped_by_request=True` |
| C3/C4 | `DffThresholdWatcher` with a zero baseline; an RWD 410+470 config without camera-2 circles plus a `dff_threshold` output | `ZeroDivisionError`; `ValueError … no camera-2 geometry`, then a second run raises "already running" |
| S1 | Two ROIs with animal IDs `m1` and `M1`, same region and label, on APFS | `FileNotFoundError` at promotion; the `m1_…nwb` file contains subject `M1`; recovery: `ROI session identity mismatch` |
| S2 | TTL input 1 assigned to `fiber_02`; `fiber_02` disabled | Spool 5 edges, NWB 1 edge, spool deleted |
| S3 | Truncate `ttl_edges.jsonl` below the manifest count in a running spool | `manifest TTL count does not match edge log`; whole spool unloadable |
| R1 | Simulated R821, 3-LED at 120 Hz and 20 Hz; camera 1 misses run 0's first trigger; re-run on v0.4.7 | `MISLABELED seq=0 cam=1 label=410 true=470`; invalid span 0.0083–0.1686 s excludes it (identical on v0.4.7) |
| R2 | Sequential excitation 1 s on / 8 s off; 8 edges in the dark window | 0 edges recorded; only an `rwd_ttl_edges_unaligned` event |
| R3 | 3-LED at 20 Hz; run-0 first frame 30 ms host-late plus one later missed trigger | `AcquisitionFault … after 3 sequencer restarts` (control: completes) |
| R4 | Corrupted first copy of edge A, then B, then A's retransmission | `TTL ticks went backwards`; recording aborted, board off |
| R5 | `RWDCommand(RESTORE_DEFAULTS, …, INFO)` through the transport | Encoded and delivered to the simulated board |
| H3 | `MessageStreamDecoder.feed(good1 + corrupt2 + good3)` then `read_available()` | seq 1 lost; seq 3 never returned |
| G1 | Patch `AcquisitionEngine.run` to raise `OSError(28)`; close the window 100 ms after Start | Window closed, no dialog, error only in the log |
| G6 | Output-program dialog: width `10.9`, cycles `2.9`, width `inf` | Programmed as 10 ms and 2 cycles; `OverflowError` escapes |
| P1 | `gh run list --commit 53a1ba4…`; `gh api …/environments` | CI failure ×2, Release success; `pypi` has no protection rules |
| T1 | CI logs of the v0.4.5 runs | `…754.nwb` vs `…753.nwb` mismatch on windows/3.12 and macos/3.13 |

*End of audit.*
