# Driftless Bundle Photometry agent reference

Detail behind [`AGENTS.md`](AGENTS.md), which says when to read each section.

## NWB file contents

Use a hybrid of core NWB and `ndx-fiber-photometry`:

- `NWBFile`, per-ROI `Subject`, `DeviceModel`, and `Device`: subject, session, and
  hardware provenance.
- `ndx-fiber-photometry`/`ndx-ophys-devices`: fibers, indicators, excitation
  sources, photodetector, filters, commanded voltage, and per-wavelength response
  series.
- One raw `FiberPhotometryResponseSeries` per enabled wavelength in each file,
  shaped `[time, 1]`, with explicit timestamps.
- Core ROI table, calibration image, and per-wavelength camera references: the
  authoritative circular camera-space ROI represented by that file, plus derived
  fixed-scale RGB views with the ROI outlined.
- Core `ImageSeries`: optional embedded lossless chronological `uint16` frames.
- Core `EventsTable`: TTL edges, camera exposures, excitation events, dropped frames,
  and system events.
- `invalid_times`/`TimeIntervals`: bad continuous spans.
- Processing modules: immutable derived traces and QC.
- A versioned complete settings snapshot: session metadata, camera/controller and
  channel settings, display preferences, and all configured ROIs. Embed the snapshot
  in every per-ROI file so any one current-format NWB can restore the whole setup;
  legacy imports must identify fields that were not historically persisted.

RWD hardware commands LED power as a 0–100 % ratio rather than a voltage. Its files
store a core `TimeSeries` per LED (`led_<nm>_commanded_power`, unit percent) instead
of commanded-voltage series. Every exposure in every file records its camera index
and whether its wavelength was controller-reported or phase-derived.

Use NWB seconds on a shared session time base and preserve raw camera frame IDs and
controller ticks for forensic reconstruction. Use stable `fiber_id` values to map
camera ROIs to fiber-photometry table rows.

## Hardware modules

- `hardware.base`: the `RigSource` interface every acquisition source implements.
  `hardware.simulator` is the Custom system's simulator; `hardware.thorlabs` only
  detects the Thorlabs SDK (no camera implementation exists yet).
- `hardware.controller_protocol` and `hardware.controller_serial`: the Custom
  controller's protocol codec and lifecycle guard, and its serial transport.
- `hardware.rwd_controller_protocol` and `hardware.rwd_usb_capture`: the RWD
  controller codec and the offline decoder for USB captures of RWD software sessions.
  Neither may touch hardware.
- `hardware.rwd_timing`: RWD wavelength identity, trigger-grid timing, and TTL clock
  alignment. Pure; it must not touch hardware.
- `hardware.rwd_transport`, `hardware.alvium`, and `hardware.rwd_rig`: the only RWD
  modules that open hardware. `hardware.rwd_devices` (device check, LED power
  measurement, output test) drives it only through them. `hardware.rwd_outputs`
  (TTL output program timing) is pure. `hardware.rwd_board_simulator` and
  `hardware.rwd_rig_simulator` are their test and simulator stand-ins.
