# Driftless Bundle Photometry Development Roadmap

This roadmap is the living development plan for Driftless Bundle Photometry (DBF).
It turns the scientific invariants and implementation gates in `AGENTS.md` into
sequenced work that can be planned, reviewed, tested, and released.

The roadmap describes intended work, not validated capability. A phase is complete
only when its exit criteria are supported by automated tests and, where required,
physical measurements. Simulator results never count as physical hardware
validation.

**Current baseline:** 0.4.102

**Last updated:** 2026-12-14

## Current line: 0.4.x — RWD rig validated for animal recordings

Decided 2026-11-15: the 0.4 line is the RWD rig, validated end to end on its shared
trigger grid. The Custom controller and Thorlabs camera (Phases 3–5) move to a later
version. By the owner's choice the line began at 0.4.1 (2026-11-15), with the validation
tools and the saving fixes; there is no 0.4.0. A version number alone does not mean the
rig is validated.

- **Software — done (simulator-tested):** the read-only recording audit
  (`dbf --audit-recording`), headless bench recording with scheduled sequencer
  restarts (`dbf --bench-record`, `--restart-every`), the flash-based TTL-to-exposure
  offset measurement (`--flash-line`), and proposed acceptance thresholds.
- **Software — done in 0.4.1:** about 9 times faster saving and bounded memory (the
  spool is read once per chunk into compact columns, and every check and write works on
  whole columns), about 30 times smaller files (per-exposure records numeric and
  compressed), and the PC kept awake while recording.
- **Software — done in 0.4.2:** live trace history thinned by time buckets, so the start
  of a long recording stays visible (found on a 2.5-hour rig recording, 2026-11-15).
- **Software — done in 0.4.3:** smoothing of thinned live history uses each bucket's
  sample-weighted average, so older stretches are not shown noisier than recent ones.
- **Software — done in 0.4.5:** a stop that has not reached saving after 60 s writes a
  thread dump to `logs/stop-watchdog-*.txt` and tells the operator where the spool is and
  how to recover it (2026-11-28 rig freeze after the hardware stopped). The freeze's
  cause is still open: the next dump should name it; then bound or fix the step.
