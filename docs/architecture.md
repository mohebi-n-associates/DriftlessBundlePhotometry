# Architecture and implementation gates

## Purpose

This application acquires camera frames from the proximal face of a fiber bundle,
coordinates interleaved excitation, extracts circular-ROI fluorescence signals,
timestamps behavioral TTL edges, and produces one validated NWB file per ROI and
animal.

The main display is a live trace workspace. The image view is a calibration and
diagnostic tool rather than the primary acquisition interface.

## Runtime data flow

```text
Controller scheduler ---> exposure/wavelength records ----+
                                                        matcher
Camera worker ----------> uint16 frames -------------------+
                                                          |
                              +---------------------------+
                              |
                              +--> circular ROI extractor --> trace/QC stream
                              |
                              +--> per-wavelength reference image spool
                              |
                              +--> optional bounded raw-frame spool

Per-exposure command, host-receipt, and saturation QC -----> provenance stream

TTL interrupt records -------------------------------------> event stream

trace + event + optional frame streams --> per-ROI NWB finalizer --> validate --> ROI files
```

The controller provides sequence identity and deterministic timing. The acquisition
coordinator verifies rather than invents wavelength assignments. The simulator uses
the same contracts.

Session settings use a discriminated acquisition system. `custom` selects DBF's own
camera/controller contracts in this document and their simulator. `rwd` selects RWD
photometry hardware driven directly by DBF, as described in
[the RWD direct-control design record](rwd-direct-control.md). Both systems produce
camera frames, so both are validated against camera ROI bounds and enabled excitation
channels, and both feed the same frame, ROI, spool, and NWB path. The preview,
acquisition, spool, and NWB services accept both. The GUI workers get their source
from a rig factory: `RWDRig` for RWD settings, and the simulator, which stands in
for the Custom system only, otherwise.

The RWD backend (`hardware.rwd_rig`) works under a scoped, documented exception to
the wavelength rule above. The RWD controller reports no per-exposure records, so
identity is phase-derived from each sequencer restart, combined with camera identity,
and checked by hardware frame-ID and timestamp gap detection. Every RWD exposure
records its wavelength source as phase-derived (`wavelength_source` code 1 in NWB files
since 0.4.1, the text `"phase_derived"` before). RWD frames carry a camera index:
camera-2 frames (560 nm) are measured with each fiber's camera-2 circle. Controller
frames are flag-delimited and CRC-checked, so the codec reports each malformed frame
and resumes at the next flag.

Camera ROI samples are projected into immutable live points with four fields:
session-relative display time, stable `fiber_id`, exact source wavelength, and raw
camera ROI value. The GUI keeps one timestamp/value buffer per fiber and wavelength.
This adapter is presentation-only. Acquisition records continue directly to the
canonical spool without passing through the display projection.

The desktop system selector is part of the persisted settings workflow. Both systems
show camera ROI, excitation-voltage, raw-frame, and wavelength-image controls. Custom
mode retains its mandatory preview, and so does RWD mode. RWD mode adds a panel
with the no-fail-safe warning, the controller port, and TTL output pulse trains.
The calibration view shows the two RWD cameras side by side, each with its own fiber
circles, next to the frame rate, exposure, and gain controls. **Live view** streams either system's cameras for focusing and ROI
placement, with nothing validated or recorded. It throttles the display to 15 frames
per second per camera and wavelength and stops itself after 10 minutes. Optional
auto contrast stretches only the displayed image. Live smoothing is an elapsed-time trailing mean
applied after horizon selection and before optional dF/F display conversion; it
operates only on bounded GUI buffers.

The read-only bridge to RWD's exported TCP stream, with its trace-only spool and NWB
writer, existed in 0.2.0–0.2.1 and was removed in favor of direct control.

## Initial delivery gates

### Gate 0 — contracts and golden file

- Validated configuration models enforce 1–9 circular ROIs, unique TTL lines, and
  1–3 enabled wavelengths.
- Tick rollover and wavelength scheduling have unit tests.
- ROI extraction has numerical tests and never mutates source frames.
- A two-fiber, three-wavelength NWB fixture round-trips frames, traces, frame events,
  excitation events, actual commanded voltages, host receipt times, saturation QC,
  invalid intervals, TTL edges, ROI geometry, runtime provenance, and metadata.
