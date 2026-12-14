# What's New

This document tracks user-visible changes as they are made. Add work to
**Unreleased** first, including changes that have not shipped yet. When publishing a
version, move its completed entries into a dated version section.

## Unreleased

_No unreleased changes._

## 0.4.102 - 2026-12-14

### Changed

- Saving a recording needs less memory (audit S7). Recording data are now held as one
  array per field in narrow types instead of 64-bit copies, and each wavelength's trace
  is a view of them rather than a copy. Saving builds the 64-bit arrays that NWB files
  store once for all ROI files instead of once per file. Checking each written file now
  reads it back a block at a time instead of a whole column at a time. Measured with
  nine ROIs: loading a spool peaks at about 146 B per frame instead of 413, and saving
  adds about 105 B per frame instead of 215. The process's peak memory still grows by
  about 1.2 kB per frame (1.7 kB before), so day-long recordings still need the
  streaming finalizer on the roadmap. The files are identical in content: the same
  values, types and counts. New tests bound loading and saving memory per frame, the
  saving test as a slope across two recording lengths.
- `AcquisitionData` (used by scripts that write NWB files) holds its per-frame fields as
  `Column`s, its wavelength sources as codes read as names, and the trace values of every
  frame in `frame_values`; `traces` presents them per wavelength. `append_frame` refuses
  a trace sample that does not describe its frame's exposure.

## 0.4.101 - 2026-12-14

### Changed

- The fiber array settings (number of ROIs, the circle lock, and each ROI's tab with
  its label, animal, brain region, sensor and circle diameters) are now their own panel,
  `gui/fiber_panel.py`, with its own tests. Nothing changes for the operator. Part of
  splitting the main window (audit G8).

## 0.4.100 - 2026-12-14

### Changed

- The camera settings (frame rate, exposure, per-camera gain and the RWD timing preview)
  are now their own panel, `gui/camera_panel.py`, with its own tests. The frame-rate cap
  for two RWD LEDs and the restore when that selection is left now live in the panel.
  The shared slider-and-typed-value link moved to `gui/slider_entry.py`. Nothing changes
  for the operator. Part of splitting the main window (audit G8).

## 0.4.99 - 2026-12-13

### Changed

- The update check and its window are now their own module, `gui/update_prompt.py`.
  Nothing changes for the operator. Part of splitting the main window (audit G8).

## 0.4.98 - 2026-12-13

### Changed

- Saving long recordings with many TTL edges, marks or dropped-frame events is faster:
  those tables are now written column by column instead of row by row. On a 20 000-frame
  test with 20 000 TTL edges and nine ROIs, saving took 45 s instead of 110 s. The files
  are identical in content and layout. A new test bounds the memory that loading a
  spool holds per frame (part of audit S7).

## 0.4.97 - 2026-12-13

### Changed

- The TTL inputs and events settings (inputs to record and their ROIs, operator
  markers, named TTL events) are now their own panel, `gui/event_panel.py`, with its
  own tests. Nothing changes for the operator. Part of splitting the main window (audit
  G8).

## 0.4.96 - 2026-12-13

### Changed

- `tests/test_review_fixes.py`, a grab-bag of regressions from an earlier review, is
  split up: each test now lives with its module's tests (GUI, recovery, RWD devices,
  trace display, display mailbox). No test changed (audit T-L5).

## 0.4.95 - 2026-12-13

### Changed

- CI now type-checks the package with mypy and requires at least 90 % line coverage
  (currently 92 %) on one test job. Modules that had type errors when checking began
  are listed in `pyproject.toml` and are to come off that list as they are fixed. The
  first fixes found a dialog method that shadowed Qt's own `QDialog.result()` (audit
  P-L9).

## 0.4.94 - 2026-12-13

### Added

