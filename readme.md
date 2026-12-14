# Driftless Bundle Photometry

**Version 0.4.102** · [What's new](WHATS_NEW.md)

Driftless Bundle Photometry (DBF) records multichannel fiber photometry from a camera
imaging the face of a fiber bundle. It interleaves the excitation LEDs, measures each
fiber's circle on every frame, timestamps behavior TTL inputs, and saves one validated
NWB file per fiber and animal. It drives RWD R821 hardware directly on Windows. The
planned Custom system runs only as a simulator so far. See
[Current implementation](#current-implementation) for details.

## Before long recordings: prepare the acquisition PC

Background jobs on the recording PC can stall it long enough for a camera to deliver
an incomplete frame. On RWD hardware, DBF then marks about 0.2 s invalid and restarts
the sequencer to get back in step. Each restart is logged, and the data is still
usable. On the bench PC (2026-11-15/16), every restart was on camera 1, which records
two of the three wavelengths at 80 frames/s. They traced to these jobs:

1. **Dell SupportAssist / TechHub hardware sweeps.** Dell's monitoring agent checks
   drive and hardware health every 30 minutes, and restarts matched its sweep times
   to the second. On Dell PCs, turn off automatic scans and data collection in
   SupportAssist. Or, as an administrator, set the *Dell TechHub* and
   *Dell SupportAssist* services to Manual, or uninstall SupportAssist.
2. **Windows automatic maintenance.** Restarts clustered in its default overnight
   window, about 02:00–04:30. In *Control Panel → Security and Maintenance →
   Maintenance → Change maintenance settings*, move it to a time when nothing is
   recorded. Also untick *Allow scheduled maintenance to wake up my computer*.
3. **Windows Search indexing the recordings.** DBF writes many small files while it
   records. In *Settings → Privacy & security → Searching Windows*, add the recording
   output folder under *Exclude folders from enhanced search*.

Also keep heavy work off the PC during a recording, and connect the cameras to a USB 3
port on the back of the PC rather than the front panel. After a recording, run
`dbf --audit-recording <animal folder>`. Its `restarts` line lists each restart and
its cause, and the session log gives each one's clock time.

A Python-based, trace-first multichannel fiber-photometry acquisition system.

The application supports up to nine circular fiber ROIs, interleaved multi-wavelength
excitation, four edge-recording TTL inputs, optional lossless raw frames, and one
self-contained NWB-HDF5 output per ROI and animal. It drives an RWD R821
multichannel photometry system and its two Allied Vision cameras directly, without
RWD's OFRS software (410/470/560 nm; bench-tested on one R821, see
[the operator guide](docs/rwd-direct-operator-guide.md)), and has a Custom simulator
path (405/470/565 nm). Windows is the physical-hardware target; the simulator and GUI
demo are cross-platform. See [Installation](#installation).

## Current implementation

- Immutable validation for sessions, channels, circular ROIs, camera settings, and
  TTL inputs.
- Deterministic simulator and a shared headless acquisition engine with explicit
  lifecycle states.
- Bounded, checksummed, chunked session spools that survive interruption and disk or
  finalizer errors.
- Pre-arm storage-capacity checks and structured live diagnostics for queue pressure,
  write latency, dropped frames, clock residuals, and NWB finalization stages.
- Typed acquisition faults are committed as system events and invalid-time markers
  before an incomplete spool closes whenever committed samples can be recovered.
- Canonical NWB finalization using PyNWB, `ndx-fiber-photometry`, and
  `ndx-ophys-devices`, including a separate subject, brain region, sensor type, and
  validated file for every ROI.
- Exact per-exposure commanded intensity (voltage on Custom, percent power on RWD),
  controller sequence/tick, camera frame ID,
  host receipt time, per-ROI saturation QC, explicit excitation events, and marked
  invalid continuous spans in every independently interpretable animal file.
- Trace-first PySide6/pyqtgraph desktop demo with a separate calibration image and
  draggable circular fiber ROIs, plus separate live camera panels for each excitation
  wavelength (405, 470, and 565 nm on Custom; 410, 470, and 560 nm on RWD).
- Selectable 15 s, 1 min, 10 min, 1 h, and Full trace horizons with display-only
  extrema-preserving decimation, keeping long recordings responsive without changing
  acquired or stored samples.
- One live plot row per ROI with overlaid per-wavelength traces, independent
  wavelength visibility controls, and Absolute or display-only dF/F views with a
  configurable per-ROI/per-wavelength median baseline window or an F0 fitted from
  the 405/410 nm control.
- Optional display-only trailing-mean smoothing uses elapsed seconds, works with
  asynchronously sampled channels, and never changes acquired or stored values.
- Independent enable/disable controls for each ROI; disabled definitions remain in
  saved settings but are excluded from extraction, live traces, and NWB output.
- A required non-writing acquisition preview that validates timing, explicit
  wavelength coverage, commanded voltages, camera frames, ROI extraction, and
  saturation before enabling each recording.
- Synchronized numeric time axes across all ROI rows, horizontal/vertical drag-box
  zoom, double-click zoom reset, and page scrolling—not graph zoom—under the mouse
  wheel.
- Clean numeric entry fields without embedded increment/decrement stepper buttons.
- Versioned, human-readable JSON settings with GUI actions to save, load, set startup
  defaults, and restore the complete setup from a previous DBF NWB recording.
- Two acquisition systems, chosen first in setup and persisted in settings v3:
  **Custom** (DBF's own camera and timing controller, simulator-backed today) and
  **RWD** (direct control of an RWD R821 and its two cameras). Settings
  v1 and v2 files migrate explicitly with a visible warning.
- A raw uint16 reference frame and fixed-scale ROI-annotated diagnostic view for
  every wavelength observed in a recording are saved inside each ROI NWB file.
- Host side of the planned Custom timing controller's versioned, checksummed protocol:
  a lifecycle guard, handshake and configuration acknowledgement, heartbeat and
  watchdog, and a best-effort `STOP` on close. No firmware implements it yet, so the
  Custom system records only from the simulator.
- Lazy Thorlabs SDK detection that does not break simulator mode on macOS.

The CS505MU camera transport, serial controller transport, controller firmware, and
LED intensity electronics are not yet physically validated. Those require the real
Windows rig, vendor SDK, trigger cabling, DAC/driver hardware, and bench timing and
safety measurements. Simulator success is not evidence of physical validation.

RWD mode drives an RWD R821 controller board and its two Alvium cameras directly,
without RWD's software. It previews and records into the same per-ROI NWB files as the
Custom system. Each exposure's wavelength is derived from the camera and the LED cycle
and is marked as phase-derived. The RWD unit has no fail-safe: if DBF cannot switch
its LEDs off, the unit's power switch must. Read
[the RWD operator guide](docs/rwd-direct-operator-guide.md) before using it. The design and
bench evidence are in [the design record](docs/rwd-direct-control.md), and the
checks that validate the rig in the 0.4 line are in [the validation plan](docs/rwd-rig-validation.md). An offline
decoder for USB captures of RWD software sessions is also included
(`dbf --decode-rwd-usb-capture`). The earlier read-only bridge to RWD's TCP data
stream was removed after 0.2.1.

The historical MATLAB, Arduino, and Bonsai sources remain under `old mescoscope/`
for reference and are not runtime dependencies.

## Saving and restoring settings

The Configuration panel provides **Save JSON**, **Load JSON**, **Load NWB**, and
**Set as default**. A settings file includes all session metadata, recording duration,
output location, Custom/RWD system selection, camera and retention settings,
excitation states and voltages, TTL configuration, live-display preferences, and every
fiber's animal metadata. Settings v1 files migrate to the Custom system because they
predate system selection. Settings v2 files migrate with a warning: their `native`
source becomes Custom, and their RWD TCP-bridge source becomes RWD with every dropped
connection field named.

On Windows, DBF resolves the same Documents folder used by Explorer, including
OneDrive or other redirected locations, and uses its `Driftless Bundle Photometry`
folder for settings. **Set as default** writes `default_settings.json` there; DBF
loads that file automatically at startup. Save and Load dialogs open in the same
folder by default.

Every newly recorded per-ROI NWB file embeds the complete settings snapshot, so any
one of those files can restore the whole multi-ROI setup. DBF can also import older
per-ROI DBF NWBs: it gathers matching sibling files to recover all available ROIs and
warns when an old file never recorded a setting that must use a safe default.
Each file also embeds a separate runtime provenance snapshot with the application,
Python, operating-system, dependency, adapter, and protocol versions that governed
acquisition or recovery.

## Installation

| You want to… | Use |
| --- | --- |
| Record with an RWD R821 rig, or just run DBF on Windows | the **Windows installer** |
| Develop DBF or run its tests | the **Conda environment** |
| Use DBF in a Python environment you already manage | **PyPI** |

### 1. Windows installer (recommended for the rig PC)

1. Open the [latest GitHub release](https://github.com/mohebi-n-associates/DriftlessBundlePhotometry/releases/latest)
   and download `Driftless-Bundle-Photometry-<version>-Windows-x64-Setup.exe`.
   Optionally compare its SHA-256 digest with `SHA256SUMS.txt` from the same release.
2. Run it. It installs for the current user only, needs no administrator rights, and
   uninstalls cleanly from Windows Settings. The installer is not code-signed yet, so
   SmartScreen may warn about an unrecognized publisher (**More info → Run anyway**).
3. Launch **Driftless Bundle Photometry** from the Start menu.

The installer is self-contained: Python, Qt, the NWB libraries, the Allied Vision
camera API (`vmbpy`), the serial library for the controller, and the VISA library for
power meters are all inside it. It runs the simulator straight away. For RWD hardware,
add the drivers below. Their licences, and every other bundled package's, are in
`THIRD_PARTY_NOTICES.txt` in the installation folder, generated from what each build
bundles (`tools/third_party_notices.py`).

### 2. Drivers for an RWD R821 rig (once per PC)

1. **Allied Vision Vimba X**, with its USB transport layer, from
   [Allied Vision](https://www.alliedvision.com/en/products/software/vimba-x-sdk/).
   It provides the camera driver; DBF finds it through the `GENICAM_GENTL64_PATH`
   setting that the Vimba X installer adds. Install it before starting DBF, or restart
   DBF afterwards.
2. **Controller driver:** Windows Update installs the FTDI driver for the R821's USB
   cable, which then appears as a COM port. If it does not, install FTDI's VCP driver.
3. **Cameras:** keep RWD's `DeviceUserID` settings, `1` for the 410/470 nm camera and
   `2` for the 560 nm camera (Vimba X Viewer shows them).
4. **Optional, for Measure power:** a Thorlabs PM100 or PM400 needs a VISA runtime,
   such as NI-VISA or Thorlabs' Optical Power Monitor driver.

Then check the rig without switching any LED on. With a Conda or PyPI install:

```bash
dbf --check-devices
```

or, for the installed application (it has no console, so write the result to a file):

```powershell
& "$env:LOCALAPPDATA\Programs\Driftless Bundle Photometry\DriftlessBundlePhotometry.exe" --check-devices --report "$env:USERPROFILE\Desktop\dbf-devices.json"
```

The exit code is 0 only when the controller and both cameras are found; the report
names each device, its serial number or COM port, and what is missing. OFRS and its
licence dongle are not needed; close OFRS (and Vimba X Viewer) before starting DBF,
because only one program can use the controller and cameras at a time.

Before recording, read [Recording with RWD hardware](docs/rwd-direct-operator-guide.md):
it covers safety (**the RWD unit has no fail-safe; its power switch turns the LEDs off
if DBF or the PC stops**), circle placement, previews, and what each NWB file holds.

### 3. Conda environment for developers

**Install conda once per PC.** Either distribution works; the environment file uses
only the conda-forge channel.

- **Miniforge** (recommended): a small installer that defaults to conda-forge and has
  no licence terms for institutional use. On Windows, download
  `Miniforge3-Windows-x86_64.exe` from
  [conda-forge/miniforge](https://github.com/conda-forge/miniforge/releases/latest),
  or run `winget install --id CondaForge.Miniforge3 --scope user`. Install it for
  the current user (the default, `%USERPROFILE%\miniforge3`).
- **Anaconda or Miniconda**: if one is already installed, use it as is. Do not
  install Miniforge alongside it. Large organizations may need an Anaconda licence
  for Anaconda's `defaults` channel; DBF does not use that channel.

**Open a conda terminal.** On Windows, open **Miniforge Prompt** (Start menu entry
`miniforge3 Prompt`) or **Anaconda Prompt**. Neither installer adds conda to `PATH`,
so plain PowerShell and the VS Code terminal do not know `conda` until you run this
once from that prompt and then open a new terminal:

```bash
conda init powershell
```

On macOS and Linux, the installer offers to run `conda init` for your shell.

**Create the environment.** Clone the repository and let `environment.yml` create the
`dbf` environment plus an editable install with GUI, test, lint, build, and release
tools. Because the install is editable, changes to `src/` take effect without
reinstalling:

```bash
git clone https://github.com/mohebi-n-associates/DriftlessBundlePhotometry.git
cd DriftlessBundlePhotometry
conda env create --file environment.yml
conda activate dbf
python -m pytest
```

From the activated environment, plain `dbf` (or `dbf --gui`) opens the desktop
application with hardware support, and `dbf --demo` opens it with the simulator.
`dbf --headless` records a short simulated session without a window and prints the NWB
files it wrote under `demo-output/` (`--output` chooses another folder).

For RWD hardware, also install the hardware extras into that environment:
`python -m pip install -e ".[rwd,power-meter]"`, then check the rig with
`dbf --check-devices`.

If you have ever run `pip install --user` with a system Python of the same version,
pip can satisfy some of DBF's dependencies from your user site-packages
(`%APPDATA%\Python\Python313` on Windows) instead of the environment. Keep the
environment self-contained with:

```bash
conda env config vars set -n dbf PYTHONNOUSERSITE=1
conda activate dbf
python -m pip install -e ".[dev,release,rwd,power-meter]" -c constraints/nwb-stack.txt
```

`constraints/nwb-stack.txt` pins the exact PyNWB, HDMF, NDX, and NWB Inspector versions
that CI, the releases, and the Windows installer use, so NWB files are always written
by the tested combination.

After pulling dependency changes, synchronize the existing environment with:

```bash
conda env update --file environment.yml --prune
```

**Use it in VS Code** by selecting the environment's interpreter (**Python: Select
Interpreter**): `%USERPROFILE%\miniforge3\envs\dbf\python.exe` for Miniforge, or the
`envs\dbf` folder under your Anaconda or Miniconda install. `conda env list` prints
the path.

### 4. PyPI

Inside an existing Python 3.11–3.13 environment:

```bash
python -m pip install "driftless-bundle-photometry[gui]"            # GUI and simulator
python -m pip install "driftless-bundle-photometry[gui,rwd]"        # plus RWD cameras
python -m pip install "driftless-bundle-photometry[gui,rwd,power-meter]"  # plus power meters
dbf --version
dbf --demo
```

The distribution name is `driftless-bundle-photometry`, the short command and Conda
environment are `dbf`, and Python imports use `driftless_photometry`. The long
`driftless-photometry` command remains available. On macOS, use Conda or PyPI for the
simulator, replay, NWB, analysis, and GUI-demo paths; RWD hardware is Windows-only.

### Updates

A few seconds after it opens, DBF asks PyPI whether a newer release exists. The check
runs in the background and sends nothing about you, the PC, or any recording. If an
update is available, a notice names it and offers **Open download page** (the Windows
installer is on the GitHub release). Tick **Don't check for updates when DBF starts**
to stop the startup check. **Check for updates…** (in the **Configuration** box) checks
at any time, always answers, and has the same box to switch the startup check back
on. An offline PC simply sees no notice. Demo mode never checks. Do not update during a
recording.

### Where DBF keeps its files

- **Recordings:** the **Output root** on the Acquire tab (choose it with **Browse…** and
  keep it with **Set as default**). Files go to `<Animal ID>/<YYYY-MM-DD>/Photometry/` inside it:
  that animal's NWB files, named `<Animal ID>_<Brain region>_<ROI label>_<date>_<time>.nwb`,
  with the session's log, settings, and ROI maps beside them. A blank animal ID is
  saved as `NA`. Dates and times are the recording's start in the recording computer's
  time zone, so a recording recovered elsewhere keeps its names. Windows device names
  (`CON`, `NUL`, `COM1` …) cannot be animal IDs. A recording whose file names or paths
  would be too long for the file system (255 characters a name; 259 a path on Windows)
  is refused before it starts.
- **Settings:** `Documents\Driftless Bundle Photometry` holds `default_settings.json`
  (**Set as default**), `ui_preferences.json` (theme and the startup update check),
  and `logs\dbf-errors.log`.

## Running developer workflows

Run a headless simulated acquisition:

```bash
dbf --headless --duration 5 --raw
```

Decode the RWD controller traffic in a USB capture of an RWD software session:

```bash
dbf --decode-rwd-usb-capture path/to/session.pcapng --rwd-usb-csv path/to/session.csv
```

Captures can contain experimental data and must not be committed to the repository.

Run the GUI demo:

```bash
dbf --demo
```

Demo mode always runs the Custom simulator and ignores hardware defaults. Open
`dbf` or the installed desktop shortcut to use physical RWD hardware.
The GUI also offers **Review setup…**, a Stop button available on every tab
(Escape), and **Configuration → Recover an interrupted recording…**.

Recover all committed data from a complete or interrupted spool:

```bash
dbf --recover-spool path/to/session.photometry-spool
```

If recovery refuses a spool because a chunk is damaged ("checksum mismatch"), salvage
the rest. Damaged chunks are skipped, their time is marked invalid in every NWB file,
and the spool is kept:

```bash
dbf --recover-spool path/to/session.photometry-spool --salvage
```

Recovery also reports what a crash left half-written, as system events in every file:
a chunk that was written but never indexed is recovered
(`spool_unindexed_chunk_recovered`), and a chunk still being written when the computer
stopped is named as lost (`spool_partial_chunk`), with its time marked invalid.

Inspect direct child spools without creating or removing files:

```bash
dbf --inspect-spools path/to/output-directory
```

Inspection recognizes `*.photometry-spool` children, verifies checksums, and reports
counts plus completeness, invalid times, system events, schema, and output-file count.
Spools from the removed RWD TCP bridge (`*.rwd-spool`) are listed as unsupported and
must be recovered with DBF 0.2.1. It deliberately does not recurse
into unrelated directories. Successful recovery validates the complete
NWB set before removing the spool; add `--keep-spool` for forensic retention.
Recovery is idempotent and can resume if a process stopped after validating partials
or while promoting the multi-ROI set. Existing canonical files must match the spool
exactly and are never overwritten. Each session log ends its NWB file list with
`NWB file set complete: N of N ROI files validated and promoted` once the whole set is
in place. Incomplete acquisitions are explicitly
marked in the NWB system event table. Legacy schema-v1 spools remain recoverable, but
the resulting invalid-time record identifies the per-frame host receipt and commanded
intensity provenance that those older spools never persisted.

The storage estimate uses configured duration, total frame rate, image dimensions,
raw-retention policy, enabled ROI count, and a 64 MiB reserve. CI correctness tests
exercise non-realtime simulator sessions at 300 frames/s trace-only and 60 frames/s
with raw 32 × 24 frames for one ROI. These small-fixture bounds test queue/data
integrity; they are not throughput claims for the CS505MU or any physical rig.

Run the release gates:

```bash
python -m pytest --cov=driftless_photometry --cov-report=term-missing
python -m ruff check .
python -m ruff format --check .
python -m build
python -m twine check --strict dist/*
```

The complete release procedure and one-time Trusted Publisher setup are in
[the release guide](docs/releasing.md).

See [the architecture](docs/architecture.md) and the synchronized agent contracts
in `AGENTS.md` and `CLAUDE.md`. The planned hardware wire contract is documented in
[the controller protocol](docs/controller-protocol.md). Development priorities,
dependencies, and phase exit criteria are maintained in [the roadmap](roadmap.md).