- PyNWB validation and NWB Inspector pass at the pinned dependency versions.

### Gate 1 — headless acquisition

- Deterministic simulator emits explicit exposure records and synthetic TTL edges.
- State transitions are enforced.
- Optional frames are written through a bounded, committed chunk spool.
- Before arming, a conservative volume check estimates spool plus per-ROI NWB growth,
  including copied raw frames/reference images and a fixed free-space reserve.
- Progress snapshots expose queue depth/capacity, peak queue pressure, committed
  chunks/frames, last/maximum chunk latency, sequence drops, and host/controller
  transport-offset residuals. Finalization reports preparing, writing, validating,
  promotion, and completion as typed stages.
- Stop drains committed data and finalizes the NWB file.
- Typed source/coordinator faults stop the source first, then drain a machine-readable
  system event and zero-duration invalid marker before closing an incomplete spool.
  A writer failure remains a surfaced error even when the failed writer cannot commit
  its own fault record.
- Interrupted spools are discoverable and recoverable. Discovery examines only direct
  `*.photometry-spool` children of the output root, plus the per-session folders that
  versions before 0.4.4 kept their spools in. Inspection checksum-validates records
  before showing counts or completeness.

### Gate 2 — desktop demo

- PySide6 GUI configures a session and runs the same headless engine in a worker.
- pyqtgraph renders live traces and a limited-rate calibration image.
- Live trace horizons use a screen-width point budget and anchored min/max
  decimation; the display path never changes acquisition or stored samples.
- Live traces use one independently scaled row per ROI and overlay the enabled
  wavelengths. Visibility and Absolute/dF/F controls are display state; each dF/F
  baseline is calculated independently per ROI and wavelength and is not persisted
  as raw data. The *control fit* mode takes each signal's F0 from the isosbestic
  control (410 nm on RWD, 405 nm on Custom): the control is interpolated onto the
  signal's sample times and fitted by least squares over the recording so far, using
  at most 20 000 samples (`fitted_control_f0`).
- The trace history, its thinning and every dF/F mode live in the Qt-free
  `gui.trace_model.TraceStore`, unit-tested headless. Once a trace's history is thinned
  to bucket extremes (so brief peaks stay visible), the control fit and rolling F0 use
  each bucket's average and sample count rather than the extremes, whose noise biased
  the fitted slope, and the static baseline uses the trace's raw opening samples, kept
  unthinned, so it stays exact.
- ROI rows receive one explicit shared numeric x-range rather than relying on
  geometry-dependent plot linking. The trace canvas routes wheel input to the parent
  page; dominant-axis drag boxes zoom x or y only, and double-click restores the
  selected horizon plus automatic y-ranges.
- A versioned JSON settings model round-trips every validated configuration field and
  is applied to the GUI as one unit. Startup defaults use the operator's visible
  Documents folder rather than a repository or hidden application directory.
- UI remains responsive during recording and finalization.
- macOS offscreen smoke test and manual demo pass.

### Gate 3 — physical hardware

- Thorlabs SDK adapter is tested on Windows with the CS505MU.
- Camera orientation, trigger semantics, frame IDs, ROI constraints, and sustained
  throughput are measured.
- Controller protocol and 0–5 V intensity hardware pass oscilloscope/photodiode tests.
- TTL edges, camera exposure, and excitation gates are demonstrated on one clock.
- Disconnect, watchdog, disk-full, stop, and application-close tests leave LEDs off.

## Per-ROI NWB organization

Every configured ROI maps to one animal and one self-contained NWB file. Several
ROIs may map to the same animal when it carries more than one fiber; their files are
told apart by fiber ID, and they must agree on the animal's age and sex. The file
contains that ROI's single-column fluorescence series and subject metadata. Shared
session timing, TTL edges, exposure provenance, calibration imagery, and optional
raw frames are copied into each file so it remains independently interpretable.
For every wavelength observed, it also contains the original unnormalized uint16
reference frame and a derived fixed-scale RGB view with that file's ROI outlined.