- The Windows build now includes `THIRD_PARTY_NOTICES.txt` beside the program. It holds
  the licence of every package the build bundles (Python, Qt for Python, HDF5 through
  h5py, NumPy, the NWB libraries and, for RWD rigs, Allied Vision's VmbC through vmbpy),
  generated from the build environment itself. Packages whose wheels ship no licence
  text are named with their licence and where to find it. For Qt, that includes the
  LGPL source and replacement notice (audit P-L6).

## 0.4.93 - 2026-12-13

### Fixed

- Saving can never overwrite a file. Promotion now renames each validated partial
  without replacing: Windows' rename refuses an existing name, and on macOS and Linux a
  hard link is refused atomically if the name is taken. Before, a file saved under the
  final name between DBF's check and its rename was overwritten.
- Each session log's NWB file list now ends with "NWB file set complete: N of N ROI
  files validated and promoted", written only after the whole set is in place, so a
  log without it marks an unfinished set (audit S-L2).

## 0.4.92 - 2026-12-13

### Changed

- The error log and the display preferences (theme, the startup update check) are now
  written on a background thread, in order, instead of on the window's thread. A
  Documents folder on OneDrive or a network share can no longer freeze the window
  while it writes. Pending writes finish before DBF exits (audit G-L5).

## 0.4.91 - 2026-12-13

### Fixed

- Garbage collection now catches up after the window stalls. DBF collects only on the
  window's thread, so nothing is collected while that thread is stuck, including the
  NWB writer's garbage. Once the window runs again, DBF collects everything at once,
  and it does the same after a burst of allocations. It checks four times a second
  instead of once.
- Stalls of 10 s or more go to `logs/dbf-errors.log` ("Window unresponsive"), so a
  frozen display can be diagnosed afterwards. Acquisition and saving are unaffected
  (audit G-L6).

## 0.4.90 - 2026-12-13

### Fixed

- The stop watchdog now covers every stop, not only the operator's. It is armed when a
  preview or recording reaches its time limit and stops by itself, and through saving,
  re-armed at each step. Saving that makes no progress for 15 minutes is dumped and
  reported ("Saving has made no progress for 15 minutes"), without the LED warning,
  since the LEDs are already off.
- Re-arming within the same second no longer appends to, and later deletes, a dump
  kept from an earlier overdue stop. Each dump has its own name, and only the newest 20
  are kept (audit G-L8).

## 0.4.89 - 2026-12-13

### Fixed

- Live traces break their line at a short dF/F gap (a NaN, say) even when it falls
  inside one decimation bucket. They used to be drawn straight across it.
- A flat stretch of trace no longer sends the same point twice to the plot.
- When the display falls behind and its mailbox aggregates trace points, each kept
  point now carries how many samples it stands for and their average. Smoothing and
  live dF/F then average the samples, not the kept extremes. Recorded data were never
  affected (audit G-L11).
- A test of operator-mark timing allowed only 10 ms of host delay and failed on a loaded
  Windows CI runner; it now checks the mark is never early and at most 100 ms late.

## 0.4.88 - 2026-12-13

### Changed

- The RWD hardware panel (devices, LED power and warm-up, controller port, TTL output
  pulse trains) is now its own widget, `gui/rwd_panel.py`, with its own tests. It
  shows state and asks the window to act; the window still runs every hardware task
  on its worker thread. Nothing changes for the operator. Part of splitting the main
  window (audit G8).

## 0.4.87 - 2026-12-13

### Fixed

- Live dF/F stays accurate on long recordings. Once the display history is thinned to
  bucket extremes (after about an hour), the control fit and the rolling F0 now use
  each bucket's average and sample count instead of the extremes, whose noise biased
  them: on a simulated three-hour recording the fitted control's slope came out 10 %
  low, so F0 drifted by up to 1.2 %. The median baseline now comes from the
  recording's first samples, which are kept unthinned, instead of drifting by up to
  3.4 % after three hours. Recorded data were never affected (audit G-L1).

## 0.4.86 - 2026-12-13

### Changed

- The live trace history, its thinning and every dF/F mode now live in a Qt-free
  `TraceStore` (`gui/trace_model.py`) with its own headless tests. The main window only
  draws what it returns. Nothing changes for the operator. Part of splitting the main
  window (audit G8).

## 0.4.85 - 2026-12-13

### Changed

- The main window checks the settings through one helper before every preview,
  recording, live view, bleach, device check, power measurement and output test, and
  resets its live SNR through one method. Unused code paths are gone, and the counter of
  camera images shown is no longer named as if it counted acquired frames. Nothing
  changes for the operator. Part of splitting the main window (audit G8).

## 0.4.84 - 2026-12-13

### Changed

- Every background task (preview, live view, recording, device check, LED power
  measurement, output test, and recovery) now starts its thread through one helper, and
  every worker shares one base class. The seven copies of the wiring could drift apart;
  now a result is always handled before the window learns that the thread has ended.
  Nothing changes for the operator. First step of splitting the main window (audit G8).

## 0.4.83 - 2026-12-11

### Changed

- Event marks are cheaper to draw. Each mark keeps its labelled line on one trace row,
  and the other rows share one batched item per colour, as TTL edges already did. A
  long session with many marks no longer slows every repaint. Display only.

## 0.4.82 - 2026-12-11

### Fixed

- Preview and live view now build their rig (the RWD controller and cameras, or the
  simulator) on their own worker thread, as recordings already did, rather than on the
  GUI thread. LED-power and gain changes made in the moment before the rig exists are
  applied once it does, and a Stop pressed that early still stops it.

## 0.4.81 - 2026-12-11

### Changed

- The Windows installer now asks before installing an older DBF over a newer one, and a
  silent install refuses. This protects installers from this version on; installers
  published earlier have no such check.

## 0.4.80 - 2026-12-11

### Changed

- Tests no longer depend on fixed sleeps for Qt layout or for the stop watchdog's dump.
  They wait for the condition they check, so a loaded CI runner cannot fail them.

## 0.4.79 - 2026-12-11

### Fixed

- The "Stop overdue" warning no longer promises that every frame is already saved. It
  says the committed frames are in the recovery spool, and that the last few seconds
  may be missing if the disk is what is stuck.

## 0.4.78 - 2026-12-11

### Changed

- CI runs once per change: on pull requests and on pushes to `main`, not also on every
  push to any branch.
- Publishing a release no longer silently replaces GitHub release assets that already
  exist (PyPI files can never be replaced either). Rebuilding a release needs a new
  version.

## 0.4.77 - 2026-12-11

### Changed

- The source release (sdist) now holds only the package, its tests, tools, and
  documentation. It no longer ships the legacy MATLAB/Arduino archive.
- The Windows build no longer asks PyInstaller to compress with UPX, which can corrupt
  Qt and Vimba X DLLs and trigger antivirus scanners.
- `.gitignore` now covers USB captures (`*.pcap`, `*.pcapng`), firmware and vendor
  binaries, and editor folders.

### Fixed

- A failing wheel smoke test now prints the failed command's output instead of only
  `CalledProcessError`.

## 0.4.76 - 2026-12-11

### Fixed

- With **dF/F, control fit** selected but no 405/410 nm control enabled, the hint under
  the traces now says the median baseline is used instead. Before, it still said the
  control was fitted.

## 0.4.75 - 2026-12-11

### Fixed

- A failed spool recovery in the **Recover an interrupted recording…** dialog is now
  written in full to `logs/dbf-errors.log`, and the dialog says where to find it.
  Before, only the last line of the error was shown, and nothing was logged.
- `logs/dbf-errors.log` moves to `dbf-errors.log.1` once it passes 5 MB, so it can no
  longer grow without limit.

## 0.4.74 - 2026-12-11

### Fixed

- If a preview, live view, or recording cannot even be set up (its worker fails to
  build), the window no longer stays marked as busy, with an unused thread attached.
  A recording that fails this way now shows the failure instead of leaving
  "STARTING..." on screen.

## 0.4.73 - 2026-12-11

### Fixed

- Cancelling an LED power measurement now stops the LED warm-up clock and says the
  measurement was cancelled. Before, the warm-up clock kept counting as if the LEDs
  were on, which could skip the warm-up prompt, and the label stayed "Measuring…".

## 0.4.72 - 2026-12-11

### Fixed

- Custom controller transport: a STOP that cannot be sent when the port closes is now
  reported as a controller-disconnect fault (after the port is released) instead of
  being ignored. When an error is already closing the transport, the unsent STOP is
  attached as a note to that error.
- Custom controller transport: serial-port errors now come out as
  controller-disconnect faults instead of raw `OSError`. One lock now covers sending,
  reading, and closing, so a close from another thread cannot race a read.
- The Thorlabs SDK check no longer claims more than it knows: the Python module can
  import without its native DLLs, which load only when a camera opens. It also
  reports, instead of raising, any error from the vendor module's import.

## 0.4.71 - 2026-12-11

### Fixed

- RWD settings now require an exposure in whole 10 µs steps, the unit the controller
  times its LED pulse in. Before, an exposure such as 10 005 µs (possible only in
  hand-edited settings) was rounded for the LED but not for the camera, so the two
  differed slightly. The GUI already offered only 10 µs steps.

## 0.4.70 - 2026-12-11

### Fixed

- RWD: an input set to record only rising (or only falling) edges no longer drops the
  other edges without a trace. Each such recording gets an `rwd_ttl_edges_not_selected`
  event counting them per input.

## 0.4.69 - 2026-12-11

### Fixed

- The Custom controller protocol decoder now accepts only the canonical spelling of a
  message: sorted keys, no spaces, no duplicate keys, and no `NaN` or `Infinity`. The
  checksum must be exactly eight upper-case hexadecimal digits and `version` must be
  the integer 1. Before, `"version": true`, a `0x`-prefixed checksum, and reordered
  or duplicated keys were accepted. The rules are now written down in
  `docs/controller-protocol.md`.

## 0.4.68 - 2026-12-11

### Fixed

- RWD: when the board's answer to "start the sequencer" is lost, DBF no longer sends
  the start again to a board that may already be running, which could restart its LED
  cycle mid-exposure. It stops the sequencer, discards any frames it triggered, and
  starts it once more. The recording notes this as an `rwd_enable_retried` event.

## 0.4.67 - 2026-12-11

### Fixed

- A wavelength that was enabled but never observed (a recording stopped within its
  first excitation cycle) now has an empty raw-fluorescence series in every file, as it
  already had an empty commanded series. Every enabled wavelength now has the same
  datasets.

### Changed

- The `system_events` table says what `recording_started` and `recording_stopped` mark:
  the span of recorded frames, whatever ended the recording. A fault that ended it is
  recorded as its own event.

## 0.4.66 - 2026-12-11

### Fixed

- The NWB Inspector's data-orientation check now applies to every series except the
  raw camera frames. It used to be switched off for the whole file, so a transposed
  trace would have been saved without complaint.

### Changed

- The tests now run the Inspector at every importance level on Custom and RWD
  recordings and fail on any message not on a documented list of accepted ones.

## 0.4.65 - 2026-12-11

### Fixed

- The session log, settings, and ROI-map files beside each animal's NWB files are now
  written to a temporary file and renamed into place. A crash or full disk can no longer
  leave a torn copy.

## 0.4.64 - 2026-12-11

### Fixed

- `dbf --audit-recording` on a folder no longer stops at the first Custom recording or
  other NWB file. It audits the RWD recordings and lists the rest as skipped.
- The audit no longer fails a TTL input set to record only rising (or only falling)
  edges for "repeating" them.
- Measuring TTL flash offsets no longer crashes on a wavelength with an empty trace.

## 0.4.63 - 2026-12-11

### Fixed

- A recording whose file names would be too long for the file system, or (on Windows)
  whose paths would pass 259 characters, is now refused before it starts. Before, the
  problem appeared only when the files were saved at the end. An output file that
  already exists is also refused at the start.
- Windows device names (`CON`, `NUL`, `COM1` …) and IDs made only of dots or
  underscores can no longer be used as animal IDs, because they cannot name a folder.
- Recordings keep the recording computer's time zone. Recovering one on a computer in
  another time zone now resumes it under the same file names instead of writing a
  second set.
- Recovery moves files out of an old `<root>/<session ID>/` folder only for recordings
  made by DBF 0.4.3 or earlier. An output folder that happened to share the session's
  name was wrongly left for its parent.
- The first spool chunk of a recording no longer rewrites the manifest twice. The
  extra synced write added in 0.4.62 slowed the first commit on slow disks.

## 0.4.62 - 2026-12-11

### Fixed

- A crash in the moment between writing a spool chunk and indexing it no longer loses
  that chunk silently. Recovery loads it and records a
  `spool_unindexed_chunk_recovered` system event. A chunk that was still being written
  is reported as lost (`spool_partial_chunk`) and its time is marked invalid.
- A crash just after the first chunk was indexed could leave a spool that would not
  load ("no committed calibration image"). The reference images are now recorded
  before the index names the chunk, and older spools left in that state load, with a
  `spool_reference_unverified` event.

## 0.4.61 - 2026-12-11

### Fixed

- **Development: a macOS-only test no longer runs, and fails, on Windows.** A test of
  how DBF reports the Thorlabs camera SDK as unavailable on non-Windows systems lost
  its "skip on Windows" marker in 0.4.41, so the Windows test runs failed. No change to
  the application.

## 0.4.60 - 2026-12-11

### Fixed

- **RWD: Ctrl+C while switching the LEDs off no longer leaves some on.** Pressing Ctrl+C
  in a command-line run while DBF was sending the unit's off commands skipped the
  remaining ones, so some LEDs stayed enabled at their last power. Every off command is
  now still sent, and then the interrupt takes effect.
- **RWD: nothing is sent to a USB device that is not an RWD controller.** If the chosen
  port belonged to another device, DBF still sent it the RWD off commands, about four
  seconds of them, and then warned "RWD shutdown unconfirmed". It now sends nothing
  once the device never answers like an RWD controller.
- **RWD: error reports from the controller are logged.** Error messages from the unit
  were ignored; they now appear as `rwd_controller_notice` events in the session log.
- **USB capture decoding: a damaged capture file gives a clear error** instead of a
  Python parsing error.

## 0.4.59 - 2026-12-11

### Fixed

- **`dbf --inspect-spools` lists every recovery copy, even if one is damaged.** One
  unreadable recovery copy stopped the listing with an error, hiding the others. Now
  each damaged copy is listed with its error, beside the readable ones.
- **Saving never overwrites a file that appears during saving.** DBF checks for
  existing files before saving. If another program created a file with the same name
  while the NWB files were being written and checked, the final rename replaced it.
  DBF now stops instead and keeps its own validated file for recovery.
- **Each NWB file records the HDF5 library version.** The software versions stored in
  each file now include h5py and the HDF5 library that wrote the file.

## 0.4.58 - 2026-12-11

### Fixed

- **The live SNR reading ignores gaps in the trace.** The live signal-to-noise reading
  treated the last two minutes as evenly sampled, even when they spanned a dark window
  of sequential excitation or a sequencer restart. The gap distorted the reading, which
  is also written to the session log. It now uses only the stretch after the latest
  gap, and shows no value until that stretch is a minute long.

## 0.4.57 - 2026-12-11

### Fixed

- **A note can no longer be filed under an ROI that saves no file.** Through the
  programming interface, a note could name an ROI that was turned off or did not
  exist. It was accepted and then saved nowhere. Such notes are now refused with the
  ROI named. The desktop app already offered only enabled ROIs, so its behaviour is
  unchanged.

## 0.4.56 - 2026-12-11

### Fixed

- **Settings that cannot work are refused up front.**
  - A fiber circle smaller than 1 pixel in radius was accepted, then made the recording
    fail at its first frame; the minimum radius is now 1 pixel.
  - The Custom (simulated) system's frame rate is now limited to 1–1000 Hz. It had no
    upper limit, and a huge value sized the recording buffer accordingly.
- **Camera values above the chosen bit depth are reported.** If a camera delivers
  numbers larger than its configured bit depth allows (for example data shifted into
  the high bits), every fiber reads as saturated. DBF now logs a
  `camera_values_over_bit_depth` event, once per recording, telling you to check the
  camera's pixel format.

## 0.4.55 - 2026-12-11

### Fixed

- **Misspelled settings are reported instead of silently ignored.** A hand-edited
  settings file with a misspelled entry, such as `recording_duration` instead of
  `recording_duration_s`, loaded with the default value and no warning. DBF now lists
  every entry it does not recognise, with its position (for example `camera.exposure`
  or `rois[1].radius`), in the same notice it shows for older settings files.

## 0.4.54 - 2026-12-11

### Fixed

- **Development: stricter internal checks.**
  - The recording state machine now refuses a transition to the state it is already
    in, such as starting a recording twice, as the project's rules require; before, it
    let it pass silently.
  - The camera-crop helper no longer leaves out the outermost pixels of a fiber
    circle. It is not yet used by recordings.

## 0.4.53 - 2026-12-11

### Fixed

- **Command-line mistakes give a clear message instead of a crash report.**
  - A negative or non-numeric `--duration`, or a missing folder for `--inspect-spools`
    or `--recover-spool`, now prints a usage message instead of a Python traceback.
  - `--bench-record` now checks its `--output` and `--duration` overrides. A duration
    beyond the 24-hour limit was accepted and then made the saved settings impossible
    to reload from the NWB files.
  - Restoring settings from older NWB files now finds a session's other ROI files even
    when the session name contains `[`, `]`, or `*`.

## 0.4.52 - 2026-12-11

### Fixed

- **Development: `pytest` works on its own, and version bumps no longer edit tests.**
  Running the `pytest` command (rather than `python -m pytest`) failed to find the
  release tooling the tests use. Two tests also spelled out the current version number,
  so every release had to edit them; they now compare against `pyproject.toml`, which
  also catches a stale development install. No change to the application.

## 0.4.51 - 2026-12-11

### Changed

- **Readme and release guide corrected.**
  - The readme now opens with what DBF is before the PC-preparation advice.
  - It no longer says every exposure records a commanded voltage: RWD records percent
    power.
  - The release guide gives the exact command for the annotated release tag it asks
    for (some earlier tags were made without it) and says where release notes come
    from.

## 0.4.50 - 2026-12-11

### Changed

- **Development: the project's architecture rules match the code, and a test enforces
  them.** The agent contract (`CLAUDE.md` / `AGENTS.md`) named two modules that do not
  exist and left out the RWD device-check and output-program modules. It now names the
  real modules and states that no Thorlabs camera implementation exists yet. A new test
  checks that the protocol, timing, ROI, and acquisition modules load no device or GUI
  library. No change to the application.

## 0.4.49 - 2026-12-11

### Changed

- **RWD documentation corrected.** The RWD design record and rig-validation guide
  disagreed with themselves and with the code:
  - The record said DBF did not yet drive RWD hardware, and that nothing had run on
    hardware.
  - Restart history: the guides said no restart had happened on the bench, though a
    bench run logged 103.
  - The trigger-period tolerance was given as 0.2 % in one place; the code uses
    0.02 %.
  - Output start order: the record had the TTL outputs starting before the LED
    sequence, but they start right after it.

  These are now consistent. Three code comments were updated the same way: LED power
  changes no longer restart the sequence, the controller codec is partly
  bench-confirmed, and TTL edges are only sometimes reported while the sequence is
  stopped.

## 0.4.48 - 2026-12-11

### Changed

- **Roadmap brought up to date.** Phase statuses now agree between the summary table
  and each phase's section:
  - Phase 2 is next.
  - Phase 8, release engineering, is in progress.
  - Phase 1's settings migration and pinned NWB stack are recorded as done.

  Publishing is recorded as working, with the remaining owner settings (a required
  reviewer for PyPI, protected release tags) listed. The storage-scale item now holds
  the measured memory use of saving long recordings.

## 0.4.47 - 2026-12-11

### Changed

- **The Windows app and installer are checked on every change, not only at release.**
  Pull requests and changes to `main` now build the self-contained Windows app, run it,
  build the installer, and install it over the latest published release. The check
  confirms that exactly one copy of DBF remains after the upgrade (the 0.4.5 fix), that
  the upgraded app starts, and that it uninstalls cleanly. Problems such as a missing
  module in the frozen app now show up before a release is attempted.

## 0.4.46 - 2026-12-11

### Fixed

- **Development: fewer false test failures on slow build machines.** Tests that wait
  for a background recording or device check gave up after 5–15 s, which a busy shared
  CI runner sometimes exceeded (0.4.17's Windows run failed this way). They now allow
  up to 60 s and still finish as soon as the work is done. A speed check on trace
  smoothing allows 0.5 s instead of 0.1 s; it still catches the slow method it guards
  against. No change to the application.

## 0.4.45 - 2026-12-11

### Fixed

- **The recovery copy no longer syncs empty logs to disk.** Since 0.4.12 the event logs
  are saved to disk before each update of the recovery copy's counts. That was done
  for all four logs every time, even when nothing had been written to them, adding
  needless disk waits early in a recording. It is enough to sync the logs that changed,
  which keeps the same crash safety. On a slow Windows build machine the extra waits
  made a test's small queue overflow.

## 0.4.44 - 2026-12-11

### Changed

- **Release builds are harder to tamper with.**
  - Every GitHub Action the build and release steps run is now pinned to an exact,
    unchangeable version, so a moved or compromised action tag cannot change what runs
    with publishing rights. Dependabot proposes updates to those pins.
  - Release files are attached only once their build provenance has been recorded,
    rather than when that step quietly fails.

## 0.4.43 - 2026-12-11

### Changed

- **Every build uses the exact NWB software combination DBF is tested with.** The
  libraries that write NWB files (PyNWB, HDMF, the fiber-photometry extension, and NWB
  Inspector) were allowed to float within version ranges. Two of them were not listed
  at all, so CI, a release, and the Windows installer could each use a different
  combination. `constraints/nwb-stack.txt` now pins the tested versions, and CI, the
  release builds, and the installer all install with it. The developer install
  instructions use it too.

## 0.4.42 - 2026-12-11

### Added

- **The simulator can inject faults, for testing.** `SimulatedRig(...,
  faults=SimulatorFaults(...))` can drop exposures, damage controller records, add
  delivery jitter, roll the controller's clock counter over, and disconnect the camera.
  Tests now push each of these through a full recording into the saved NWB files,
  including a clock rollover, which had only been tested piece by piece. Normal
  simulator use is unchanged.

### Fixed

- **Simulator frame numbers no longer jump across dark windows.** With sequential
  excitation the simulated camera's frame numbers skipped the time the LEDs were off,
  unlike a real camera that is not triggered then.

## 0.4.41 - 2026-12-11

### Changed

- **Custom timing controller link (simulator-only for now): the safety handshake is
  enforced on DBF's side.** The planned controller protocol required DBF to wait for
  the controller's answer to its greeting, have each configuration acknowledged before
  arming, and exchange heartbeats so a silent controller is noticed. The code sent the
  greeting and nothing more. Now:
  - DBF waits for the controller's ready reply, which must name the protocol version
    and firmware.
  - Each configuration must be acknowledged before arming.
  - Heartbeats are sent twice a second, and a controller silent for 2 s is reported as
    disconnected.
  - TTL edges may arrive while waiting for a TTL start.
  - A controller that restarts mid-session is reported as an error.

  `docs/controller-protocol.md` now matches the code. No firmware implements this
  protocol yet.

## 0.4.40 - 2026-12-11

### Fixed

- **Simulator recordings now say they are simulated.** NWB files from the Custom
  system, which runs only on the simulator so far, described a Thorlabs CS505MU
  camera. Edited with a real experimenter and description, such a file looked like a
  real recording. These files now name the camera "simulated camera". Their data
  collection text begins "SIMULATED: synthetic data from the DBF software simulator",
  and they carry the keyword `simulated`. Files from RWD hardware are unchanged.

## 0.4.39 - 2026-12-11

### Fixed

- **Power meter: devices are released, and over-range readings refused.**
  - An instrument that did not answer DBF's identity query was left open, which can
    lock it until DBF closes. It is now closed.
  - A failure listing VISA instruments, or setting up the meter, is now reported as
    "power meter unavailable" and releases the connection.
  - A reading the meter marks as over-range (9.91E+37) was averaged into the LED power
    as if it were watts; it is now refused with a message to check the sensor.
- **Custom controller link (not yet used by recordings): a failed greeting releases
  the COM port.** If sending the first message failed, the port stayed held until DBF
  closed.

## 0.4.38 - 2026-12-11

### Fixed

- **Custom controller link (simulator-only for now): a damaged message no longer loses
  its neighbours.** When one line from the timing controller was damaged, every good
  message read just before it was thrown away, and the next good one could be left
  unread. The final stop report, for example, could be lost. Damaged lines are now
  reported one by one, in order with the good messages around them. Noise before a
  message, such as a controller starting up, is skipped. This hardware path is not
  yet used by any recording.

## 0.4.37 - 2026-12-11

### Fixed

- **A blank or partial output folder is no longer accepted.** If the **Output root**
  field was empty, recordings went to whatever folder DBF had been started from (for
  the installed app, possibly its program folder), and a name like `recordings`
  without a drive or full path was placed there too. DBF now asks for a full path, such
  as `D:\Data\Photometry`, before previewing or recording. Spaces around the path are
  ignored.

## 0.4.36 - 2026-12-11

### Fixed

- **TTL output steps are no longer changed silently.** In an output program's extra
  steps, a pulse width of 10.9 ms was programmed as 10 ms and 2.9 cycles as 2, so the
  stimulation differed from what was typed, without a warning. Typing `inf` made the
  dialog stop responding to **OK** with no message. Widths and cycles must now be whole
  numbers, every value must be a real number, and the dialog says which step and
  column to correct.

## 0.4.35 - 2026-12-11

### Fixed

- **Rolling dF/F no longer slows the window on long views.** In rolling-baseline dF/F,
  each trace's baseline was worked out at every stored point in view: about a second
  of work per redraw with nine ROIs and three wavelengths on the full horizon, enough
  to make the window sluggish. It is now worked out at no more points than the screen
  can show and filled in between, about six times faster. The traces look the same.
  This is display only; recorded data are unchanged.

## 0.4.34 - 2026-12-11

### Fixed

- **Unexpected errors are logged and shown.** The installed app has no console window,
  so an error inside the display code went nowhere and the window simply stopped
  updating part of the display. Such errors are now written to `logs/dbf-errors.log`
  in the settings folder, and the status bar says what happened.
- **One bad live trace point no longer freezes the rest of the display update.** A
  point that arrived out of order, or for a trace that is not shown, stopped the whole
  batch, including TTL edges, marks, and images, from being drawn. Such points are now
  skipped and counted in the status bar. Recorded data were never affected.

## 0.4.33 - 2026-12-11

### Changed

- **Closing DBF during a recording asks first.** Closing the window (or Alt+F4) while
  recording stopped and saved the recording straight away, so one stray click could
  end a long experiment. DBF now asks "Stop and save the recording, then close?",
  with **No** as the default. Closing during a preview, live view, or while the
  recording is already stopping does not ask.

## 0.4.32 - 2026-12-11

### Added

- **DBF tells you when a newer version is available.** A few seconds after DBF opens,
  it checks in the background whether a newer release has been published. If so, a
  notice gives the new version number and an **Open download page** button for the
  Windows installer, and the version badge in the header shows "update X.Y.Z".
  - Tick **Don't check for updates when DBF starts** in that notice to stop the
    startup check.
  - **Check for updates…** in the **Configuration** box checks at any time and always
    says the result: up to date, newer version available, or could not check. Its
    notice has the same box, so the startup check can be switched back on there.
  - The check only asks PyPI for the list of released versions; nothing about you, the
    PC, or your recordings is sent.
  - An offline PC sees nothing at startup, a notice that arrives during a recording
    only shows in the status bar, and demo mode never checks.

## 0.4.31 - 2026-12-11

### Fixed

- **The free-space check before a recording counts every saved image.** Each ROI's NWB
  file holds, per wavelength, the raw and mean reference images and four colour ROI
  views. Each animal folder also gets a PNG map per wavelength. The check counted only
  one image per wavelength per file, so with large frames and many ROIs it could
  approve a disk that then filled while saving. It now counts all of them at full size,
  a safe upper bound because the images are compressed on disk. Short recordings with
  many ROIs may now need a little more free space than before.

## 0.4.30 - 2026-12-11

### Fixed

- **Recordings whose invalid spans all start at the same moment can be saved.** If
  every invalid span of a recording started at the same instant (for example two
  damaged controller messages read together), the NWB checker rejected the files and
  neither saving nor recovery could complete. That check is meant for placeholder start
  times, not for real spans that happen to coincide, so DBF no longer applies it. Found
  while fixing the salvage recovery in 0.4.29.

## 0.4.29 - 2026-12-11

### Added

- **Salvage a recording whose recovery copy is damaged.** One damaged block in a
  recovery copy (a disk error, for example) made recovery refuse the whole recording,
  however long. `dbf --recover-spool PATH --salvage` now recovers everything that can
  be read. Each damaged chunk is skipped and its time marked invalid in every NWB file,
  with a `spool_chunk_skipped` event naming it. The recovery copy is kept, and the
  result lists the skipped chunks. Recovery without `--salvage` still refuses damaged
  copies.

## 0.4.28 - 2026-12-11

### Fixed

- **A recording in progress can no longer be "recovered" from under itself.** Nothing
  marked a recovery copy as still in use, so a second copy of DBF, or `dbf
  --recover-spool`, listed a running recording as interrupted. Recovering it saved
  part of the recording and deleted the copy while DBF was still writing to it, and
  the rest of the recording was lost. A recording now holds a lock on its recovery copy
  until it stops; such copies are not listed for recovery, and recovering or removing
  one is refused with "still being written by DBF". The lock is released automatically
  if DBF crashes, so a crashed recording can still be recovered.

## 0.4.27 - 2026-12-11

### Fixed

- **RWD cameras: clearer diagnostics, and settings fully put back.**
  - Two cameras set to the same camera number (DeviceUserID) are now refused with
    "two cameras have DeviceUserID 1". The number decides which wavelengths a camera
    images, so a duplicate made that a guess; the extra camera was closed without a word.
  - A frame the camera delivered but DBF could not read is now counted as "unreadable"
    in the end-of-session camera summary, instead of disappearing.
  - On closing, the cameras' trigger selector, automatic exposure and gain, exposure
    mode, and frame-rate setting are restored too, not only the trigger, format,
    exposure, gain, and mirroring. Other software then finds the cameras as it left
    them.
  - The frame counts are kept correctly when both cameras report at once.

## 0.4.26 - 2026-12-11

### Fixed

- **RWD with two cameras: lining up the cameras' first frames no longer trusts a single
  delivery time.** At the start of each run DBF checks that both cameras' first frames
  fall on one trigger grid. It compared the moment each first frame reached the PC, so
  one frame delayed by Windows could:
  - restart the run for nothing (this happened three times in a 2.5-hour bench run at
    120 Hz), or
  - hide a real missed trigger on the other camera, leaving every 560 nm frame two
    slots early.

  DBF now uses the earliest arrival over each camera's first two frames and holds the
  run until both are compared, so nothing is recorded before the check. Simulator-tested
  only.

## 0.4.25 - 2026-12-11

### Changed

- **RWD: controller firmware other than the tested version is refused unless you allow
  it.** DBF works out each frame's wavelength from how the controller's LED sequence
  behaves, and that was measured on firmware 2.0.0 only. A controller with different
  firmware could start its sequence differently and give every frame the wrong
  wavelength without any check noticing. DBF now refuses other firmware with a message
  naming it. To drive it anyway, tick **Allow unvalidated controller firmware** in the
  RWD hardware panel (saved with the settings), and validate the rig before recording
  animals. The device check shows the firmware and whether it is validated, and such
  sessions say so in their `rwd_controller_connected` event. Units on 2.0.0 work as
  before.

## 0.4.24 - 2026-12-11

### Fixed

- **RWD: the forbidden commands are refused in every form.** DBF never sends the RWD
  unit's LED calibration, model, restore-defaults, or firmware commands. The check
  covered only messages sent as commands; the same functions in other message types
  would have been sent. Every message type is now refused, the controller link checks
  again before writing, and a message from the unit naming one of those functions is
  recorded as malformed and not acknowledged.

## 0.4.23 - 2026-12-11

### Fixed

- **RWD: a TTL edge that arrives late no longer stops the recording.** If the board's
  first message for an edge was damaged on the cable, its repeat arrived after the next
  edge, and DBF stopped the recording with "TTL ticks went backwards". The same
  happened when the board repeated an edge after a long pause and DBF no longer
  recognised the repeat. Late edges are now placed by the board's own time stamp, with
  an `rwd_ttl_edge_out_of_order` event, and exact repeats are recorded once, counted
  in an `rwd_ttl_edges_repeated` event. Simulator-tested only.

## 0.4.22 - 2026-12-11

### Fixed

- **RWD: one late frame at the start no longer makes every later restart fail.** After
  each sequencer restart DBF compares how long the first frame took to arrive with the
  time measured at the start of the session; a much longer time means a missed
  trigger. If the session's very first frame was delivered late by Windows, that
  reference was too long, every later restart looked wrong, and after three restarts
  the recording stopped with "could not attribute frames". Since a missed trigger can
  only make the time longer, a shorter time now replaces the reference instead.
  Applies at 50 Hz and below, where this check runs. Simulator-tested only.

## 0.4.21 - 2026-12-11

### Fixed

- **A recording's log no longer picks up events from before it started.** Live
  diagnostics logged between recordings (such as an SNR reading) waited in a queue and
  appeared in the next recording's session log and NWB files. Markers, notes, and
  logged events are now taken only while a recording can still save them: from its
  start until it begins saving. Anything sent outside that time is refused rather than
  held. Markers and notes before this change were already cleared at the start.

## 0.4.20 - 2026-12-11

### Fixed

- **One bad exposure record can no longer make a whole recording unrecoverable.**
  Recordings now check every exposure the way preview already did: its wavelength must
  be enabled and come from the camera that images it, and its time must be a real
  number. Frame numbers must increase on each camera, and only the RWD system may
  derive a wavelength from the LED cycle. Before, a record that failed these checks
  (for example a disabled wavelength) was saved, and saving the NWB files then failed,
  as did every attempt to recover the recording. Now the recording stops at once with
  a clear fault, and everything recorded up to that frame can be recovered.

## 0.4.19 - 2026-12-11

### Fixed

- **A dF/F-triggered TTL output can no longer stop a recording.**
  - If the watched ROI's baseline was exactly zero (an unlit or disconnected fiber),
    the next sample divided by zero and aborted the recording. The trigger now turns
    itself off for that recording, and a `ttl_output_dff_trigger_off` event in the
    session log says why.
  - On RWD with 410 + 470 nm only, a dF/F trigger made every recording fail to start
    ("ROI fiber_01 has no camera-2 geometry") when the ROIs had no camera-2 circles,
    which that setup does not need. Only the camera that images the trigger's
    wavelength is looked at now.
  - Any other failure while a recording is being set up no longer leaves DBF thinking a
    recording is still running.

## 0.4.18 - 2026-12-11

### Fixed

- **Stop works even when pressed right after Start.** A Stop that arrived while a
  recording, preview, or live view was still starting (checking disk space, connecting
  to the hardware) was forgotten. The session then ran its full length, up to 24 hours
  for a manual-stop recording, with the RWD LEDs on, while the Stop button was already
  greyed out. That Stop is now kept, and the session ends as soon as it starts.

## 0.4.17 - 2026-12-11

### Changed

- **Releases are published only after the full tests pass on the release itself.** The
  release workflow now first runs every CI check (lint, the Windows and macOS tests on
  Python 3.11, 3.12 and 3.13, and the wheel checks) on the exact release tag. Nothing is
  built or published to PyPI or the installer download unless all of them pass. 0.4.5
  was published while those checks were failing on its commit. `docs/releasing.md` now
  describes this, says how to require a reviewer for the PyPI step (a repository
  setting the owner must turn on), and no longer refers to an old version.

## 0.4.16 - 2026-12-11

### Fixed

- **Names that differ only in capital letters no longer overwrite each other's files.**
  Windows and macOS treat `DMS` and `dms`, or `M1` and `m1`, as the same file or folder
  name. Two ROIs of one animal whose labels or regions differed only in capitals were
  given the "same" NWB file name: one ROI's data overwrote the other's and was saved
  under the wrong ROI's name, and recovery then refused the recording. Such ROIs now
  get their fiber ID added to the name, as ROIs with identical names already did. Two
  animal IDs that differ only in capitals (or in leading or trailing dots and
  underscores) would share one animal folder, so settings with them are now refused
  with "animal IDs 'm1' and 'M1' would share one folder"; spell each animal's ID the
  same way everywhere.

## 0.4.15 - 2026-12-11

### Fixed

- **A stuck stop on the RWD system now says to switch the unit off first.** When a stop
  has not reached saving after 60 s, DBF suggests ending it in Task Manager. The RWD
  unit has no safety timeout, so if the stop froze before the LEDs were turned off,
  ending DBF left them on, possibly into an animal. The message now begins: "The RWD
  LEDs may still be on: switch the RWD unit off at its power switch before ending DBF."
  It also appears in a warning window that stays until dismissed, not only in the
  status bar. The window closes by itself if the stop finishes after all. The message
  now says "every frame saved so far", because frames still being written may not be
  on disk yet. The operator guide's troubleshooting table says the same.

## 0.4.14 - 2026-12-11

### Fixed

- **A failure while the window is closing is no longer hidden.** Closing DBF during a
  recording stops and saves it first. If saving then failed (a full disk, for
  example), DBF closed anyway without showing the error, so it looked as if the
  recording had been saved. The error was only in `logs/dbf-errors.log`. Now the window
  stays open, the error appears with the location of the recovery copy, and the status
  bar says to close the window again to exit. The same applies to a failed preview,
  live view, device check, LED power measurement, or TTL output test during closing.

## 0.4.13 - 2026-12-11

### Fixed

- **Saved NWB files are on disk before the recovery copy is deleted.** When a recording
  finished, DBF checked each NWB file, renamed it into place, and then deleted the
  recovery copy. The file's contents could still be waiting in Windows' write cache,
  so a power cut in the seconds after "complete" could leave damaged files with no
  recovery copy left. Each file is now written through to disk before it is renamed,
  and the recovery copy is deleted only after that. This applies to recovery of an
  interrupted recording too.

## 0.4.12 - 2026-12-11

### Fixed

- **A power cut or crash during a recording can no longer make the whole recovery copy
  unusable.** The recovery copy (spool) counts its TTL edges, events, and marks in a
  file that is saved to disk about once a second, but the logs themselves were only
  saved to disk when the recording stopped. After a power cut or Windows crash, a log
  could hold fewer lines than counted, and recovery then refused the whole recording,
  frames included. The logs are now saved to disk before every count update. A
  recovery copy left by an earlier version in that state now loads too: every frame
  is recovered, and a `spool_log_shortfall` event says how many edges, events, or marks
  were lost.

## 0.4.11 - 2026-12-11

### Fixed

- **TTL edges are no longer lost when their ROI is turned off.** A TTL input assigned
  to particular ROIs had its edges saved only in those ROIs' files. If all of those
  ROIs were turned off, the edges were still recorded but went into no file, and the
  recovery copy holding them was deleted after saving. Such an input's edges now go
  into every enabled ROI's file, the same as an input assigned to all ROIs. Its event
  marks (named TTL pulses) follow the same rule.

## 0.4.10 - 2026-12-11

### Fixed

- **TTL inputs during long dark windows are no longer lost.** With sequential
  excitation (LEDs on, then dark for a while), TTL edges in the middle of a dark
  window, more than 2 s from any camera frame, could not be placed on the recording's
  clock. They were dropped, leaving only an "edges arrived but no camera frame can
  anchor them" event. DBF now places them using the nearest frames, however far away,
  and the `rwd_ttl_clock_aligned` event notes the distance, because clock drift between
  the board and the PC adds a little uncertainty over long gaps. If a recording has no
  camera frame at all, the event now says how many edges could not be placed.
  Simulator-tested only.

## 0.4.9 - 2026-12-11

### Fixed

- **All three LEDs: a missed first trigger can no longer put one 470 nm frame in the
  410 nm trace.** If camera 1 missed the first trigger of a run, its first frame (really
  470 nm) was recorded straight away as a valid 410 nm sample. The restart that
  followed on the next frame came one frame too late to cover it. DBF now holds a
  camera's first frame until its second frame passes the timing checks whenever a
  missed first trigger would change that camera's wavelength, so the run restarts with
  the doubtful frame discarded. Recordings start one frame later. 410 + 470 nm alone
  was already protected. Simulator-tested only.

## 0.4.8 - 2026-12-11

### Fixed

- **Development: the dated-folder test no longer fails at random.** It worked out the
  recording's file names before starting it, but the recording stamps its own start
  time, so a second boundary crossed during setup changed the names. This made the
  CI checks for 0.4.5 fail on Windows and macOS. The test now reads the stamp from the
  saved file. No change to the application.

## 0.4.7 - 2026-12-07

### Changed

- **RWD frame rate limits: 80 Hz with two LEDs, 120 Hz with one or three.**
  - 410 + 470 nm alone is now held at 80 Hz instead of 60 Hz. 470 + 560 nm is held at
    80 Hz too (it had no hold before). Both give 40 frames per second per LED, the
    same as three LEDs at 120 Hz.
  - As before, selecting two LEDs lowers a faster rate to the hold, with a note under
    *Camera settings*, and the earlier rate and exposure return when you select one or
    three LEDs, unless you changed the rate in between.
  - Rates above 120 Hz are no longer offered (the limit was 250 Hz). RWD settings saved
    above 120 Hz are refused with "frame rate must be between 10 and 120 Hz"; lower the
    rate in the file to load them.

### Fixed

- **410 + 470 nm alone is less likely to fail at the start.** At 120 Hz a preview
  stopped with "camera 1's first frame arrived too late to establish wavelength
  phase", while 90 Hz worked (rig, 2026-12-07). DBF judged the first frame by when
  Windows delivered it, which leaves little to spare at high rates. DBF now also uses
  the camera's own timestamps on the next few frames: a frame cannot arrive before
  it was exposed, so a later frame that arrives promptly proves when the first one was
  exposed. Frames are held, not recorded, until that proof exists (at most 8 frames),
  and a run that cannot be proven is still restarted; DBF never guesses a wavelength.
  The message now reports how far the best frame was from the limit. Simulator-tested
  only; not yet confirmed on the rig.

## 0.4.5 - 2026-12-01

### Fixed

- **A stop that never starts saving is no longer silent.** On 2026-11-28 a recording's
  Stop froze after the hardware had stopped and every frame was on disk, but before
  saving began. The window showed "Stopping recording after the current frame..." for
  three days and the session was not saved until its spool was recovered by hand. The
  cause could not be read from the frozen program. Now, when Stop has not reached
  saving after 60 s:
  - every thread's stack is written to `logs/stop-watchdog-<date>-<time>.txt` in the
    settings folder (`Documents\Driftless Bundle Photometry`). Python's
    `faulthandler` writes it from its own thread, so it works even if the freeze is
    inside the camera software. A stop that reaches saving in time deletes the file;
  - the window replaces "Stopping..." with where the recorded frames are (the
    recording's spool folder) and how to recover them: close DBF, restart it, and use
    *Recover an interrupted recording*. The same message goes to
    `logs/dbf-errors.log`.

  The freeze itself is not fixed yet; the next one will be diagnosable. The evidence
  so far (the cameras and the controller port had been released) points at the end of
  the camera shutdown.
- **The installer replaces the previous version's files.** Installing 0.4.4 over 0.4.3
  left the old package record beside the new one, so the window title still read
  "0.4.3". The installer now removes the old program files before copying the new ones.
  Settings and recordings are elsewhere and are not touched.

## 0.4.4 - 2026-11-20

### Changed

- **Recordings are saved by animal and date.** Files now go to
  `<Output root>/<Animal ID>/<YYYY-MM-DD>/Photometry/` instead of one folder per
  session. Each `Photometry` folder holds that animal's NWB files and the session's
  log, settings, and ROI maps. DBF writes only inside `Photometry`, so the day's other
  data can sit beside it in the date folder. A recording with several animals writes the log, settings, and ROI maps
  into every animal's folder. ROIs that share an animal share its folder. The date
  and time are the recording's start in this computer's local time.
- **Files are named by animal, brain region, ROI label, and date.** An NWB file is
  `<Animal ID>_<Brain region>_<ROI label>_<YYYY-MM-DD>_<HHMMSS>.nwb`, for example
  `M12_NAc_Left_2026-11-20_143005.nwb`. The start time keeps a second recording of the
  same animal on the same day from colliding with the first. The log, settings, and
  ROI maps are `<Animal ID>_<YYYY-MM-DD>_<HHMMSS>_session_log.txt`, `..._settings.json`,
  and `..._roi_map_{nm}nm.png`. If two ROIs in one recording have the same animal,
  region, and label, their fiber IDs are added to the names so each keeps its own
  file. The session ID is no longer in the file name; it is still stored in each file.
- **A blank Animal ID is saved as `NA`.** The ROI's files go in an `NA` folder and its
  NWB subject is `NA`. Before, a blank animal ID stopped the recording from starting.
- **Recovery and auditing follow the new layout.** An interrupted recording's spool now
  sits directly in the output root. Recovering a spool left by an earlier version
  writes its files into the animal and date folders. `dbf --audit-recording` accepts an
  animal's folder or the whole output root and compares ROI files only within their
  own recording. `dbf --bench-record` saves its audit in the output root as
  `rig-audit_<YYYY-MM-DD>_<HHMMSS>.json`. Recordings saved by earlier versions stay
  where they are and still open.
- ***Lock ROI circles* also locks the number of ROIs.** While it is ticked, the
  *Circular ROIs* count cannot be changed, so a stray click or scroll cannot add or
  remove fibers. Untick it to change the count. Loading saved settings still sets the
  count.
- **The *Camera & fiber ROIs* tab no longer scrolls.** The camera images and the fiber
  controls always fill the window together. The window now needs about 1130 pixels
  of height (logical pixels, after Windows display scaling) to show the tab in full.

- **LED power and voltage can be typed.** Each LED in *Excitation schedule* now has a
  box beside its slider showing the value. Type a number and press Enter (or click
  elsewhere) to set it; the slider follows, and dragging the slider updates the box.
  The value applies only when you finish typing, so typing "50" never passes through 5.
  During an RWD preview or live view a typed power is sent to the LED like a slider
  move.

### Fixed

- **Scrolling a page could change settings under the pointer.** Turning the mouse wheel
  over a slider, number box, or dropdown changed its value, so scrolling the *Acquire*
  tab could alter an LED power, the frame rate, or the acquisition system without
  notice. The wheel now never changes these controls anywhere in DBF, even when one is
  selected; it scrolls the page instead. Use the mouse, the keyboard, or type a value.
  Zooming plots with the wheel is unchanged.
- **RWD previews and recordings with only 410 and 470 nm failed at high frame rates.**
  With 560 nm off, camera 1 alternates 410 and 470 nm at an even spacing, so only the
  first frame's arrival time proves which LED lit it. At 120 Hz that leaves under 3 ms
  of slack, and DBF gave up after three restarts with "camera 1's first frame arrived
  too late to establish wavelength phase". Selecting 410 + 470 nm alone now lowers the
  frame rate to 60 Hz and holds it there, with a note under *Camera settings*.
  Selecting 560 nm again restores the earlier frame rate and exposure, unless you
  changed the rate in between. Loading a saved 410 + 470 nm setup at a faster rate
  also lowers it. The 60 Hz cap comes from the bench-measured first-frame delay; it
  still needs confirming on the rig.

## 0.4.3 - 2026-11-16

### Fixed

- **With *Smooth* on, older stretches of a long recording looked noisier than recent
  ones.** The thinned history keeps each bucket's extremes, a few seconds apart, so
  smoothing there averaged almost nothing and showed the noise's extremes. Each thinned
  point now also carries the average of the samples it stands for, and smoothing uses
  those averages, weighted by sample count, for the trace, the control fit, and the dF/F
  baseline. Smoothing now means the same over the whole trace. With *Smooth* at 0 the
  extremes still show, so brief peaks stay visible. Display only.

### Documentation

- **The readme now opens with how to prepare the PC for long recordings.** On the
  bench PC, camera-1 restarts traced to Dell SupportAssist's 30-minute hardware sweeps
  and to Windows' overnight automatic maintenance. Windows Search indexing the
  recordings folder adds disk load. The section says how to turn each off.

## 0.4.2 - 2026-11-15

### Fixed

- **The start of a long recording faded to a few straight lines.** Each thinning pass
  halved the whole display history by point count, so data already thinned was thinned
  again every few minutes. After 2.5 hours the first hour of each trace was two points.
  Thinning now uses time buckets, half spread evenly over the session and half
  narrowing toward the present, and keeps the newest samples untouched. Thinning
  again only merges neighbouring buckets. A simulated 2.6-hour trace keeps about 2,300
  points for its first hour, and a 22-hour trace about 200. Display only.

## 0.4.1 - 2026-11-15

The first version of the 0.4 line, which works toward a validated RWD rig. The checks
themselves need the rig; see `docs/rwd-rig-validation.md`. There is no 0.4.0.

### Changed

- **NWB files are about 30 times smaller.** A 70-minute, 8-fiber session saved 74 MB
  per ROI file, of which the photometry traces were 1.2 MB.
  - The rest was per-exposure bookkeeping. Above all, the text `phase_derived` was
    stored once per exposure in two tables, about 49 MB, since HDF5 cannot compress
    variable-length text.
  - `wavelength_source` is now a small number, `0` = controller-reported and `1` =
    phase-derived, explained in the column's description.
  - Row ids, every trace and LED-power timestamp, and the LED-power values are now
    compressed losslessly. Every value is still stored, and files from earlier versions
    still read.
  - The same simulated session now takes 2.4 MB per file.
- **Saving is about 6 times faster.** On a simulated 70-minute, 8-fiber, 120 Hz
  session, saving after Stop went from 316 s to 55 s.
  - Most of the time was spent reading the recording back from its on-disk buffer.
    That code looked up every field once per exposure, and each lookup unpacked the
    stored array again. Each chunk is now read once.
  - The check that reads back each written file now compares whole columns instead
    of 1024-row slices.
- **Long recordings save in bounded memory.** A recording loaded back for saving held
  each exposure as Python objects, about 930 bytes each, so a 22-hour session at 120 Hz
  would have needed about 9 GB. It is now held as columns, and every check and write
  works on whole columns. The simulated 70-minute session saves in 34 s with a 527 MB
  peak (0.3.18: 316 s, 955 MB), and a 4.6-hour one in 104 s with a 1.35 GB peak.
- **The trace time axis reads in minutes and hours.** It shows seconds while the view
  ends before 1 min, then min:s (`1:00`, `2:30`), then h:min:s (`1:30:00`) past an hour.
  Ticks fall on round clock steps such as 10 s, 1 min, 5 min, or 15 min. The label names
  the format in use, and long recordings no longer show "ks" units.

### Added

- **The PC stays awake while recording.** Windows is asked not to sleep from **Record**
  until the files are saved, so a long recording can no longer be stopped by sleep
  when nobody touches the PC. The display may still turn off. `dbf --bench-record` does
  the same.
- **Recording audit.** `dbf --audit-recording PATH` checks a finished RWD NWB file,
  or every file in a session folder, without changing them. It checks:
  - contiguous exposures, each run on the trigger grid, and the LED cycle and camera
    routing;
  - that every gap is explained by an invalid span or a pause;
  - camera clocks against the grid, and invalid time;
  - TTL edge order and board-tick spacing;
  - lost camera frames;
  - that a session's ROI files agree.

  It exits with 1 when a check fails, and `--report` saves the result as JSON.
- **Bench recording.** `dbf --bench-record SETTINGS.json` records with saved RWD
  settings and no window, then audits the result.
  - `--restart-every S` restarts the sequencer on a schedule, to test the restart path
    on hardware. Requested restarts are logged as such, and their invalid spans do not
    count against the invalid-time limit.
  - The audit is saved as `rig-audit.json` with the recording and saving times and the
    peak memory. Ctrl+C stops and saves.
- **TTL-to-exposure offset measurement.** With `--flash-line N`, the audit finds
  flashes driven together with TTL input N in the traces. It estimates each onset from
  the partly lit exposure and reports how far the TTL edges are from it.
- **Pulse-train phase across restarts.** The audit reports whether a steady TTL pulse
  train kept its phase across sequencer restarts. This shows whether the R821's
  outputs pause while its sequencer is stopped.

### Fixed

- **Absolute traces could read 1000 times too high.** After switching from dF/F to
  Absolute, a row whose dF/F axis had shown under 1 % kept a hidden "milli" scale, so
  43 counts showed as 43000. This was a pyqtgraph quirk, and it affected the axis
  numbers only. DBF now resets that scale whenever it relabels a trace axis.
- **Older traces vanished from long recordings.** To keep memory bounded, the display
  thins older history to bucket extremes once a trace passes about 32,000 points
  (13 minutes at 120 Hz). Its gap check then took every thinned interval for a pause, so
  the line was broken everywhere and only the newest stretch stayed visible. Pauses are
  now found before thinning, so only real ones, such as a sequencer restart, break the
  line. Display only: recorded data was never affected.

## 0.3.18 - 2026-11-14

### Added

- **560 nm traces have their own y-axis in dF/F.** In the dF/F modes, 410/405 and
  470 nm share each row's left axis and 560/565 nm uses a right axis labelled in its
  pink, so a red signal of a very different size still fills the row. *Absolute*
  keeps all three on the left axis, since counts share one unit. A vertical drag
  zooms both axes to the same slice of the row, and double-click resets both. Heights
  on the two axes are not comparable; read each trace from its own axis. Display only.
- **A faster trace display for long spans.** Live traces redraw only as often as new
  data moves them by a pixel: every 0.1 s at short spans, at most once a second at
  long ones. Traces are drawn with a 1 px pen, antialiased only when sparse, since
  wide antialiased lines were the slowest part of each repaint. TTL edges and invalid
  spans are drawn as one item per row instead of one per edge, with TTL lines
  thinned to one per pixel column; invalid spans still show their reason on hover.
  For 8 ROIs at 3 wavelengths over 18 minutes with 614 TTL edges, a full update
  dropped from about 1.9 s to about 0.14 s. Display only.

### Fixed

- **Recordings no longer lose frames when the trace display is smoothed.** With
  *Smooth* on and a long time span shown (for example *Full*), each redraw of the
  traces did seconds of work in pure Python, and the cost grew with recording length.
  That starved camera delivery: frames were lost to a full host queue, every loss
  forced a sequencer restart (about 5 s marked invalid), and the delayed frame arrival
  times made restarts fail the camera alignment check several times in a row.
  Smoothing is now vectorized and gives the same values; a full redraw of 8 ROIs at
  3 wavelengths over 1000 s takes about 80 ms instead of about 2.8 s. Display only;
  recorded samples were never smoothed.
- **The 410/405 nm control stays hidden in *dF/F, control fit* when a preview or
  recording starts.** If that mode was already selected, for example from the saved
  defaults, each new preview or recording showed the control trace again until the
  mode was changed. New traces now follow the current mode.
- **No more NumPy `metadata on a dtype is not saved` warnings during RWD recordings.**
  DBF's copy of each Alvium camera frame kept the camera SDK's dtype metadata, which
  holds a reference to the SDK's frame buffer. Saving the per-wavelength reference
  images then printed this warning in the console. Frames are now plain `uint16`
  arrays that do not reference the SDK buffer. Recorded pixel values were never
  affected.

### Changed

- **Plain `dbf` opens the GUI.** Running `dbf` with no mode now opens the desktop
  application with hardware support, as `dbf --gui` does (`--gui` still works).
  The short simulated recording without a window now needs `dbf --headless`, and
  `--realtime` is accepted only with `--headless`.

## 0.3.17 - 2026-11-11

### Added

- **Dropdowns for animal ID, brain region, and sensor.** Each ROI's *Animal ID*,
  *Brain region*, and *Sensor type* is now a dropdown of remembered values. Pick one, or
  type a new value and press Enter to add it. To remove a value, right-click the field
  and choose *Remove from the list*, or press Delete on it in the open list; ROIs that
  use it keep their value. Every ROI's list changes at once, and the change is written
  into the saved default settings when there is one (nothing else in that file
  changes). Without a saved default, changes last for the session until *Set as
  default*. The lists are saved in settings files and in each NWB's settings snapshot.

### Changed

- **Several fibers can share one animal.** ROIs no longer need different animal IDs,
  so two fibers in one mouse can both carry its ID. Each ROI still gets its own NWB
  file.
- **NWB filenames include the brain region:**
  `<session>__<animal>__<brain region>__<fiber>.nwb`, for example
  `rwd-20261111T184252-155136Z__IM-1140__NAc_core__fiber_01.nwb`. Characters that are
  not filename-safe become underscores, and the region part is capped at 48 characters;
  the full region is inside the file.

### Removed

- **Animal age and sex fields.** The ROI panel no longer asks for them. NWB files
  record sex as `U` (unknown), NWB's value for an unrecorded sex, and no age. Settings
  and NWB files that contain age and sex still load; those values are ignored. NWB
  Inspector rates a missing age as critical because DANDI requires one, so DBF's
  validation skips that single check; add the age to the files before a DANDI upload.

### Fixed

- **Smoothing in dF/F with a fitted control.** In *dF/F, control fit* mode the
  *Smooth* window smoothed the signal but not F0, which follows the 405/410 nm control
  sample by sample, so control noise passed straight into the trace and smoothing
  appeared to do nothing. F0 is now smoothed over the same window. Display only;
  recorded samples are unchanged.

## 0.3.16 - 2026-11-11

### Added

- **ROI values on the live wavelength images.** Each circle's label on *Live
  wavelength images* now shows its value at that wavelength, for 410 nm too, which the
  ROI readout on *Camera & fiber ROIs* does not show. The value is the mean of the
  trace samples in the last 0.1 s, so it is readable rather than flickering, with the
  share of saturated pixels when any saturate. It updates in live view, previews, and
  recordings, and is display only.

### Changed

- **Developer setup guide.** The README's Conda section now covers installing Miniforge
  or using an existing Anaconda/Miniconda, opening a conda prompt and enabling conda
  in PowerShell, keeping the environment free of user site-packages, and selecting
  the `dbf` interpreter in VS Code.

## 0.3.15 - 2026-10-26

### Added

- **`--check-devices`** checks the RWD controller and both cameras without switching
  any LED on (opening the controller forces it all-off, as every DBF connection does)
  and prints each device with its COM port or camera serial number. The exit code is 0
  only when every needed device is found; `--port COM3` picks the controller's port,
  and `--report PATH` also writes the result as JSON, which is how the installed
  application, having no console, reports it.

### Changed

- **The Windows installer can drive RWD hardware.** It now bundles the Allied Vision
  camera API (`vmbpy`, with its VmbC library), `pyserial`, and `pyvisa`, which earlier
  installers lacked, so they could only run the simulator. The rig PC still needs Vimba
  X installed for the camera driver. The installer's smoke test now fails a build
  missing any of these libraries. A locally frozen build found the R821 and both
  cameras on the bench PC with `--check-devices`.
- **Installation guide.** The README now covers the installer, the drivers an RWD rig
  needs (Vimba X, FTDI, `DeviceUserID`s, VISA for power meters), checking a rig with
  `--check-devices`, the hardware extras for Conda and PyPI installs, and where DBF
  keeps recordings, settings, and its error log. `docs/releasing.md` explains how to
  build the Windows application locally.

### Fixed

- **A rare hang when a recording finished.** Python's cycle collector could run on the
  acquisition worker while it loaded the spool for NWB writing, free Qt objects there,
  and deadlock the window (seen intermittently in CI on Windows). DBF now runs the
  collector only on the GUI thread, once a second, with Python's usual thresholds.

## 0.3.14 - 2026-10-26

### Fixed

- **macOS controls, fully.** 0.3.11 replaced lambda signal handlers, but CI showed
  macOS with Python 3.13.16 and PySide6 6.8.3 also drops connections to
  `functools.partial` objects. Every handler that needs arguments is now a method of
  a small Qt object attached to the widget that sends the signal (`gui/slots.py`), the
  form those connections keep. It holds the window and widgets only weakly, so a
  closed window can no longer be freed from the NWB writer's thread, which could hang
  on Windows and crash on macOS. The full test suite now passes on macOS 3.13.
- A GUI test that stopped its first preview too early, and could hang on a busy
  computer, now waits for two frames of every wavelength.

## 0.3.13 - 2026-10-26

### Changed

- **LED power changes no longer blank the traces.** A bench test on the R821
  (2026-10-26) showed the board takes a new LED power while its LED cycle keeps
  running: 470 nm stepped from one frame to the next, with no missed trigger, no
  camera frame-ID gap, and no change to the other LEDs. Preview and live view now send
  only the new power, without stopping and restarting the cycle, so no frames are
  dropped and no gap is marked. The powers follow the slider as you drag (sent at most
  every 150 ms, and once more on release). Recordings still keep the power they started
  with. The simulated board now applies power changes mid-run the same way.

## 0.3.12 - 2026-10-26

### Changed

- **LED power changes cause one restart per adjustment.** In preview and live view a
  new LED power stops the board's LED cycle, sends the settings, and starts a new cycle;
  the frames in that gap are not recorded and the gap is marked invalid, because each
  frame's wavelength comes from its place in the cycle. DBF used to send the power
  250 ms after the slider paused, so a slow drag restarted the cycle many times. It now
  sends it once when the slider is released, or 0.6 s after keyboard or wheel changes.
  Recordings keep the power they started with, as before.

### Fixed

- **Trace rows fill the trace area.** With one ROI (or any number that fits), the rows
  now share the whole visible area instead of leaving it mostly empty; more ROIs than
  fit still scroll at their usual height.

## 0.3.11 - 2026-10-26

### Fixed

- **Controls that silently did nothing on macOS.** With Python 3.13.16 and PySide6
  6.8.3 on macOS, Qt connections to lambdas were dropped soon after the window was
  built, so the exposure **Max** button, gain sliders, diameter boxes, LED power
  readouts, marker buttons, and others did nothing, and the garbage collector could
  free a window from a worker thread during NWB writing (a crash in CI). Every signal
  now connects to a method instead; behaviour on Windows is unchanged.

## 0.3.10 - 2026-10-24

### Changed

- **Smaller NWB files.** The 19 reference and ROI images in each ROI file and the
  numeric columns of the per-frame `camera_frames` and `excitation_events` tables are
  now stored with lossless gzip compression. On a real 3.7 min, 120 Hz recording the
  images shrank from 19.8 to 4.1 MB and those columns from 3.3 to 0.4 MB, so a 26.4 MB
  ROI file becomes about 5–6 MB. Every pixel and value is unchanged; the read-back
  check after writing still compares them exactly. The traces and the optional raw
  frames were already compressed.

## 0.3.9 - 2026-10-24

### Fixed

- **Trace lines stop at gaps.** After a sequencer restart or any other pause in a
  trace (longer than 0.25 s and four sample periods), the line now breaks instead of
  joining the samples on either side with a straight line, which looked like zigzags
  at the end of a disturbed recording. Gaps are found in the samples themselves, not in
  the downsampled display points.

### Added

- **Invalid spans are shaded** in red on every trace row as they happen, such as each
  sequencer restart; hovering shows the reason. They are the same spans the NWB files
  record in `invalid_times`. Display only.

## 0.3.8 - 2026-10-24

### Changed

- **ROI circles lock while recording.** Once **Record** starts, the circles on both
  cameras cannot be moved or resized (their handles disappear) and the diameter boxes
  are disabled, whether or not **Lock ROI circles** is ticked; a recording's ROIs are
  fixed when it starts. They unlock when it ends, unless Lock ROI circles is ticked.
- Circles can now be moved during a preview as well as in live view. The preview's
  traces keep the circles it started with, so a moved circle needs a new preview
  before **Record**, as before.

## 0.3.7 - 2026-10-24

### Added

- **SNR per ROI and wavelength** on each trace row's title during preview and
  recording (for example "SNR 410 12.3 · 470 25.1 · 560 8.9", in each wavelength's
  colour). It is the lab analysis code's spectral SNR (`compute_snr` in
  `dataAnalysis/fiberphotometry/preprocess_rwd_photometry.py`): from a Welch PSD,
  noise is the mean PSD in 10-14 Hz times the 14 Hz bandwidth, signal is the 0-14 Hz
  power minus that noise, and SNR is their ratio. To stay steady it uses the last
  2 minutes and updates once a minute, the first time after 1 minute. Live, a
  quadratic trend over the window stands in for the analysis code's photobleaching
  fit. Unlike the analysis code, which skips 410 nm, 410 nm is shown too.
  - The 10-14 Hz noise band needs each wavelength sampled at 28 Hz or faster: with
    three LEDs, a frame rate of 84 Hz or more (120 Hz gives 40 Hz each). Slower
    rates show "n/a" with the rate, and the status bar says to raise the frame rate.
  - Live view shows only display frames, not every sample, so it shows no SNR.
  - Recordings log each ROI's SNR every minute as a `roi_snr` event in the session
    log and every NWB file.
  - Display only: the SNR reads the displayed ROI means and never changes recorded
    data. If the display falls behind and compacts its points, SNR pauses for that run
    rather than mislead.

## 0.3.6 - 2026-10-24

### Added

- **Dark and light themes**, switched with the **☀ Light / ☾ Dark** button in the
  header. The dark theme is unchanged; the light theme turns backgrounds, borders,
  text, and the plots (background, axes, titles) light while keeping the accent,
  status, and wavelength colours, with darker shades where those would be hard to read
  on white. Camera images and the ROI names on them stay dark. DBF remembers the
  choice in `ui_preferences.json` in the settings folder. Display only.

## 0.3.5 - 2026-10-24

### Added

- **LED and camera timing preview** in Camera settings (RWD): a diagram of two LED
  cycles for the current frame rate, exposure, and enabled LEDs, with one row per LED
  pulse and one per camera's exposures (camera 2 only for 560 nm), and the board's
  triggers as dotted lines. Below it, a summary gives the trigger period, exposure,
  readout gap, each wavelength's sampling rate, and how much of the time each LED is
  lit. One LED alone is shown lit continuously, as the board drives it. It updates as
  the settings change; display only.

### Fixed

- The patch-cord bleach dialog now says a single LED is lit all the time; it had
  counted it as pulsed, although the board drives one LED alone continuously.

## 0.3.4 - 2026-10-24

### Added

- **Crosstalk test…** beside Live view measures how much one lit fiber's signal shows
  up in the other ROIs. With Live view running, cap every fiber end and press
  **Capture dark**; then put a fluorescent target on one fiber (the others stay capped),
  choose it, and press **Capture fiber**, for each fiber in turn. Each capture averages
  2 s of the live ROI means. The table shows, per wavelength, every other ROI's rise
  above dark as a percentage of the lit fiber's own rise ("too dim" when the lit fiber
  rose less than 20 counts). **Log in next recordings** adds the result (worst pair per
  wavelength and the full table) as a `crosstalk_test` event in the session log and
  every NWB file. Captures stop if Live view stops.

## 0.3.3 - 2026-10-24

### Added

- **Signal checks per ROI** on the live traces (live view, preview, and recording). A
  ROI's row title turns amber with a ⚠ warning, and the status bar says so, when one of
  its wavelengths is:
  - **dark**: below 50 counts for 2 s (fiber disconnected, or LED too low);
  - **sudden change**: a 1 s mean at least 30 % away from the 5 s before it (fiber
    moved or bumped), shown for 15 s;
  - **drifting**: the last 10 s at least 30 % away from the first 10 s after the fiber
    was lit (heavy bleaching or a slipping fiber).

  The warning clears when the signal recovers. Checks read the displayed ROI means only
  and never change recorded data. A recording also logs each new warning as a
  `roi_signal_warning` event (session time, ROI, text) in the session log and every NWB
  file.

## 0.3.2 - 2026-10-24

### Added

- **Bleach patch cords…** beside Live view runs every enabled LED at one power (default
  80 %) for a set time (default 10 min, up to 60), then switches them off, to bleach
  the patch cords' autofluorescence before recording. It asks you to confirm the fiber
  ends are capped or on a non-fluorescent target with no animal attached, shows how
  long each LED is actually lit (they pulse with the camera exposures, so set the
  exposure to Max for the strongest bleach), and counts down; **Stop bleaching** ends
  it early. It is a timed live view, so it uses the same LED path and off sequence and
  records nothing. Later recordings log the last bleach (time, power, LEDs, how long
  they were lit) as a `patch_cord_bleach` event in the session log and every NWB file.

## 0.3.1 - 2026-10-24

### Added

- **Lock ROI circles** (Camera & fiber ROIs, under the ROI count) stops circles on both
  cameras from being dragged or resized by accident: their handles disappear and the
  diameter boxes are disabled until it is unticked. Circles rebuilt for a new ROI count
  stay locked.
- **Apply diameter to all ROIs** in each ROI's tab gives every ROI that ROI's circle
  diameter on each camera, keeping every centre where it is.

## 0.3.0 - 2026-10-24

### Review fixes — 2026-10-22

This work addresses the repository review of acquisition safety, scientific data
integrity, and operator workflow.

- **Reject an ambiguous first RWD frame, including run zero.** The first frame must
  arrive before the next possible exposure from that camera could have completed.
  Previously a missing first 410 nm frame could make every following 410/470 label
  swap while the file still validated. The new causal arrival bound forces an
  invalid span and sequencer restart instead. It also rejects sufficiently late
  delivery of a valid first frame, particularly at high rates; reduce the rate or
  camera/USB latency if attribution fails. This conservative behavior is intentional.
  The new gate is simulator-tested and still needs hardware revalidation.
- **Close hardware before draining a failed acquisition.** Recording, preview, and
  live view explicitly close their packet generators on the owner thread. A retained
  exception traceback can no longer keep an RWD generator suspended with LEDs on
  while the recovery writer drains. Cleanup failures are attached to the error and
  retained in the acquisition fault record.
- **Attempt the entire off sequence after a failed acknowledgement.** Sequencer,
  all four TTL outputs, and every LED enable/power command are attempted independently
  with bounded acknowledgement waits. Closing releases the port and reports any
  unconfirmed shutdown instead of silently succeeding. Device checks also report
  shutdown failure. An unresponsive or unplugged RWD still requires the unit's power
  switch; this software cannot add a hardware watchdog.
- **Act on a TTL stop when it is received.** Recording stop no longer waits up to
  ten seconds for the TTL clock estimator to settle. The final drain retains the
  aligned edge and its original tick. Preview/live view do not use recording stop
  triggers. TTL alignment keeps a bounded recent frame history.
- **Verify scientific content before accepting recovered files.** Reopening checks
  every retained raw `uint16` frame, trace timestamps and values, commanded-intensity
  timestamps, excitation/TTL/drop/event-mark/system records, invalid spans, ROI
  geometry, calibration references, overlays, and raw-frame time/wavelength metadata.
  Frame and event checks use bounded batches instead of materializing a camera-event
  DataFrame. The old endpoint-only image check and missing-TTL-table loophole could
  accept altered files and then remove their only good recovery spool. Invalid
  canonical outputs are refused and the spool is kept. Original complete outputs
  from an interrupted promotion remain recoverable without a recovery marker.
- **Persist the actual session UTC origin after a delayed/TTL start.** A source
  reports session zero, the spool writer atomically saves it before committing frames,
  and finalization uses that saved configuration. RWD records the host UTC estimate
  and trigger/receipt uncertainty; it does not claim an independently calibrated UTC
  clock. The earlier setup timestamp remains a system event. Relative exposure and
  TTL timestamps retain their shared session clock.
- **Bound the GUI handoff and display history.** Workers retain latest images per
  camera/wavelength and queue at most one lightweight notification. The GUI drains
  at 10 Hz, retaining trace extrema when a backlog must be aggregated. Display trace
  histories and event graphics are capped; acquired samples/events still go directly
  to the spool without display decimation. Aggregated display history is identified,
  and live dF/F calculated from it is explicitly approximate. Rolling F0 evaluates
  requested bins in bounded batches, avoiding a dense allocation from session zero
  for a small baseline window. Full-session metadata loading/NWB table construction
  still grows with recording length; a streaming finalizer and measured long-run
  memory gate remain follow-up work in `roadmap.md`.
- **Preserve placement while changing fiber count.** Existing circles on both
  cameras and their subject metadata stay in place when fibers are added or removed.
  Only new fibers receive default circles. Recording and preview lock circle editing;
  live view continues to allow placement.
- **Make Stop reachable throughout the workflow.** A persistent header button and
  Escape shortcut stop acquisition, preview, live view, output tests, and power-meter
  measurements. Closing waits asynchronously for device cleanup and file validation,
  rather than blocking the GUI for 15 seconds and potentially destroying a running
  thread. Device discovery itself finishes its bounded calls before close.
- **Separate demonstration from physical operation.** `dbf --demo` always uses the
  Custom simulator, skips saved defaults, and refuses RWD imports/selection. Use
  `dbf --gui` or the installed desktop shortcut for hardware support. This prevents
  a demonstration command from opening the controller or lighting a real fiber.
- **Expose recovery and recording review in the GUI.** Configuration has an
  interrupted-recording recovery dialog with background checksum inspection, counts,
  per-spool errors, validation, and a keep-spool option enabled by default. A corrupt
  spool does not hide other sessions. Acquisition errors show the actual recovery
  path only when one exists and put the traceback in expandable details. Review setup
  lists wavelengths, subjects, timing, output location, storage estimate, and any
  remaining demonstration metadata on RWD. Completion shows frame/TTL counts and
  output paths. Storage estimates now account for metadata duplicated into every ROI
  file, including trace-only recordings.
- **Fit ordinary laptop screens.** The initial window is 1280 × 720 with a 960 × 600
  minimum; settings, camera setup, and trace rows remain scrollable. Offscreen visual
  checks covered 1366 × 768 with 1, 3, and 9 fibers. Physical hardware and platform
  display scaling were not validated by those checks.

Validation: targeted timing, shutdown, sparse-TTL, corruption/recovery, delayed-start,
mailbox pressure, rolling-baseline, ROI-placement, simulator isolation, and GUI
tests were added. The final full run passed **364 tests**, with **1 skip** for a
non-Windows boundary test, in 274 seconds (`python -m pytest -q -p no:cacheprovider`).
`ruff check .` and `ruff format --check .` passed (106 files). `git diff --check`
passed, and `AGENTS.md` / `CLAUDE.md` still have identical SHA-256 hashes. CLI help
recognizes both GUI launch modes. No physical hardware, new installer, or
clean-machine test was run; the bench and finalization-memory gates above remain open.

### Review fixes, second pass — 2026-10-22

- Previews check commanded intensity again. On RWD, LED power may change during a
  preview only after each wavelength's first frame, which must match the settings;
  Custom previews check every frame.
- Pressing **Fire** while a TTL start is armed no longer drives the output early.
  Output triggers wait for the recording to start, and an output mark before run 0
  is stamped at session zero rather than at the raw host clock.
- A *When I press Stop* recording sizes its free-space check by the **Expected
  length** field instead of the 24 h limit, so raw-frame recordings are not refused.
- Settings with markers on keys 5–9 or more than four named TTL events keep them when
  the GUI rebuilds the settings; the panel says what it kept.
- Stopping a recording that was still waiting to start keeps the passed preview.
- Rolling-F0 and control-fit dF/F compute only over the visible span plus one window,
  and the control fit uses strided samples of both traces.
- GUI workers move back to the GUI thread before their run ends, so the window owns
  and deletes them; the retired-worker list and `deleteLater` wiring are gone.
- The delayed start, output test, and power measurement share one `poll_until`
  helper that keeps the controller link serviced while they wait.

- The live trace y axis reads *Mean pixel intensity (counts)*, without pyqtgraph's
  automatic SI prefix, which showed values above 1000 as "kcounts".

- Each RWD camera has its own gain: camera 1 (410/470 nm) and camera 2 (560 nm) get
  separate sliders, both adjustable live in Live view. Settings store camera 2's gain
  only when it differs (`camera.camera2_gain`), and NWB files carry one camera model
  per gain when they differ.

- The first-frame arrival limit now applies only where it is the sole evidence of a
  missed first trigger: camera 1 with 410 + 470 nm alone. With all three LEDs, camera
  1's 1-2-1-2 slot spacing exposes a shifted start on its next frame, and single-
  wavelength cameras cannot be mislabelled, so first frames that arrive a few
  milliseconds late no longer fail previews and recordings at 120 Hz. On the R821 the
  first frame took about 11 ms at 120 Hz against a 13.7 ms limit, so busy hosts failed.
  410 + 470 nm alone at high rates still fails closed.

- On Windows, DBF sets its own taskbar identity, so the taskbar shows the DBF logo
  rather than Python's icon when it runs from a Python environment.

- Live view also draws the live traces on *Acquire*, from the circles' current
  positions, so moving a circle or changing gain or LED power shows in the traces while
  you switch tabs. It stays display-only: nothing is recorded, and each camera and
  wavelength is drawn at most 15 times a second.
- Each camera panel on *Camera & fiber ROIs* shows every ROI's mean intensity (counts)
  on the latest frame in its top-right corner, with its wavelength and any saturated
  fraction, in live view, preview, and recording. Camera 1 follows 470 nm (410 nm when
  470 is off), so its readout does not alternate between wavelengths.

- TTL input edges are drawn on the live traces as thin dashed lines, one colour per
  input, as in DriftlessFLIP. A **TTL** switch and one switch per input above the
  traces hide or show them; notes and named events always stay visible. The display
  keeps the latest 2000 edges; the NWB keeps every edge.
- Timestamped operator notes: while recording, tick the ROIs a note is about (all
  are ticked by default), type it and press Return or **Add timestamped note**. Notes
  are timed at submission through the latest camera frame, drawn on those ROIs' trace
  rows, and listed under **Show notes**. Each ticked ROI's NWB file stores its own
  entry in the `event_marks` table (source `note`, new `fiber_id` column).
- TTL inputs can be assigned to ROIs (the button beside each input's label, *All ROIs*
  by default). Each ROI's NWB file then keeps only its own inputs' edges and named
  TTL events, so animals in separate boxes keep their own behavior signals.

- Each NWB file now also holds, per wavelength, a mean reference image: the mean of
  10 consecutive frames from 5 s into the recording (`mean_reference_{nm}nm`), and the
  ROI drawn on it (`mean_roi_overlay_{nm}nm`). Recordings shorter than that average
  their latest frames. The original single raw frame stays as `raw_reference_{nm}nm`.

- Each recording now gets its own folder, `<output root>/<session id>/`, holding:
  - every ROI's NWB file, plus the recovery spool while recording;
  - `session_log.txt`, a detailed log (settings, ROIs, TTL inputs, frame and TTL
    counts, and a timeline of system events, markers, notes, TTL events, stimulation,
    invalid spans, and dropped frames) with the NWB file list;
  - `settings.json`;
  - `roi_map_{nm}nm.png`: the mean reference with every ROI on that camera outlined
    and named ("ROI 1 - Fiber 1") in its colour, auto-contrasted like the live view (0.5-99.9th percentile; the log gives the levels).

  Each NWB file carries the same log (scratch `driftless_session_log`) and the
  all-ROI maps: fixed-scale `roi_map_{nm}nm`, as the data contract requires for
  annotated copies, and `roi_map_autocontrast_{nm}nm`, identical to the PNG. Settings saved in the NWB keep the output root, so
  reloading them does not nest recordings. Recovery finds spools in recording folders
  (`<id>/<id>.photometry-spool`) as well as directly under the root.

- Saving is faster: each NWB file's per-frame `camera_frames` and `excitation_events`
  tables are now filled column by column instead of row by row. The stored data are
  identical (the round-trip check still compares every value); a simulated 30 s,
  5-ROI, 120 Hz recording saves in 18.7 s instead of 24.6 s, and the gain grows with
  recording length.

- Every ROI circle in calibration and live view (both cameras) is named beside it
  ("ROI 2 - NAc left") in its colour; the name follows the circle as it is dragged and
  the ROI label as it is edited. The Live wavelength images tab outlines and names the
  ROIs too. Display only.

- A **Rows** menu above the live traces has a checkbox per ROI, plus *Select all* and
  *Select none*; only checked ROIs' traces are shown, sharing the whole trace area, so
  one checked ROI fills it for a closer look. The menu stays open while you tick. The time span, zoom,
  Y-axis mode, smoothing, TTL switches, and marks all keep working, and the choice
  carries over to the next preview or recording. Display only. Rows ticked back after
  *Select none* fill the trace area again instead of staying squashed at the top.

### Added

- Started the RWD direct-control track, which will let DBF drive the RWD controller
  and cameras without RWD's software. Added a codec for the recovered controller serial
  protocol whose frames match those produced by RWD's own encoder, and
  `--decode-rwd-usb-capture` (with optional `--rwd-usb-csv`) to decode USBPcap
  captures of RWD software sessions. The track also adds a design record and a
  bench-capture procedure. Bench tests on a physical RWD controller confirmed the
  framing, CRC, escaping, acknowledgements, version handshake, heartbeat, LED power and
  enable, continuous and interleaved modes, and starting and stopping excitation.
  Camera tests confirmed that the board triggers only the camera for the active LED,
  that the frame rate is shared across interleaved LEDs, that every sequencer restart
  begins on the cycle's first LED, and that the exposure setting is the per-trigger LED
  pulse length.
  Host-loss tests showed that the RWD board keeps its LEDs on when the host goes silent,
  closes the port, or is unplugged, so any future RWD transport must always send the off
  sequence itself. TTL input edges carry a millisecond board-clock timestamp. Nothing in
  the application sends commands to RWD hardware yet. A loopback test confirmed that the
  TTL output pulse trains match their configured frequency and width.

- Added the RWD controller transport, a simulated RWD board, and an Alvium camera
  adapter (VmbPy, via the new `rwd` extra) as the building blocks for RWD acquisition.
  Both were checked on an R821, and the RWD rig source below uses them.

- RWD settings now describe the RWD hardware as it is:
  - exact 410, 470, and 560 nm LEDs, with power in percent;
  - a separate camera-2 circle per fiber for 560 nm;
  - an optional controller COM port.

  A system profile drives both validation and the excitation panel. Validation rejects
  RWD settings the board cannot run: the 410+560 nm pair, fractional or out-of-range
  frame rates, exposures past the per-frame-rate ceiling, and a cropped sensor. The
  setup window is the same for both systems. Choosing RWD swaps in the RWD
  wavelengths, a percent power slider, and the Alvium camera; switching back restores
  the Custom camera.

- Added the RWD rig source, which records an RWD session as DBF frames. It:
  - configures the controller and cameras and runs the sequencer;
  - derives each exposure's wavelength and time from camera identity and the board's
    trigger grid, marking the identity as phase-derived;
  - restarts the sequencer and records an invalid span whenever a frame is missing,
    repeated, or off-grid;
  - places TTL edges on the session clock from their board ticks.

  The board is switched off on every exit path. It is tested against a simulated R821
  and its cameras but has not yet recorded on hardware.
- Acquisition now records invalid spans and system events reported by the
  acquisition source. After a stop request it reads until the source ends, so the
  source can hand over its final events.
- RWD sessions can now be previewed, recorded, spooled, recovered, and written to NWB
  by the shared engine.
  - The 560 nm traces use each fiber's camera-2 circle.
  - Each exposure's camera, commanded power in percent, camera timestamp, and
    phase-derived wavelength source are kept through the spool (schema v3) into
    every NWB file.
  - RWD files name both Alvium cameras as photodetectors, store a commanded-power
    series in percent per LED, and draw each wavelength's ROI overlay on its own
    camera.
- Added [the RWD operator guide](docs/rwd-direct-operator-guide.md). It covers safety
  (the unit's power switch is its only fail-safe), installation, placing fiber circles
  on both cameras, recording, what the NWB files contain, and troubleshooting.
- Added **Live view**, which streams the cameras with the current excitation
  settings. Use it to focus the fiber bundle and place each fiber's circles,
  including the camera-2 circles on RWD. Its button sits on *Camera & fiber ROIs* and
  becomes **Stop live view** while it runs. It records and validates nothing, stops
  on that button, on Stop, or by itself after 10 minutes, and on RWD switches the board
  off afterwards.
  Camera views gain an **Auto contrast** option, on by default, which stretches only
  the display. Recorded frames and NWB reference images keep their fixed scaling.
- *Camera & fiber ROIs* now has camera settings:
  - frame rate, limited to the RWD board's 10–250 Hz;
  - exposure, with **Max** for the longest the frame rate allows;
  - camera gain in dB.

  On RWD it shows camera 1 (410/470 nm) and camera 2 (560 nm) side by side. Gain
  changes apply at once during live view. Frame-rate and exposure changes restart
  it. The settings are saved and recorded like every other setting.
- The RWD hardware panel has a **Devices** list. It shows whether the controller
  answers on its COM port, with model and firmware, and whether cameras `1` and `2`
  are connected, with model and serial number. DBF checks when RWD mode is chosen and
  again on **Check devices**. The check switches no LED on and leaves the board off.
- Each ROI tab has a typed **Diameter** for its circle, and on RWD one per camera, as
  well as dragging. RWD circles are kept between OFRS's 40 and 544 px.
- DBF now tracks how long the RWD LEDs have been on and shows it under **LED warm-up**.
  RWD recommends 5 minutes of warm-up before recording, and Live view, preview and
  recording all count. **Record** asks before starting a recording with less than
  5 minutes of warm-up. A gap of up to 3 minutes, such as the preview, keeps the
  warm-up. The reminder can be switched off in the panel.
- Recordings have start and stop options, as in OFRS:
  - **Start:** immediately, after a delay of up to 24 h, or on a chosen TTL input
    edge;
  - **Stop:** after the duration, on **Stop** (at most 24 h), or on a chosen TTL
    input edge, with the duration as the maximum length.

  DBF connects and opens the cameras before it waits, with the LEDs off. For a TTL
  start on RWD, it runs the sequencer with every LED disabled at 0 % so the board
  reports inputs. **Stop** while waiting records nothing. The NWB system events record
  the trigger (`recording_start_trigger`, `recording_stop_trigger`), including the
  start edge's board tick. The options are saved with the settings and need no new
  preview.
- Event marking:
  - The new *TTL inputs and events* panel sets which TTL inputs are recorded, their
    labels and edges.
  - Name keys 1–4 as markers. While recording, press the key or its button to mark
    the event.
  - Name TTL pulses on an input by their width, for example *Lever* for 50–150 ms.

  Marks show as dashed lines on the live traces. Each NWB file stores them in a new
  `event_marks` table with their source (key, button, or ttl). Operator marks are
  timed on the host clock through the latest camera frame. TTL marks take the
  pulse's rising edge on the board clock. Settings files keep them.
- Sequential excitation: recordings can light the LEDs for an on time and then keep
  them dark for an off time (1 s to 24 h each), repeating, to limit photobleaching.
  - **On RWD:** the board runs dark between windows, so TTL inputs and a TTL stop
    still work. Each window relights on schedule, within a frame period in
    simulation.
  - **Records:** `excitation_paused` and `excitation_resumed` events mark the windows.
    The gaps are intentional, so they are not marked invalid.
- The live traces have a third Y axis mode, **dF/F, control fit**. Each signal's F0
  is the isosbestic control (410 nm on RWD, 405 nm on Custom) fitted to that signal
  by least squares over the recording so far. It changes only the display, and the
  settings keep it.
- RWD TTL outputs run programs:
  - **Start:** at the recording's start, on a **Fire** button, or when one ROI's live
    dF/F crosses a threshold;
  - **Timing:** a delay; timed trains with gaps and cycles; further steps with their
    own pulses; repeats of the whole program.

  Each train is recorded as an `output` event mark with its length, for example for
  optogenetic stimulation, and is shaded on the live traces. **Test** drives an output
  for 1 s with the LEDs off, after asking. Existing settings keep their continuous
  trains. Trains are timed from the host to within a few milliseconds.
- **Measure power** in the RWD panel reads a Thorlabs PM100 or PM400 power meter
  over VISA (new `power-meter` extra, `pyvisa`). After asking, it lights each enabled
  LED alone, continuously, at its set power and sets the meter's wavelength
  correction. It lists each LED's power in mW and switches every LED off again. It
  has not yet been run with a physical meter.
- RWD recordings end with a camera-diagnostics event: frames delivered, incomplete
  frames, and frames lost to a full host queue.

### Changed

- **Stop** ends a running preview; the preview button no longer doubles as a stop
  button.
- Every failure dialog is also appended to `logs/dbf-errors.log` in the settings
  folder. When an RWD camera delivers no frame after a sequencer start, the message
  now gives the frame rate, exposure, trigger period, LED powers, and the cameras'
  delivered and incomplete frame counts.
- The live traces add a **dF/F, rolling F0** mode. F0 at each moment is the median
  of the preceding *Baseline* seconds, taken over short bin means, so slow drift such
  as bleaching or changing room light drops out and brief transients remain.
  **dF/F, control fit** now hides the 405/410 nm trace, which is already divided out
  of every signal.
- **Run preview** now runs until **Stop** (10 minutes at most), so it can be
  used to set LED powers and inspect the signal. On RWD the power sliders stay live
  during preview and live view: each change restarts the board's LED cycle with the
  new power, records an `rwd_led_power_changed` event, and marks the short gap invalid.
  A preview validates recording only if it ended on the current settings.
- With no saved settings, the application now starts on the RWD system.
- The *Acquire* tab scrolls its settings column and its live traces separately, so
  the window keeps a fixed height. Each ROI's trace row is a fixed 230 px; more ROIs
  scroll within the trace area. LED excitation now sits above *TTL inputs and
  events*, and camera gain is a slider with a typed value beside it.
- Recovery spools moved to schema v5, which adds the event-mark log. Spools from
  schemas 1–4 still load.
- The setup window keeps each finished worker until Qt has deleted it. Dropping it at
  once could delete it from two threads at the same moment and crash DBF after a
  device check.
- The Alvium cameras now stream into 64 buffers instead of 16 (about half a second
  each at 120 frames/s). With 16, camera 1 occasionally delivered an incomplete frame
  at 120 frames/s, which cost a sequencer restart.

- The recovery spool's queue now holds 30 s of trace-only frames (raw-frame recordings
  are capped at about 1 GB). A multi-second disk stall no longer ends a high-rate
  recording; the old 64-frame queue lasted half a second at 120 frames/s.
- Recovery spools moved to schema v4. Committed chunks are listed in an append-only
  index, so each commit costs the same however long the recording runs. Under the
  old manifest list a 120 frames/s recording fell behind after about 20 minutes.
  Chunks hold about a quarter second of frames at high rates. An interrupted spool now
  recovers even when its event logs end with lines written after its last manifest
  update. Spools from schemas 1–3 still load.
- RWD timing at high frame rates:
  - the board's 120 Hz period (8.333 ms) is modelled correctly;
  - the trigger-period check is tighter;
  - the restart start-delay check is skipped above 50 Hz, where host timing scatter
    made it fire falsely.
- RWD timing and robustness fixes from DBF's own runs on an R821:
  - Exposures at frame rates that do not divide 100 000 µs (for example 15 or 30 Hz)
    are now timed on the board's real trigger period, 1/fps truncated to 10 µs.
    Timing them at exactly 1/fps would have drifted against TTL edges by up to
    0.25 %.
  - Repeated controller messages that the board resends when an acknowledgement is
    late are ignored, so they no longer stop a recording.
  - TTL edges from before the first exposure are counted instead of recorded.
  - The acquisition loop no longer waits on an idle serial port, and ROI masks are
    cached, so 50 Hz recordings keep up.
  - The stall check judges missing frames by arrival time, not by how far the loop
    has got.
  - Camera discovery re-scans briefly when a camera is not listed yet.
- RWD sessions now time each sequencer start from before the enable command is sent,
  and the Alvium adapter skips non-USB3 cameras such as Vimba X's simulators, which
  shortens RWD startup. Both changes came from the first DBF-driven runs on an R821.
- NWB frame events now record each exposure's camera index, camera hardware
  timestamp, and wavelength source for both systems, and the recovery spool moved to
  schema v3. Earlier spools still load and recover. The Custom simulator now refuses
  RWD settings.
- The setup window's RWD mode now previews and records on the RWD hardware. Its
  RWD panel:
  - warns that the unit has no fail-safe and names the power switch;
  - picks the controller's COM port;
  - configures pulse trains on the four TTL outputs.

  The camera calibration view switches between camera 1 (410/470 nm) and camera 2
  (560 nm). There each fiber's camera-2 circle is placed separately, over that
  camera's latest frame.
- Setup now offers exactly two acquisition systems: **Custom** (DBF's own camera and
  timing controller, simulator-backed today) and **RWD** (direct control of RWD
  hardware).
- Settings files are now format v3 with source kinds `custom` and `rwd`. Settings v1
  files and v2 `native` sources migrate to Custom. v2 RWD TCP-bridge sources migrate to
  RWD mode. Their session and fiber metadata are kept. Channels reset to the RWD LEDs
  at 5 % and the camera to the Alvium defaults. Circles are rescaled to fit the RWD
  sensor if needed. A warning names each change and every dropped connection field.
  The same migration applies to settings embedded in earlier NWB recordings.

### Removed

- Removed the read-only bridge to RWD's exported TCP stream, including `--rwd-settings`,
  `--rwd-wire-capture`, `--rwd-replay`, `--inspect-rwd-capture`, the trace-only RWD
  spool and NWB writer, and the RWD TCP GUI fields. It had only synthetic validation
  and is superseded by RWD direct control. `--inspect-spools` lists any `*.rwd-spool`
  as unsupported and `--recover-spool` refuses it; recover such spools with DBF 0.2.1.

## 0.2.1 - 2026-09-02

### Added

- Added a versioned 64-bit Windows installer build. Each published GitHub release now
  freezes the GUI and scientific stack, compiles a per-user Setup executable, tests
  silent installation, launch, and uninstall, and attaches it with SHA-256 checksums
  while attempting GitHub build provenance when the repository plan supports it.
- Added synchronized PyPI and GitHub Release automation using Trusted
  Publishing. Exact tag/version/changelog checks prevent mismatched releases, and
  the wheel and source distribution must pass tests and strict metadata validation
  before production publication.
- Added separate end-user installer, developer Conda, and PyPI installation paths,
  plus a release guide covering protected environments and one-time publisher setup.

### Changed

- The Conda environment now installs the project editably with GUI, development, and
  release dependencies from `environment.yml`.

## 0.2.0 - 2026-09-02

### Added

- Added the evidence-based RWD read-only streaming contract, including fixed
  fluorescence/event layouts, exact 410/470/560 labels, TCP framing rules, event
  semantics, known ambiguities, and the replay/bench gates required before claiming
  live validation.
- Added a discriminated native/RWD session source. RWD settings persist host/port,
  timeouts, preamble policy, explicit timestamp and value scales, expected machine
  name, device wavelengths, and unique device-channel-to-fiber mappings.
- Added typed RWD fluorescence and event domain records that retain raw machine-name
  bytes, device channel, raw uint32 timestamps/values, exact wavelength identity,
  fixed event-name bytes, and ON/OFF status.
- Added a pure incremental RWD decoder for arbitrarily fragmented or coalesced TCP
  input, explicit/automatic four-byte preambles, fixed record validation, stable
  machine identity, configured channels/wavelengths, EOF truncation, and fail-closed
  malformed streams. Synthetic golden hex fixtures cover every documented wavelength
  mask, mixed data/events, rollover endpoints, and faults without containing animal
  data.
- Added a separate trace-only RWD recovery spool and canonical NWB finalizer. The
  bounded background writer checksums configuration, runtime provenance, connection
  metadata, mixed record chunks, system events, and invalid spans; recovery validates
  exact counts and resumes interrupted multi-fiber promotion before removing a spool.
- Each mapped RWD fiber/animal now gets an independently validated NWB containing
  exact 410/470/560 identities, raw uint32 ticks and vendor values, configured scales,
  rollover-resolved timestamps, scaled response series, named ON/OFF events, and
  complete settings/provenance. RWD files explicitly omit unsupported camera frames,
  native exposure/TTL tables, LED commands, and inferred signal roles.
- Added the headless read-only RWD TCP client and acquisition coordinator. One owner
  thread connects, incrementally decodes and spools records with short stop polling;
  connect failure, idle timeout, clean disconnect, truncation, malformed bytes, queue
  pressure, and storage failure remain distinct surfaced faults. Automatic reconnect
  is intentionally disabled so a gap or changed RWD state cannot be hidden.
- Added `dbf --rwd-settings FILE --duration SECONDS`, combined native/RWD spool
  inspection, and suffix-aware recovery. RWD capacity preflight uses a persisted
  maximum expected record-rate bound without changing the vendor acquisition rate.
- Added source selection at the top of desktop session setup. Choosing RWD switches
  to read-only connection settings, exact 410/470/560 visibility, and fiber/subject
  metadata while hiding camera calibration, raw-frame retention, LED voltage, and
  wavelength-image controls that the RWD stream cannot support.
- Native ROI-vector samples and asynchronous RWD device samples now feed one
  source-neutral immutable live-trace contract keyed by stable `fiber_id` and exact
  wavelength. Each fiber/wavelength curve owns its timestamps, so display-only
  windowing, extrema-preserving decimation, and dF/F no longer assume synchronized
  vector samples and never alter stored raw data.
- Added explicit RWD device-channel and user-facing channel-label fields for every
  enabled fiber/animal. Duplicate device channels fail validation, imported mappings
  restore exactly, and each label is embedded in the per-fiber photometry metadata.
- Added live RWD connection, byte/record decoder, bounded spool queue, committed
  record, and named event ON/OFF status. Existing finalization progress now applies
  to both native ROI files and RWD fiber files.
- Added a persisted display-only trailing-mean window based on elapsed seconds. Raw,
  smoothed, and dF/F views share independently timed fiber/wavelength buffers; the
  smoothing and dF/F pipeline never mutates acquired or stored values.
- Added a versioned exact-wire RWD bench artifact with socket-chunk receipt times,
  parsing/remapping contract, runtime provenance, resolved stream identity, terminal
  outcome, per-chunk checksums, and a whole-stream SHA-256 digest. Completed captures
  are atomically promoted; interrupted partials are retained and rejected for replay.
- Added capture inspection and deterministic unpaced replay through the production
  decoder, recovery spool, and per-fiber NWB finalizer. Replay rejects changed
  scientific parsing/mapping settings and preserves captured host receipt times.
- Added an RWD operator and physical-validation guide covering connection order,
  channel/animal mapping, recovery, exact-wire evidence, replay, failure handling,
  and the measurements required before claiming live hardware validation.
- Added typed acquisition-fault and system-event records for camera/controller
  disconnects, malformed controller streams, clock discontinuities, queue pressure,
  and storage failures. When committed samples exist, the fault classification and
  invalid-time marker are drained into the recoverable spool before it closes.
- Added structured diagnostics for bounded spool queue depth/capacity, peak pressure,
  committed chunks/frames, write latency, dropped frames, clock residuals, and each
  multi-ROI NWB finalization stage.
- Added conservative storage preflight before arming. Estimates account for the
  recovery spool, one independently useful NWB per ROI, optional duplicated raw
  frames, reference images, overhead, and a free-space reserve.
- Added read-only direct-child spool discovery and inspection with checksum-validated
  frame, trace, TTL, invalid-time, system-event, completeness, schema, and ROI counts.
  The CLI exposes this as `dbf --inspect-spools DIRECTORY`.
- Every native camera exposure now retains its actual commanded LED voltage, host
  receipt time, and per-ROI saturation fraction through the recovery spool and into
  each independently validated animal NWB file.
- Added explicit excitation event records and `invalid_times` intervals with both a
  human-readable reason and the originating fault/event.
- Added an embedded runtime provenance snapshot containing the application, Python,
  operating system, dependency, acquisition-adapter, and protocol versions.

### Changed

- Settings snapshots now use format v2. Version-1 settings migrate explicitly to the
  native camera/controller source with a visible warning; malformed or unknown
  versions remain rejected.
- Recovery is now idempotent. It validates and reuses matching canonical or partial
  ROI outputs, resumes an interrupted all-ROI promotion, and rewrites only a corrupt
  unvalidated partial. Existing canonical files are never silently replaced.
- Closing the GUI during recording or draining requests a safe stop and defers window
  destruction until the acquisition worker has drained and finished.
- Commanded-voltage series now contain one value per observed exposure instead of a
  single value reconstructed from the initial configuration. Interrupted recordings
  retain empty series for configured wavelengths that were not observed.
- Recovery spools now use schema version 2 while retaining explicit, marked recovery
  support for schema version 1 spools that did not store per-frame host receipt and
  intensity provenance.

### Fixed

- Made trace-horizon button selection use the button group's stable integer signal,
  avoiding a PySide6 6.8/macOS callback-binding failure seen in the release matrix.

## 0.1.6 - 2026-08-29

### Added

- Added read-only GitHub Actions CI across Windows and macOS on Python 3.11, 3.12,
  and 3.13, with lint, formatting, synchronized-contract, and full-suite gates.
- Added isolated core and GUI wheel smoke tests on Windows and macOS. They install
  the built artifact in a fresh environment outside the checkout, then verify the
  CLI version, headless NWB acquisition, GUI import, and packaged logo.
- Recording now requires a successful non-writing preview for the current settings.
  Preview displays live frames and ROI traces while checking frame/exposure ordering,
  explicit wavelength coverage and voltage commands, camera dtype/shape, finite ROI
  extraction, and saturation bounds; relevant setting changes require a new preview.
- Every ROI can now be enabled or disabled independently. Disabled definitions remain
  available in JSON/default settings and embedded recording settings, while only
  enabled ROIs are extracted, plotted, and written as per-animal NWB files.

### Fixed

- Made display-horizon button signals reliable across the supported Python and macOS
  combinations, and made the synchronized-agent-contract CI gate independent of Qt.

## 0.1.5 - 2026-08-29

### Added

- Added complete, versioned JSON configuration files covering session metadata,
  recording and camera settings, excitation channels, TTL inputs, display choices,
  and every subject-specific ROI and its exact geometry.
- Added GUI actions to save settings, load settings, load settings from a previous
  DBF NWB file, and make the current setup the startup default. The default and file
  picker location is the operator's real Windows Documents folder, including
  redirected Documents folders.
- Every new per-ROI NWB file now embeds the same complete configuration snapshot for
  exact restoration. Legacy DBF NWBs restore all recoverable settings and sibling
  ROIs while explicitly warning about fields those older files never stored.

### Changed

- The main window now opens at the same 2300 × 1300 size as DriftlessFLIP, with the
  same 1408 × 792 minimum size.
- Removed the small increment/decrement stepper buttons from every numeric input in
  the GUI. Values remain directly editable, and excitation voltages retain their
  dedicated sliders.
- The mouse wheel over the main trace display now scrolls the Acquire page instead
  of zooming a graph. Page scrollbars use a slimmer dark style without arrow buttons.
- Every ROI row now uses exactly the same numeric x-axis range. Drag a horizontal box
  for time-only zoom, drag a vertical box for y-only zoom, and double-click any row to
  reset all trace zoom to the selected time horizon and automatic y-ranges.

## 0.1.4 - 2026-08-29

### Added

- Live fluorescence is now arranged as one plot row per ROI, with the 405, 470,
  and 565 nm traces overlaid so fibers with very different signal ranges no longer
  distort one another's y-axis.
- Added independent 405, 470, and 565 nm visibility controls and an Absolute/dF/F
  display selector. dF/F uses a configurable initial-window median baseline computed
  separately for every ROI and wavelength; the transformation is display-only and
  never changes acquired or stored samples.

## 0.1.3 - 2026-08-29

### Added

- Added 15 s, 1 min, 10 min, 1 h, and Full live-trace display horizons modeled on
  DriftlessFLIP, with clear availability state during a recording.
- Live traces now use display-only, power-of-two anchored min/max decimation with a
  point budget tied to plot width. Every acquired value remains available to storage;
  only the graphics payload is reduced for long views.

## 0.1.2 - 2026-08-29

### Added

- Added a dedicated live camera tab with independent, continuously updated panels
  for 405, 470, and 565 nm exposures.
- Acquisition spools now preserve a representative original uint16 frame for every
  wavelength observed, including when full raw-frame retention is disabled.
- Every ROI/animal NWB file now includes the original per-wavelength reference
  frames and derived fixed-scale RGB copies with that file's ROI outlined.

## 0.1.1 - 2026-08-29

### Added

- Each ROI now has its own animal ID, brain region, sensor type, age, and sex.
- Every acquisition writes one validated NWB file per ROI and animal, with a
  single-column fluorescence series and shared timing, TTL, and frame provenance.
- Excitation voltage controls are now 0–5 V slider bars with live numeric readouts.
- The calibration workspace now provides a separate subject metadata tab for every
  ROI while keeping the experimenter as session-level metadata.
- Added the short `dbf` command for launching the GUI, running simulations,
  recovering spools, and checking the installed version.
- Added Conda installation instructions using a short `dbf` environment name and a
  working GitHub-based pip install while the first PyPI release is pending.
- Added a reusable `environment.yml` for creating the supported Python 3.13 Conda
  environment.
- Added a living development roadmap covering reliability, controller and camera
  integration, one-clock rig validation, operator workflows, replay and analysis,
  quality control, and release engineering.
- Added Thorlabs Python camera API integration notes covering SDK ownership,
  discovery, configuration, hardware triggering, frame polling and buffer lifetime,
  cleanup, error handling, and the remaining CS505MU bench-validation questions.

## 0.1.0 - 2026-08-29

### Added

- A new Driftless Bundle Photometry logo and application icon.
- A refreshed trace-first desktop interface with clearer session setup, live status,
  configuration summaries, and camera/ROI calibration workspace.
- The application version is now shown on the main page and in the window title.
- The PySide6 dependency is bounded to the tested 6.8 release line for reliable
  Windows and Python 3.13 startup.
- Simulator-backed acquisition for 1-9 circular fiber ROIs and interleaved 405, 470,
  and 565 nm channels.
- Validated, self-contained NWB output, optional lossless raw frames, TTL edge events,
  recovery spools, and explicit acquisition lifecycle states.
- A versioned controller protocol and lazy physical-camera integration boundary.

### Known limitations

- Physical camera, controller, firmware, trigger wiring, and LED electronics still
  require validation on the Windows hardware rig. Simulator success is not physical
  hardware validation.