- **Software — done in 0.4.7:** RWD frame rate limited to 120 Hz, and to 80 Hz with two
  LEDs (owner's decision, 2026-12-07), replacing 0.4.4's 60 Hz hold for 410 + 470 nm
  alone. On the rig that day 410 + 470 nm failed at 120 Hz and passed at 90 Hz. The
  first frame's slot can now also be proven from later frames' camera timestamps
  (simulator-tested). Open: confirm 410 + 470 nm alone at 80 Hz on the rig.
- **Software — done in 0.4.4:** 410 + 470 nm alone capped at 60 Hz so the first frame's
  wavelength can be proven (replaced in 0.4.7); the ROI count
  locks with the circles; the Camera & fiber ROIs tab no longer scrolls.
- **Software — open:** the streaming finalizer in the storage-scale gate below, only if
  V7 shows saving the longest planned session still exceeds the agreed time or memory
  budget.
- **Hardware required:** checks V1–V8 in
  [docs/rwd-rig-validation.md](docs/rwd-rig-validation.md): a clean 3 h run at 120 Hz,
  a frame-rate sweep, the restart path, the TTL-to-exposure offset, TTL start, failure
  paths with the LEDs observed, long-session saving, and display scaling.
- **Exit:** every check passes on the R821 with the owner-confirmed thresholds, and
  the results log in the validation document names each run's DBF version, settings,
  and audit file. Only then is the rig called validated, from the version that passed.

## Review follow-up gates — 2026-10-22

The Unreleased review fixes in `WHATS_NEW.md` add first-frame phase rejection,
explicit hardware cleanup, independent off commands, immediate TTL stop, complete
raw-frame verification, UTC-origin persistence, bounded GUI handoff/history, and
operator recovery controls. Their automated evidence does not close hardware gates.

- **Next, storage scale:** replace full-session Python metadata/trace loading and
  NWB event-table construction with a streaming or disk-backed finalizer. The raw
  frame stream and round-trip event comparison are bounded, but metadata still grows
  with session length. Exit: measure peak RSS through acquisition, finalization,
  validation, and interrupted-promotion recovery for a representative long recording
  with 9 ROIs; enforce a documented memory budget and retain exact counts/content.
  Measured 2026-12-11 (simulated trace-only spool, 9 ROIs, macOS, fresh process):
  loading holds about 430 B per frame and the finalizer's peak RSS grows by about
  1.6 kB per frame, about 2 GB for 3 h at 120 Hz but about 14 GB for a 24 h
  manual-stop session. A forced garbage collection between ROI files cut this by about
  17 %, but it runs on the worker thread, where collecting Qt objects deadlocks
  (`gui.gc_thread`), so it was withdrawn. The streaming finalizer is still needed for
  day-long recordings.
  0.4.98–0.4.102 (audit S7): event tables are built column-wise; recording data are
  held as narrow NumPy columns with traces as views; the 64-bit arrays NWB stores are
  built once for all ROI files; verification reads stored datasets in blocks. Measured
  2026-12-14 (same spool type, 9 ROIs, macOS). Python-tracked memory per frame: loading
  peaks at 146 B instead of 413, and saving adds 105 B instead of 215. Fresh-process
  peak RSS per frame, between 100 000 and 300 000 frames: 1.2 kB instead of 1.7 kB.
  Tests bound loading (under 160 B per frame for one ROI) and saving (under 100 B per
  frame for three ROIs, with the cycle collector off). Still open: each ROI file's
  container trees (written and read back) stay alive until Python's cycle collector
  runs. With a collection after each file, peak RSS at 300 000 frames was 455 MB
  instead of 590. Most of the remaining RSS growth is outside Python-tracked memory
  (HDF5 and the allocator). The exit criterion above is not met.
- **Hardware required, RWD reliability:** revalidate the causal first-arrival bound
  at the supported rates and under USB contention; deliberately lose the first
  frame/trigger. Exercise a failed off acknowledgement, sparse TTL stop, cancellation
  during power measurement, disk-pressure cleanup, and close. Record optical/output
  measurements and external timing references. Host-derived UTC uncertainty and TTL
  offset accuracy require measured bounds. The unit's power switch remains the only
  host-loss fail-safe.
- **Planned, operator acceptance:** test 1/3/9-fiber workflows on Windows at 100/125/150%
  display scaling, including recovery and reviewing default subject metadata. Current
  offscreen 1366 × 768 checks do not establish high-DPI or hardware usability.

## How to use this roadmap

- Work phases in dependency order. Do not bypass a failing exit criterion.
- Put user-visible changes in the `Unreleased` section of `WHATS_NEW.md` as they
  land; move them to a version section only when that version is released. Since
  0.3.0 each feature or fix the operator tests gets its own patch version (0.3.1,
  0.3.2, …) and dated section; versions are bumped locally and are not published
  (tagged, released, or uploaded to PyPI) without the owner's approval.
- Split each deliverable into an issue with an owner, acceptance tests, and links to
  any design decision or bench report it requires.
- Mark an item complete only after code, tests, documentation, and failure behavior
  are all present.
- Record physical validation with the exact hardware, firmware, wiring, software
  version, test method, and measured result.
- Revisit phase scope after every release. Add new work to the earliest phase whose
  exit criteria it affects.

## Status language

| Status | Meaning |
| --- | --- |
| Complete | Implemented and verified at the level claimed by the phase. |
| Next | The active planning target; new feature work should begin here. |
| Planned | Sequenced, but blocked by an earlier phase or an unresolved decision. |
| Hardware required | Cannot be completed honestly without the physical Windows rig. |

## Roadmap at a glance

```mermaid
flowchart LR
    P0[Phase 0<br/>0.1.5 software baseline] --> P1[Phase 1<br/>reliability and CI]
    P1 --> P2[Phase 2<br/>replay, simulator UX, and test harness]
    P2 --> P3[Phase 3<br/>timing controller]
    P2 --> P4[Phase 4<br/>camera integration]
    P3 --> P5[Phase 5<br/>integrated rig]
    P4 --> P5
    P5 --> P6[Phase 6<br/>hardware operator workflow]
    P6 --> P7[Phase 7<br/>analysis and QC]
    P7 --> P8[Phase 8<br/>release engineering]
```

Controller and camera development may proceed in parallel after the replay and
integration harness exists. They join at the integrated-rig gate. Analysis algorithms
may be prototyped with synthetic data earlier, but their phase cannot close until the
acquisition and time base feeding them have passed integrated validation.

| Phase | Outcome | Status | Primary dependency |
| --- | --- | --- | --- |
| 0 | Trace-first simulator and NWB software baseline | Complete | — |
| 1 | Repeatable software reliability and continuous integration | Complete | Phase 0 |
| 2 | Deterministic replay, simulator workflow, and integration harness | Next | Phase 1 |
| 3 | Safe deterministic timing controller | Hardware required | Phase 2 |
| 4 | Characterized CS505MU camera backend | Hardware required | Phase 2 |
| 5 | One-clock, end-to-end Windows acquisition rig | Planned | Phases 3 and 4 |
| 6 | Hardware-backed calibration and recording workflow | Planned | Phase 5 |
| 7 | Reproducible derived analysis and QC | Planned | Phases 5 and 6 |
| 8 | Installable, documented, release-quality product | In progress | All earlier gates |

## Phase 0 — 0.1.5 software baseline

**Status: Complete as the 0.1.5 baseline; known contract gaps move to Phase 1**

### Delivered

- Immutable validation for sessions, cameras, 1–9 circular fiber ROIs, 1–3
  excitation channels, and four TTL inputs.
- Deterministic wavelength schedules, controller tick handling, circular ROI masks,
  and signal extraction with unit tests.
- A simulator that emits explicit exposure identity, original `uint16` frames, and
  both TTL edge directions.
- An explicit acquisition state machine and headless acquisition engine.
- Bounded, checksummed recovery spools with background-writer failure reporting.
- NWB finalization, PyNWB validation, NWB Inspector checks, reopen verification, and
  atomic promotion of one validated file per ROI and animal.
- A trace-first PySide6/pyqtgraph demo with draggable calibration ROIs, per-ROI
  subject metadata, slider-based excitation voltage controls, and independent live
  camera panels for each excitation wavelength.
- Selectable live-trace horizons with screen-width-bounded, extrema-preserving
  display aggregation for long recordings.
- One independently scaled trace row per ROI, with wavelength overlays, per-color
  visibility controls, and Absolute or display-only dF/F rendering based on an
  explicit per-ROI/per-wavelength baseline window.
- Exact cross-ROI x-range synchronization, dominant-axis drag-box zoom,
  double-click reset, wheel-to-page routing, and styled page scrollbars.
- Versioned complete JSON save/load/default settings, redirected Windows Documents
  discovery, exact NWB settings snapshots, and warning-based legacy NWB import.
- Recoverable per-wavelength camera references and derived ROI-annotated diagnostic
  images embedded in every per-ROI NWB output.
- A versioned controller codec, lifecycle guard, and single-owner serial transport
  tested against fake serial devices.
- Source and wheel installation, a Conda environment definition, and the short
  `dbf` command.

### Baseline limitations

- The Thorlabs module detects SDK availability but is not a complete or physically
  validated camera transport.
- There is no controller firmware or electrically characterized DAC/LED driver.
- Camera frames are not yet matched to physical controller exposure records.
- There is no NWB replay service or supported derived-analysis pipeline.
- The desktop application is simulator-backed; it is not an acquisition claim for
  the physical rig.

## Phase 1 — Reliability closure and continuous integration

**Status: Complete in 0.2.0**

**0.1.6 foundation:** The versioned v1 JSON format, complete GUI save/load/default
workflow, redirected-Windows-Documents location, exact NWB settings snapshots, and
warning-based legacy NWB import are implemented with round-trip tests. Explicit
future-format migrations and broader provenance remain in this phase. The live trace
workspace also has exact cross-ROI x-range synchronization, dominant-axis drag-box
zoom, double-click reset, wheel-to-page routing, and bounded rendering tests.
The simulator GUI now requires a non-writing acquisition preflight before each
recording and invalidates that approval when recording-relevant settings change. The
same preview validation contract must be exercised by physical adapters in Phases 3-5.
The Windows/macOS Python 3.11-3.13 CI matrix and isolated core/GUI wheel smoke gates
are implemented in 0.1.6. Version 0.2.0 closes the native canonical data contract:
actual per-exposure voltage commands, host receipt times, ROI saturation QC,
excitation events, invalid intervals, runtime provenance, and recoverable spool-v1
limitations now round-trip explicitly. The 0.2.0 reliability closure adds typed
fault journaling, deterministic coverage for every listed software fault, safe spool
inspection/discovery, idempotent interrupted recovery, structured diagnostics,
storage preflight, and small-fixture capacity bounds. A future configuration version
must add its migration at the same time it is introduced; unknown versions remain
rejected.

### Goal

Make the software-only system reproducible on every supported Python and operating
system before connecting it to physical devices.

### Deliverables

1. **Continuous integration — completed in 0.1.6**
   - Run lint, formatting, unit tests, NWB validation, and wheel installation on
     Windows and macOS.
   - Exercise supported Python 3.11–3.13 versions and the exact bounded
     PyNWB/HDMF/NDX combination. The combination was only bounded, not pinned, until
     0.4.43; since then `constraints/nwb-stack.txt` names the tested set, and CI, the
     release builds, and the installer install with it.
   - Add a clean-wheel smoke test for `dbf --version`, headless acquisition, GUI
     import, and packaged logo availability.

2. **Complete fault-injection coverage — implemented in 0.2.0**
   - Retain existing stop, drop-event, non-monotonic sequence/tick, spool corruption,
     writer failure, and finalizer failure tests.
   - Add deterministic tests for queue saturation, malformed controller streams,
     camera disconnect, controller disconnect, clock discontinuity, insufficient
     disk space, GUI close while recording, and GUI close while draining.
   - Verify every failure becomes an event or surfaced error and leaves a recoverable
     spool when committed data exists.

3. **Canonical data-contract closure — implemented in 0.2.0**
   - Persist actual commanded intensity for every exposure instead of reconstructing
     it from the initial channel configuration.
   - Add explicit excitation-event records alongside camera exposure, TTL, dropped-
     frame, and system-event records.
   - Represent bad continuous spans in `invalid_times`/`TimeIntervals` and retain the
     source event or reason that created each interval.
   - Add round-trip assertions for every required table, column, dtype, unit, count,
     stable `fiber_id`, raw camera frame ID, and controller tick.
   - Preserve host receipt time and extracted saturation metrics as provenance/QC
     rather than calculating them and then dropping them during finalization.

4. **Configuration and provenance — implemented** (settings v1 and v2 migrate to v3 with
   explicit warnings; runtime provenance in every NWB)
   - Maintain the implemented versioned v1 on-disk session configuration format and
     its complete save, load, default, and NWB restoration workflows.
   - Add explicit migration or rejection rules when a future configuration format is
     introduced; unknown formats are already rejected rather than silently repaired.
   - Capture application, dependency, operating-system, adapter, and protocol
     versions in the final NWB provenance.

5. **Recovery workflow — implemented in 0.2.0**
   - Discover incomplete spools safely without scanning unrelated directories.
   - Report recoverable counts and acquisition completeness before finalization.
   - Make recovery idempotent and test interrupted recovery itself.

6. **Observability and capacity limits — implemented in 0.2.0**
   - Define structured diagnostics for queue depth, write latency, dropped frames,
     clock residuals, and finalization progress.
   - Establish tested bounds for simulator throughput, raw-frame retention, and
     spool growth.
   - Keep live trace rendering bounded by display width through selectable horizons
     and extrema-preserving aggregation, independent of recording duration.

### Exit criteria

- The full software suite passes from a clean install on Windows and macOS for every
  supported Python version in CI.
- Every required fault has a regression test proving that data loss or corruption is
  never silent.
- A generated golden session has exact frame, trace, event, TTL, and ROI counts and
  passes both PyNWB validation and NWB Inspector.
- Per-exposure sequence, wavelength, controller tick, and commanded intensity survive
  simulator acquisition, spool recovery, NWB finalization, and reopen exactly.
- Excitation events and invalid continuous spans are represented explicitly rather
  than inferred from frame order or error text.
- The recovery tool can finalize complete and incomplete spools without modifying
  the original committed records.
- Documentation identifies the tested dependency set and known platform limits.

## Phase 2 — Replay, simulator workflow, and physical-integration harness

**Status: Next; Phase 1 is complete**

### Goal

Create the hardware-free reader, complete simulator-backed operator workflow, and
adapter test harness required to develop physical camera and controller integrations
without weakening regression coverage on macOS or machines without vendor SDKs.

### Retired: RWD read-only bridge track

Versions 0.2.0–0.2.1 shipped a read-only client for the fluorescence/event TCP stream
exported by RWD's software, with its own spool and trace-only NWB writer. It was
validated only against synthetic servers. It was removed after 0.2.1 because the RWD
direct-control track below records RWD hardware through the full camera path without
RWD's software in the loop. Recover any leftover `*.rwd-spool` with DBF 0.2.1.

### RWD direct-control track

Approved 2026-10-20. DBF drives the RWD controller board and photometry cameras
itself and records through the shared camera acquisition path, under the scoped
wavelength-identity exception in [the design record](docs/rwd-direct-control.md) and
the agent contract. Setup offers exactly two systems: Custom and RWD.

0. **Two-system setup — implemented.** Settings v3 select `custom` or `rwd`; v1/v2
   files migrate with explicit warnings. RWD mode can be configured but every preview,
   acquisition, spool, and NWB entry point refuses it until step 5.
1. **Controller codec and USB-capture decoder — implemented, not hardware validated**
   - Pure codec for the recovered serial protocol, checked against frames produced by
     OFRS's own encoder, with fragmentation, escaping, malformed-frame, and unsafe-command
     tests.
   - Offline USBPcap decoder and `--decode-rwd-usb-capture` CLI, with synthetic
     pcap/pcapng fixtures.
2. **Bench capture of OFRS traffic — hardware required; first probe done 2026-10-20**
   - Host bench tests confirmed the framing, CRC, acks, handshake, heartbeat, LED power
     and enable, continuous and three-LED interleaved modes, and the sequencer start and
     stop against a physical controller. Camera tests confirmed per-LED trigger routing
     (410/470 to camera 1, 560 to camera 2), the frame rate as a total trigger rate, and
     a 410 → 470 → 560 interleave. Phase tests showed that every sequencer restart (50
     of 50) begins on the cycle's first LED, and that stopping truncates the exposure in
     flight. The exposure field is the per-trigger LED pulse length, read in the byte
     order sent. Host-loss tests showed that the LEDs stay on through host silence, an
     unclosed port, and USB unplug, so DBF must own the off path. TTL input edges carry a
     1 ms board-clock timestamp and are reliably reported only while the sequencer
     runs. An
     Output 1 → Input 2 loopback confirmed the output frequency and pulse width to the
     millisecond. Still needed: the resync sequence as OFRS performs it, from an OFRS
     capture.
   - Follow [the bench-capture procedure](docs/rwd-direct-bench-capture.md); promote real
     frames to golden fixtures and close the design record's open questions.
3. **Serial transport — implemented; simulator-tested and checked on an R821**
4. **Alvium camera adapter — implemented; simulator-tested and checked on an R821**
5. **RWD rig source with phase-derived wavelength identity and gap detection —
   implemented; bench-checked on one R821.** Records the phase-derived provenance in every NWB and lifts the step-0
   refusals. Parts:
   1. System profile and settings — implemented. Exact 410/560 nm wavelengths, percent
      power, per-fiber camera-2 circles, profile-driven validation and GUI, and
      migration of v2 RWD settings to runnable RWD settings.
   2. Rig source with phase assignment, gap detection, and board-clock TTL timing —
      implemented and tested against simulated board and cameras; not yet run on
      hardware.
   3. Camera-aware ROI extraction and NWB — implemented; spool schema v3 and RWD
      NWB layout tested end to end against simulated hardware.
   4. GUI RWD controls: COM port, camera-2 ROI placement, preview, and TTL outputs —
      implemented and tested with the simulated R821.
   5. Bench validation on the R821 and an operator guide — done 2026-10-20.
      - Previews and recordings at 15, 20, 30, and 50 Hz with all three LEDs had
        exact trigger grids, correct camera routing, and the LEDs off after every
        run.
      - The bench found and fixed the board's 10 µs period truncation, controller
        retransmissions, and a 50 Hz host-loop stall.
      - Operators follow docs/rwd-direct-operator-guide.md.
6. **Bench characterization — hardware required**
   - LED/trigger timing, disconnect and watchdog LED state, TTL latency, and clock drift
     must be measured before any animal recording.
   - For RWD, still open:
     - the absolute TTL-to-exposure offset, which needs a reference such as a
       camera's exposure-active output wired to a board input;
     - the restart path on hardware;
     - whether TTL outputs pause during a restart;
     - where the board's timer step changes between 30 and 120 Hz;
     - a clean multi-hour run at 120 Hz with 64 camera buffers and an idle host. A
       4 h run at 20 Hz passed on 2026-10-21. A 2.5 h run at 120 Hz completed the same
       day with 103 restarts (0.24 % invalid), mostly while the host ran test suites.
     - whether the cameras are triggered while a TTL start waits with the LEDs dark,
       and the start latency on hardware.
7. **OFRS acquisition features DBF lacked — in progress (user-approved 2026-10-21)**
   - Done in simulation: the Devices panel; typed ROI diameters (40–544 px); the
     LED warm-up reminder; start and stop options (delay, TTL, manual); event
     marking (keys, buttons, named TTL events by pulse width; spool v5); sequential
     duty-cycle excitation; live dF/F with a control-fit F0; TTL output programs
     with manual and dF/F triggers, stimulation marking, and an output test.
     A Thorlabs PM100/PM400 **Measure power** button (pyvisa), not yet tried with
     a physical meter.
   - Also done (0.3.0): ROI names on circles and saved maps; a Rows menu to choose
     which traces are shown; TTL markers and per-ROI notes; TTL inputs assigned to
     ROIs; mean reference images and auto-contrast ROI maps; one folder per recording
     with a session log; separate gain per camera; faster NWB saving.
   - Needs the bench: sequential excitation's pause and relight on the R821; output
     program timing against a looped-back input; **Measure power** with a physical
     PM100/PM400.
   - Out of scope by the user's choice (2026-10-21): behavior video and OFRS's
     analysis module. The 2026-10-24 review in item 9 suggests reconsidering both.
8. **Setup and quality features 0.3.1–0.3.7 — implemented and simulator-tested
   (2026-10-24); bench validation pending**
   - Done in simulation: ROI lock and apply-diameter-to-all (0.3.1); patch-cord
     bleach (0.3.2); per-ROI signal checks for dark, sudden change, and drift (0.3.3);
     fiber crosstalk test (0.3.4); LED and camera timing preview (0.3.5); dark and
     light themes (0.3.6); per-ROI spectral SNR per wavelength (0.3.7). Bleach and
     crosstalk results, signal warnings, and SNR are logged in recordings.
   - Needs the bench, before any of these are relied on:
     - **Bleach:** run it on the R821 with the fiber ends capped; confirm the LEDs
       switch off when it ends and when it is stopped early, and measure the
       autofluorescence drop it gives (for example 470 nm counts before and after
       10 min at 80 %).
     - **Crosstalk:** run the test on a real bundle with a fluorescent target and
       record the table per wavelength; agree an acceptance limit.
     - **Signal checks:** tune the first-guess thresholds (dark below 50 counts for
       2 s; 30 % sudden change; 30 % drift from the first 10 s) on real recordings,
       including a deliberately disconnected and a bumped fiber.
     - **SNR:** record at 120 Hz (40 Hz per wavelength) and compare DBF's live SNR
       with `compute_snr` in `dataAnalysis/fiberphotometry` on the same NWB. DBF's
       numpy Welch has not been compared with scipy on real data, and DBF detrends
       with a quadratic over 2 min where the analysis code subtracts its
       photobleaching fit. Decide whether 410 nm SNR is useful; the analysis code
       skips it.
     - **Timing preview:** check the drawn pulse and exposure timing against a
       measured trigger and LED trace.
     - **Themes:** check the light theme on the rig's monitor at 100/125/150 %
       scaling.
9. **Feature backlog — from the 2026-10-24 review of Doric, Neurophotometrics, TDT,
   Plexon, and pyPhotometry, and from operator requests; not started**
   Ranked by expected value for a multi-animal bundle lab:
   1. **Behavior video recorded in sync:** one or two USB cameras, with frame times
      on DBF's session clock, stored in the NWB (TDT, Neurophotometrics, Doric). Needs
      a decision on cameras and triggering, and reverses the 2026-10-21 scope choice.
   2. **Live event-triggered average:** dF/F around each TTL event or marker, per ROI,
      updating during the session (pyPhotometry). Builds on the existing TTL event
      classification.
   3. **Offline analysis or export:** bleach correction, z-score, event-triggered
      averages and heatmaps across animals, or a CSV and GuPPy/pMAT-compatible export
      from the NWB files (all vendors and GuPPy/pMAT). Phase 7 covers the analysis
      side.
   4. **Named presets per rig or bundle:** a list of saved settings, including ROI
      layouts, that loads in one click (Neurophotometrics, Doric). DBF has Save/Load
      JSON and a default only.
   5. **Recording in repeating periods, each saved as its own file,** for long
      sessions (Neurophotometrics, RWD).
   6. **Controlling several rigs from one window** (pyPhotometry).
   7. **A searchable session database** built from the NWB metadata (TDT).
   8. **A live per-fiber heatmap** for many ROIs (Plexon).
   9. **An optional raw camera video** for re-extracting ROIs later (Doric,
      Neurophotometrics); DBF saves reference images only.
   10. **A sync output with random pulse intervals** for aligning with ephys or
       behavior rigs (pyPhotometry).
   11. **A scripting API** for automated protocols (TDT, Neurophotometrics).
   12. **A pop-out trace window** for a second monitor, beside the in-place Rows
       view (operator request, 2026-10-24).
   - Smaller items left from 2026-10-24:
     - Record the git commit (and whether the tree had uncommitted edits) in the
       session log and NWB provenance, so a recording names its exact build.
     - Saving speed: each ROI file still takes about 2-3 s to write and validate.
       Consider reusing the loaded NWB schema across files; see the storage-scale
       gate above. (Images and numeric event columns are compressed since 0.3.10,
       about 5x smaller files.)
     - Publish 0.3.x: tag and GitHub release (which uploads to PyPI) once the owner
       approves; see Phase 8.

### Deliverables

1. **Read-only NWB service**
   - Open DBF-authored NWB files, verify required schema elements, and reconstruct
     trace samples, camera frames, exposure/excitation identity, TTL edges, drops,
     invalid spans, and system events from explicit stored fields.
   - Support deterministic unpaced replay for tests and recorded-time pacing for the
     GUI without modifying the source file.

2. **Shared runtime interfaces**
   - Separate camera, controller, exposure/frame matcher, and clock-mapping services
     behind dependency-injected interfaces used by simulator, replay, and physical
     implementations.
   - Integrate tick unwrapping and linear clock mapping into the runtime path, including
     residuals, rollover, reset, and discontinuity behavior.

3. **Matcher and fault fixtures**
   - Build deterministic fixtures for event/frame lead-lag, missing and duplicated
     records, out-of-order delivery, frame-ID gaps, tick rollover, controller reset,
     and clock discontinuity.
   - Capture only small, non-sensitive metadata or synthetic frame fixtures from
     physical observations and keep large recordings out of the repository.

4. **Replay-facing diagnostics**
   - Expose the same typed trace, frame, TTL, drop, system, and timing-QC records used
     by live acquisition.
   - Make playback state and recorded acquisition state distinct so replay can never
     issue physical hardware commands.

5. **Simulator-backed operator workflow**
   - Expose full subject/session metadata, camera settings, shared frame rate, TTL
     labels/edge choices, channel order/voltage, and stable ROI IDs, labels,
     locations, indicators, centers, and radii.
   - Save and load versioned profiles with exact round-trip tests.
   - Add calibration/focus/saturation aids, preflight checks, disk estimates,
     completion summaries, and startup spool recovery without waiting for hardware.
   - Add replay navigation and fault-state presentation through the same headless
     services used by tests.

### Exit criteria

- Replaying a golden NWB reproduces exact sequence, wavelength, voltage, tick, frame,
  trace, TTL, invalid-span, and event identity on Windows and macOS.
- Every physical-adapter fault case has a simulator or replay fixture where feasible.
- Matcher and clock behavior are fully testable without a camera, controller, serial
  port, or vendor SDK.
- Replay is read-only, deterministic when unpaced, and never mutates raw or derived
  datasets.
- A saved profile round-trips every persisted field exactly, and simulator preflight
  blocks invalid metadata, ROI bounds, no enabled channel, output collisions, and
  insufficient estimated disk.
- At 1280×720 and 150% scaling, recording-critical controls remain reachable and have
  tested keyboard focus order and accessible names.
- Start, stop, close, completion, failure, and recovery flows pass without blocking
  the GUI event loop or losing a committed spool.

## Phase 3 — Deterministic timing controller and electrical safety

**Status: Hardware required; depends on Phase 2**

### Goal

Implement and characterize the controller that owns camera triggers, excitation
gates, commanded intensity, and all behavioral TTL timestamps on one clock.

### Deliverables

1. **Hardware decisions**
   - Select the controller, true DAC or validated external DAC, LED drivers, voltage
     references, connectors, and safe default states.
   - Document logic levels, grounding, isolation, current limits, and the electrical
     interface to the camera and behavior system.
   - Freeze numerical acceptance thresholds, protocol payload semantics, independent
     transport/exposure/TTL sequences, ACK correlation, heartbeat cadence, and state
     mapping before implementation or measurement.

2. **Firmware**
   - Implement the versioned `DBP1` HELLO/READY, CONFIG/ACK, ARM, START, STOP,
     EXPOSURE, TTL, HEARTBEAT, and ERROR contract.
   - Emit independent monotonic exposure and TTL sequences plus raw controller ticks.
   - Enforce watchdog, disconnect, reset, malformed-command, and firmware-error
     paths that synchronously disable LED gates and drive DAC outputs safe.
   - Make scheduling independent of host and GUI timing.

3. **Host integration**
   - Complete configuration negotiation, acknowledgement validation, heartbeat, and
     explicit lifecycle handling in the Python controller adapter.
   - Surface malformed records, CRC failures, missing sequences, resets, and watchdog
     trips as typed acquisition events or fatal errors as appropriate.
   - Provide a protocol simulator so firmware-independent tests remain available.

4. **Bench characterization**
   - Measure DAC transfer function, noise, settling, gate leakage, trigger width,
     schedule jitter, clock drift, rollover behavior, watchdog latency, and STOP-to-
     LED-off latency.
   - Characterize TTL thresholds, pulse-width limits, edge latency, simultaneous
     four-line activity, and maximum sustained event rate.
   - Test power-up, cable removal, host crash, controller reset, and serial corruption.
   - Store schematics, firmware version, instruments, methods, raw measurements, and
     pass/fail thresholds in a versioned validation report.

### Exit criteria

- Oscilloscope and photodiode measurements demonstrate exactly one excitation gate
  per exposure and safe LED-off behavior on every tested failure path.
- Commanded 0–5 V values are measured, bounded, repeatable, and traceable to the
  exposure records saved by the host.
- Sequence, tick, and TTL records survive rollover and sustained-load tests without
  silent loss.
- Firmware and host protocol versions are compatible, reported, and persisted.
- Electrical safe states are verified with dummy loads before the camera trigger or
  full-power excitation hardware is connected.

## Phase 4 — Thorlabs CS505MU camera integration

**Status: Hardware required; depends on Phase 2**

### Goal

Replace SDK detection with a single-owner, externally triggered camera adapter whose
behavior is measured on the supported Windows system.

### Deliverables

1. **Camera adapter**
   - Open, configure, arm, stream, stop, and close the camera through lazy vendor SDK
     imports.
   - Preserve original `uint16` pixels and vendor frame identifiers.
   - Expose exposure, gain, sensor bit depth, trigger mode, frame size, and supported
     hardware crop constraints through typed configuration and capability queries.

2. **Thread and queue ownership**
   - Give the SDK/camera one owner thread and feed bounded queues without touching the
     GUI or HDF5 writer from that thread.
   - Detect incomplete frames, frame-ID gaps, timeouts, disconnects, and queue
     pressure explicitly.

3. **Calibration and performance**
   - Verify orientation, pixel coordinates, ROI placement, crop alignment, exposure
     semantics, bit-depth packing, black level, saturation behavior, and trigger
     polarity.
   - Measure sustained throughput for 1–3 interleaved wavelengths with and without
     raw-frame retention.
   - Establish exposure and readout limits that prevent impossible configurations.

4. **Simulator/replay parity**
   - Keep the physical adapter behind the existing camera interface.
   - Add captured-metadata fixtures and replay tests that run without the SDK or
     hardware.

### Exit criteria

- A Windows bench test records known triggered sequences without unexplained frame
  loss or pixel normalization.
- Orientation, frame IDs, crop behavior, and acquisition limits are documented with
  measured evidence.
- Camera loss and timeout tests transition to `ERROR`, stop the controller, preserve
  committed data, and never hang the owner thread.
- Simulator mode remains fully usable on machines without the vendor SDK.

## Phase 5 — Integrated one-clock acquisition rig

**Status: Planned; depends on Phases 3 and 4**

### Goal

Join controller exposure records, camera frames, and TTL edges into one forensic,
shared-time-base session.

### Deliverables

1. **Exposure/frame matching**
   - Match every frame to an explicit controller exposure sequence and wavelength;
     never infer identity from parity or modulo.
   - Define behavior for missing, duplicate, late, or out-of-order records and retain
     evidence for reconstruction.

2. **Clock mapping**
   - Unwrap controller ticks and map them to NWB session seconds with fit residuals,
     discontinuity detection, and preserved raw ticks.
   - Keep camera frame IDs, controller exposure sequences, commanded intensity, and
     host receipt times as separate provenance fields.

3. **Coordinated lifecycle**
   - Drive `DISCONNECTED -> READY -> CALIBRATING -> ARMED -> RECORDING -> DRAINING ->
     READY` through the acquisition service, not the GUI.
   - Make `ERROR` reachable from every active state with deterministic camera close,
     controller STOP, LED-off verification, queue drain policy, and spool preservation.

4. **System characterization**
   - Measure trigger-to-exposure delay, excitation overlap, TTL timestamp accuracy,
     clock drift, long-run frame loss, queue headroom, write latency, and shutdown
     latency.
   - Run short fault tests and extended soak tests with raw frames both enabled and
     disabled.

### Exit criteria

- Every retained frame has one explicit, consistent exposure identity and wavelength.
- Camera, excitation, and TTL timing meet documented tolerances on the shared clock.
- Sustained bench recordings complete, validate, reopen, and match independent frame,
  exposure, trace, and event counts exactly.
- Disconnect, watchdog, disk-full, stop, and application-close tests leave LEDs off
  and committed data observable or recoverable.

## Phase 6 — Hardware-backed operator acquisition workflow

**Status: Planned; depends on Phase 5**

### Goal

Connect the simulator-tested Phase 2 workflow to the validated rig so operators can
configure, calibrate, record, drain, and recover a physical session safely.

### Deliverables

1. **Connection and readiness**
   - Select simulator or physical adapters explicitly and display camera, controller,
     firmware, protocol, and watchdog status.
   - Block arming until configuration acknowledgement, disk capacity, output path,
     enabled channels, ROI geometry, and required metadata are valid.

2. **Calibration**
   - Provide limited-rate live preview, focus and saturation aids, camera crop tools,
     and stable ROI IDs, labels, positions, and radii.
   - Save a full-frame calibration image and the final authoritative ROI table.
   - Keep excitation intensity controls bounded and route all changes through the
     controller configuration protocol.

3. **Recording and diagnostics**
   - Show trace quality, wavelength identity, TTL activity, dropped frames, queue
     pressure, elapsed time, disk estimate, and current lifecycle state without
     polling hardware from the GUI thread.
   - Make STOP, drain, validation, completion, and errors visually distinct.

4. **Session and recovery UX**
   - Save/load versioned presets and require confirmation of subject/session metadata.
   - Detect recoverable spools at startup and guide the operator without silently
     overwriting or deleting them.
   - Provide a session completion summary with canonical output path, validation
     result, stopped-versus-duration status, and exact frame, trace, TTL, exposure,
     drop, and system-event counts.

### Exit criteria

- A trained operator can complete calibration, a bench recording, normal stop, and
  recovery using the GUI without command-line intervention.
- The GUI stays responsive during streaming and finalization and never owns a device
  or HDF5 writer.
- Invalid transitions and unsafe configuration changes are blocked with actionable
  messages.
- Preflight prevents `ARM` for unavailable devices, unacknowledged controller
  configuration, output collision, insufficient disk, or any invalid persisted field.
- Usability tests cover 1, 3, and 9 fibers and every supported wavelength combination.

## Phase 7 — Derived analysis and quality control

**Status: Planned; depends on validated Phase 5 data and the Phase 6 workflow**

### Goal

Make completed sessions reproducible and scientifically inspectable without changing
or replacing raw data.

### Deliverables

1. **Review and analysis interface**
   - Extend the Phase 2 reader with seek, pause, trace and TTL overlays, calibration
     images, optional raw-frame viewing, invalid-span display, and QC summaries.
   - Keep review state separate from acquisition state and make saved analysis an
     explicit user action.

2. **Derived photometry processing**
   - Add explicitly parameterized control fitting, motion correction, baseline
     estimation, dF/F, robust z-score, and optional event-aligned summaries.
   - Store every derived result in a new immutable processing dataset with method,
     parameters, software version, inputs, and timestamps.
   - Never overwrite raw per-wavelength response series.

3. **Quality-control outputs**
   - Report saturation, bleaching trend, signal range, noise, control-fit residuals,
     dropped exposures, timestamp discontinuities, clock-fit residuals, and invalid
     time spans per fiber and channel.
   - Link QC flags to raw frames/events where available and preserve manual exclusions
     separately from automated flags.

4. **Validation fixtures**
   - Create deterministic synthetic datasets with known signals, motion artifacts,
     drops, discontinuities, and expected derived outputs.
   - Compare analysis numerically across supported platforms and dependency versions.

### Exit criteria

- Review and analysis operate on the exact identities and ordering verified by the
  Phase 2 replay service.
- Derived algorithms recover known synthetic ground truth within documented tolerances.
- Every processed output is traceable to immutable raw inputs and exact parameters.
- QC detects the seeded failure modes without converting them into corrected raw data.

## Phase 8 — Packaging, release, and operational readiness

**Status: In progress; distribution automation implemented in 0.2.1, while clean-machine,
signing, documentation, and hardware qualification still depend on earlier gates**

### Goal

Deliver a reproducible installation and an honest, supportable release for routine
use on the validated Windows configuration while retaining cross-platform simulator,
replay, analysis, and GUI-demo support.

### Deliverables

1. **Distribution — automated in 0.2.1; publishing since 0.2.1; reviewer gate open**
   - Publish `driftless-bundle-photometry` under the full PyPI name using trusted
     publishing and attestations. Trusted publishing is registered and in use. Since
     0.4.17 nothing is built or published unless the full CI passes on the release
     tag. Still the owner's to do: require a reviewer on the `pypi` environment and
     protect `v*` tags (repository settings).
   - Keep `dbf` as the short command and Conda environment name.
   - Build wheel and source distribution from the release tag, install and exercise
     the wheel outside the source tree, and validate both artifacts before publishing
     directly to PyPI. Implemented in 0.2.1.
   - Build a Windows desktop package with the application icon and validate per-user
     install/launch/uninstall behavior. Implemented unsigned in 0.2.1; code signing
     and clean-machine qualification remain open.

2. **Clean-machine qualification**
   - Test installation, launch, simulator acquisition, recovery, NWB validation,
     replay, and uninstall on clean supported systems.
   - Verify physical adapter installation separately with the documented SDK and
     driver versions.

3. **Documentation and support**
   - Publish operator, hardware setup, calibration, data-format, recovery,
     troubleshooting, analysis, and developer guides.
   - Provide a compatibility matrix, known limitations, safety warnings, example
     configuration, and small synthetic NWB example.

4. **Release process — version and artifact synchronization implemented in 0.2.1**
   - Require a clean changelog, version agreement across package/UI/artifacts,
     reproducible validation reports, and release approval.
   - Define deprecation and configuration/NWB migration policies.
   - Archive checksums, build provenance, dependency set, firmware, schematics, and
     hardware validation reports for each hardware-capable release.
   - Move completed `WHATS_NEW.md` entries into a dated version section and recreate
     an empty `Unreleased` section.

### Exit criteria

- Clean machines can install and execute every capability claimed for their platform.
- PyPI artifacts, desktop artifacts, source tag, UI version, firmware compatibility,
  and documentation all identify the same release.
- The validated Windows rig passes the complete acquisition, fault, safety, and soak
  checklist with archived evidence.
- Known limitations clearly separate simulator, best-effort, bench-validated, and
  scientifically validated capabilities.

## Cross-cutting requirements for every phase

### Evidence and claim ladder

Use the narrowest claim supported by the evidence:

1. **Unit-tested** — pure logic or codec tests only.
2. **Simulator-tested** — the deterministic software path has passed.
3. **Hardware-in-the-loop tested** — a real device communicated, possibly with dummy
   loads, but the full signal chain was not characterized.
4. **Bench-validated** — named hardware and software versions passed quantified tests
   with archived measurements.
5. **End-to-end validated** — camera, controller, optical path, faults, timing, and NWB
   counts passed together.
6. **Experiment-ready** — end-to-end evidence plus applicable local safety and research
   approvals are complete.

Never generalize one camera, SDK, Windows build, or controller revision to untested
combinations. Never call commanded voltage calibrated optical power without photodiode
evidence, and never call timing synchronized without reporting latency, jitter, drift,
and test duration.

### Data integrity

- Preserve raw camera values, raw controller ticks, frame IDs, exposure sequences,
  TTL edges, and original configuration.
- Never silently drop records or promote an unvalidated partial file to `.nwb`.
- Keep corrections and analysis in separate derived datasets.

### Timing and safety

- The controller remains the exposure-critical timing authority.
- The GUI never bit-bangs LEDs or schedules wavelength changes.
- Every active-state failure has a deterministic cleanup path and safe LED-off result.

### Architecture

- Device-owning objects and the HDF5/NWB writer each retain one owner thread.
- Queues remain bounded and expose pressure or overflow.
- Hardware adapters keep simulator/replay substitutes and lazy optional imports.

### Verification

- Public behavior changes include tests; bugs include regression tests.
- `ruff`, `pytest`, NWB validation, NWB Inspector, count verification, and clean-wheel
  installation remain release gates.
- Physical capability claims cite measurements, not simulator behavior.

## Provisional release milestones

These versions are planning targets, not promises. Scope and validation decide when a
version is ready; dates do not override failed gates. Phase numbers express technical
dependencies and do not have a one-to-one relationship with version numbers.

| Version | Intended milestone |
| --- | --- |
| 0.1.x | Software baseline, installability, documentation, and corrective fixes |
| 0.2.0 | Reliability closure, CI matrix, versioned configuration, recovery UX |
| 0.2.1 | Windows installer and synchronized GitHub/PyPI automation |
| 0.3.0 | Controller and camera prototypes with separate bench reports |
| 0.3.x | RWD setup and quality features, one patch version per tested feature (0.3.1–0.3.7 on 2026-10-24) |
| 0.4.x | RWD rig validated for animal recordings on its shared trigger grid ([checks](docs/rwd-rig-validation.md)), from 0.4.1; then bench-validated RWD features from the 0.3.x list, one patch version each |
| 0.5.0 | Operator workflow, replay, analysis, and QC preview |
| later | Custom controller and Thorlabs camera integrated rig (Phases 3–5), unscheduled |
| 0.9.0 | Clean-machine, documentation, and release-candidate qualification |
| 1.0.0 | Clean-machine release backed by full hardware, safety, and soak evidence |

## Open decisions to resolve through issues

- Controller/MCU, DAC, LED-driver, connector, isolation, and watchdog implementation.
- Camera trigger polarity, pulse-width limits, SDK/driver support matrix, and hardware
  crop policy.
- Quantitative timing, jitter, drift, queue, saturation, and shutdown acceptance
  thresholds.
- Default derived-analysis methods and the boundary between acquisition QC and
  exploratory analysis.
- Code-signing policy, PyPI trusted-publisher ownership, and release approval roles.
- Supported upgrade and compatibility policy for configuration files, controller
  firmware, and DBF-authored NWB files.

Each decision should produce a short design record before implementation and, when
hardware is involved, a linked validation report before the relevant phase closes.