```text
NWBFile
├── general/devices
├── general/lab_meta_data/FiberPhotometry
├── acquisition
│   ├── raw_fluorescence_405
│   ├── raw_fluorescence_470
│   ├── raw_fluorescence_565
│   └── camera_frames              # optional
├── events
│   ├── camera_frames
│   ├── excitation_events
│   ├── ttl_edges
│   └── system_events
├── intervals
│   └── invalid_times
└── processing/photometry
    ├── camera_rois
    ├── calibration_images
    ├── wavelength_roi_images      # raw reference + annotated view per wavelength
    └── future derived signals/QC
```

All time-series timestamps are explicit seconds from the NWB session reference time.
Raw controller ticks, camera frame IDs, actual commanded voltages, host receipt
times, and the represented ROI's saturation fraction are retained as separate event
columns. Commanded-voltage stimulus series contain one value for every observed
exposure. Derived signals never replace raw response series.

Every frame event also records its camera index, the camera's own hardware timestamp
(or -1), and its wavelength source. RWD files differ where the hardware differs:

- two Alvium photodetectors, `rwd_camera_1` and `rwd_camera_2`, each linked from the
  FiberPhotometryTable rows it images;
- `led_<nm>_commanded_power` stimulus series in percent instead of commanded-voltage
  series, and a `commanded_power_percent` event column instead of
  `commanded_voltage_v`;
- camera-2 circle columns in `camera_rois`, with each wavelength's ROI overlay drawn
  on its own camera's geometry;
- a raw `camera_frames` series that interleaves both cameras in exposure order, with
  no single device; its control codes follow the system's wavelength order.

Every per-ROI NWB also carries a
`scratch/driftless_bundle_photometry_settings_json` value. This is a versioned JSON
provenance snapshot, not a competing scientific data representation. It includes all
configured ROIs even though each canonical output contains one animal's traces, so
any current-format file restores the whole setup exactly. The legacy importer can
assemble sibling DBF files written before this snapshot existed, but it reports
unrecoverable legacy fields instead of presenting inferred defaults as exact
provenance.

The separate `scratch/driftless_runtime_provenance_json` snapshot records the exact
application, Python, operating-system, dependency, adapter, and protocol versions.
Recovery spool schema v5 persists the per-exposure provenance needed to reconstruct
these fields, including camera index, commanded power, wavelength source, and camera
timestamps. It also logs event marks (`event_marks.jsonl`): operator markers and
named TTL pulses, which each NWB file holds in an `event_marks` events table. Schema-v4
spools load with no event marks. Schema-v2 spools load with camera 1, controller-reported wavelengths, and
no camera timestamps. Schema-v1 spools remain readable, but recovery adds an explicit invalid
interval over the affected recording because actual host receipt times and dynamic
voltage commands were not historically available.

Recovery treats the per-ROI outputs as a validated set. A retry verifies session,
subject, full settings, runtime provenance, exposure identities/timestamps, trace
values, images, and event counts before reusing an existing final or partial file.
This allows safe resumption after interruption between validation and promotion.
Invalid partials may be regenerated from the unchanged committed spool; a mismatched
canonical `.nwb` is surfaced and never replaced automatically.
Promotion renames each validated partial without ever replacing a file: Windows' rename
refuses an existing name, and on POSIX a hard link is made (refused atomically if the
name is taken) before the partial name is removed, so a file that appears under the
final name at the last instant is kept and reported. Promotion of a set is not one
atomic step: a file held open elsewhere can stop it partway, which recovery resumes.
Each animal folder's session log, written only after the whole set was promoted, ends
its file list with `NWB file set complete: N of N ROI files validated and promoted`;
a log without that line marks an unfinished set.

Software capacity gates use small deterministic fixtures: 300 frames/s trace-only
and 60 frames/s with retained 32 × 24 `uint16` frames, each for one ROI and one
non-realtime simulated second. They prove bounded-queue correctness at those fixture
sizes, not sustained physical-camera performance. Windows CS505MU rates, full-frame
raw retention, disk headroom, and long-run latency remain bench measurements.

## Known hardware boundary

The current repository does not contain a validated Python CS505MU driver or a
validated controller design. Simulator success proves software behavior only. The
hardware gate requires the actual Windows system, camera, LED driver/DAC, controller,
and timing measurement equipment.
