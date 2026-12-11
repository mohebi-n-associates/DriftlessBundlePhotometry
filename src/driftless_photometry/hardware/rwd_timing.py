"""Wavelength identity and session timing for RWD exposures.

The RWD controller reports no per-exposure records. Under the scoped exception in the
agent contract (approved 2026-10-20), an exposure's wavelength is derived from:

1. camera identity: the board triggers camera 2 only for 560 nm and camera 1 only for
   410 and 470 nm (bench);
2. its position in the board's LED cycle, counted from the first trigger after the
   sequencer is enabled, which bench tests showed is always the cycle's first LED;
3. per-camera hardware frame-ID and timestamp continuity: any missing, duplicated,
   early, or late exposure ends the run and requires a sequencer restart.

Session time is the board's trigger grid: within one sequencer run, slot ``k`` is
``k / fps`` after the run's first trigger. TTL edges carry raw board-clock ticks, and
one offset maps them onto that grid (see ``RWDTTLClock``). Nothing here touches
hardware; ``rwd_rig`` drives the hardware.
"""

from __future__ import annotations

import bisect
import math
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import pairwise

from driftless_photometry.config import RWD_PROFILE, SessionConfig, Wavelength, profile_for
from driftless_photometry.timing import TickUnwrapper

from .rwd_controller_protocol import (
    RWDCommand,
    RWDExcitationMode,
    RWDInputEdge,
    RWDLed,
    camera_timing,
    excitation_mode,
    excitation_mode_for,
    led_enable,
    led_power,
    trigger_period_s,
)

BENCH_RESTART_REASON = "restart requested for bench validation"
"""Starts the reason of every restart made by ``RWDRig.request_restart``."""

_LED_FOR_WAVELENGTH = {Wavelength(led.wavelength_nm): led for led in RWDLed}


@dataclass(frozen=True, slots=True)
class RWDExcitationPlan:
    """The board settings and LED cycle for one RWD session."""

    order: tuple[Wavelength, ...]
    """Enabled LEDs in the order the board cycles them (410 → 470 → 560, bench)."""
    power_percent: Mapping[Wavelength, float]
    frame_rate_hz: int
    exposure_us: int
    mode: RWDExcitationMode

    @classmethod
    def from_config(cls, config: SessionConfig) -> RWDExcitationPlan:
        if profile_for(config.source) is not RWD_PROFILE:
            raise ValueError("an RWD excitation plan needs an RWD session configuration")
        enabled = config.enabled_channels
        order = tuple(sorted(channel.wavelength_nm for channel in enabled))
        power = {channel.wavelength_nm: float(channel.power_percent or 0.0) for channel in enabled}
        return cls(
            order=order,
            power_percent=power,
            frame_rate_hz=int(config.camera.requested_fps),
            exposure_us=int(config.camera.exposure_us),
            mode=excitation_mode_for(_LED_FOR_WAVELENGTH[w] for w in order),
        )

    @property
    def period_s(self) -> float:
        """The board's trigger period, which is 1/fps truncated to 10 us (bench)."""

        return trigger_period_s(self.frame_rate_hz)

    @property
    def exposure_s(self) -> float:
        return self.exposure_us * 1e-6

    @property
    def cameras(self) -> tuple[int, ...]:
        return tuple(sorted({RWD_PROFILE.camera_for(w) for w in self.order}))

    @property
    def reference_camera(self) -> int:
        """The camera triggered by each run's first slot."""

        return self.camera_for_slot(0)

    def wavelength_for_slot(self, slot: int) -> Wavelength:
        return self.order[slot % len(self.order)]

    def camera_for_slot(self, slot: int) -> int:
        return RWD_PROFILE.camera_for(self.wavelength_for_slot(slot))

    def first_slot(self, camera: int) -> int:
        return self.next_slot(camera, -1)

    def first_frame_phase_needs_arrival_bound(self, camera: int) -> bool:
        """Whether only the first frame's arrival time can reveal a missed first trigger.

        If ``camera`` missed its first trigger, its first frame would be its next slot.
        That mislabels a wavelength only when the next slot is another wavelength. And
        when the camera's slot spacing from there differs from the spacing from its
        first slot (camera 1 with all three LEDs: steps 1, 2, 1, 2 periods), the second
        frame lands off the predicted grid and the tracker restarts anyway. Only an
        unchanged spacing with a changed wavelength (camera 1 with 410 + 470 nm alone)
        leaves the arrival time as the sole evidence. Other cameras' first frames are
        still cross-checked against each other.
        """

        slots = [self.first_slot(camera)]
        while len(slots) < 2 * len(self.order) + 2:
            slots.append(self.next_slot(camera, slots[-1]))
        if self.wavelength_for_slot(slots[0]) == self.wavelength_for_slot(slots[1]):
            return False
        steps = [b - a for a, b in pairwise(slots)]
        per_cycle = sum(1 for s in range(len(self.order)) if self.camera_for_slot(s) == camera)
        return steps[:per_cycle] == steps[1 : per_cycle + 1]

    def next_slot(self, camera: int, slot: int) -> int:
        """The first slot after ``slot`` that triggers ``camera``."""

        for candidate in range(slot + 1, slot + 1 + len(self.order)):
            if self.camera_for_slot(candidate) == camera:
                return candidate
        raise ValueError(f"no enabled LED triggers camera {camera}")

    def commands(self) -> tuple[RWDCommand, ...]:
        """Board settings in OFRS order; the sequencer must already be disabled."""

        commands: list[RWDCommand] = []
        for led in RWDLed:
            wavelength = Wavelength(led.wavelength_nm)
            commands.append(led_power(led, self.power_percent.get(wavelength, 0.0)))
            commands.append(led_enable(led, wavelength in self.power_percent))
        commands.append(camera_timing(self.frame_rate_hz, self.exposure_us / 1000))
        commands.append(excitation_mode(self.mode))
        return tuple(commands)

    def dark_commands(self) -> tuple[RWDCommand, ...]:
        """The same timing with every LED disabled at 0 %, for waiting on a TTL start.

        With the sequencer running this way the board reports TTL inputs reliably; with
        it stopped, edges were seen only sometimes (bench, 2026-10-20).
        """

        commands: list[RWDCommand] = []
        for led in RWDLed:
            commands.append(led_power(led, 0.0))
            commands.append(led_enable(led, False))
        commands.append(camera_timing(self.frame_rate_hz, self.exposure_us / 1000))
        commands.append(excitation_mode(self.mode))
        return tuple(commands)


@dataclass(frozen=True, slots=True)
class RWDCameraFrame:
    """The identity and timing fields of one delivered camera frame."""

    camera_index: int
    frame_id: int
    camera_timestamp_ns: int
    host_received_s: float


@dataclass(frozen=True, slots=True)
class RWDSlotAssignment:
    slot: int
    wavelength: Wavelength


@dataclass(frozen=True, slots=True)
class RWDContinuityBreak:
    """The run can no longer be attributed; ``fatal`` breaks cannot be fixed by a restart."""

    camera_index: int
    reason: str
    fatal: bool = False


@dataclass(slots=True)
class _PendingPhase:
    """A first frame whose own arrival was too late to prove it was the first slot."""

    limit_host_s: float
    exposure_end_bound_host_s: float
    frames: int = 1


@dataclass(slots=True)
class _CameraTrack:
    first_slot: int
    first_timestamp_ns: int
    last_slot: int
    last_frame_id: int
    last_timestamp_ns: int
    count: int = 1
    sum_x: float = 0.0
    sum_y: float = 0.0
    sum_xx: float = 0.0
    sum_xy: float = 0.0

    def add(self, slot: int, timestamp_ns: int, frame_id: int) -> None:
        x = float(slot - self.first_slot)
        y = float(timestamp_ns - self.first_timestamp_ns)
        self.count += 1
        self.sum_x += x
        self.sum_y += y
        self.sum_xx += x * x
        self.sum_xy += x * y
        self.last_slot = slot
        self.last_frame_id = frame_id
        self.last_timestamp_ns = timestamp_ns

    def period_ns(self, nominal_ns: float) -> float:
        """Least-squares camera-clock period; the nominal one until three frames exist."""

        if self.count < 3:
            return nominal_ns
        n = float(self.count)
        denominator = n * self.sum_xx - self.sum_x * self.sum_x
        if denominator <= 0:
            return nominal_ns
        return (n * self.sum_xy - self.sum_x * self.sum_y) / denominator


class RWDSegmentTracker:
    """Assign trigger slots to the frames of one sequencer run and detect any break.

    A run starts when the sequencer is enabled. Each camera's first frame takes that
    camera's first slot in the LED cycle; later frames must follow on the camera's own
    hardware clock with consecutive frame IDs.

    Where only arrival time can prove a first frame's slot, a first frame delivered
    late is not rejected at once. A frame cannot be received before its exposure ends,
    and camera timestamps give each later frame's exposure time relative to the
    first. So every later frame bounds when the first exposure ended: its own arrival
    minus the camera-clock time between the two. The earliest such bound over the
    next ``frames_for_phase_proof`` frames removes host delivery jitter. Until one
    falls inside the limit, ``phase_pending`` is true and no frame of the run may be
    recorded; if none does, the run breaks as before.

    With two cameras, each camera's first frames must line up on one trigger grid. Each
    frame bounds when its camera's slot 0 was triggered (its arrival minus the exposure
    and the slots since); host delivery only makes frames late, so the earliest bound
    over a camera's first ``frames_for_alignment`` frames removes host jitter. The
    cameras are compared once each has that many frames, and ``phase_pending`` holds
    the run until then. Comparing single first arrivals both raised false alarms (host
    scatter at 120 Hz) and missed a camera's skipped first trigger when the other
    camera's first frame happened to arrive late.

    Elsewhere a missed first trigger shows only on the camera's second frame (camera 1
    with all three LEDs: its 1-2-1-2 slot spacing puts that frame off the predicted
    grid). So a camera whose next slot is another wavelength also keeps
    ``phase_pending`` true until its second frame has passed the continuity checks;
    otherwise its first frame could be recorded under the wrong wavelength before the
    break is seen.
    """

    def __init__(
        self,
        plan: RWDExcitationPlan,
        *,
        enabled_host_s: float,
        tolerance_fraction: float = 0.25,
        period_tolerance: float = 2e-4,
        frames_for_period_check: int = 20,
        frames_for_phase_proof: int = 8,
        phase_proof_guard_s: float = 1e-4,
        frames_for_alignment: int = 2,
    ) -> None:
        if not 0 < tolerance_fraction < 0.5:
            raise ValueError("tolerance_fraction must be between 0 and 0.5")
        self._plan = plan
        self._enabled_host_s = enabled_host_s
        self._tolerance_fraction = tolerance_fraction
        self._period_tolerance = period_tolerance
        self._frames_for_period_check = frames_for_period_check
        self._frames_for_phase_proof = frames_for_phase_proof
        # Covers camera/host clock-rate difference over the proof frames (under 100 ppm).
        self._phase_proof_guard_s = phase_proof_guard_s
        self._pending_phase: dict[int, _PendingPhase] = {}
        self._frames_for_alignment = max(1, frames_for_alignment)
        # Earliest host-time bound on each camera's slot-0 trigger, from its frames.
        self._slot0_bounds: dict[int, float] = {}
        self._aligned = len(plan.cameras) < 2
        self._tracks: dict[int, _CameraTrack] = {}
        self._slot0_host_s: float | None = None
        self._slot0_camera: int | None = None

    @property
    def start_delay_s(self) -> float | None:
        """Host-time delay from the enable command to slot 0, including camera latency."""

        if self._slot0_host_s is None:
            return None
        return self._slot0_host_s - self._enabled_host_s

    @property
    def phase_pending(self) -> bool:
        """Whether a camera's first slot is still unproven; nothing may be recorded yet."""

        if self._pending_phase or not self._aligned:
            return True
        return any(
            track.count < 2 and self._next_slot_changes_wavelength(camera, track.first_slot)
            for camera, track in self._tracks.items()
        )

    def _next_slot_changes_wavelength(self, camera: int, slot: int) -> bool:
        plan = self._plan
        return plan.wavelength_for_slot(slot) != plan.wavelength_for_slot(
            plan.next_slot(camera, slot)
        )

    def first_timestamp_ns(self, camera: int) -> int | None:
        track = self._tracks.get(camera)
        return None if track is None else track.first_timestamp_ns

    def camera_period_ns(self, camera: int) -> float | None:
        track = self._tracks.get(camera)
        if track is None:
            return None
        return track.period_ns(self._plan.period_s * 1e9)

    def last_slot(self, camera: int) -> int | None:
        track = self._tracks.get(camera)
        return None if track is None else track.last_slot

    def observe(self, frame: RWDCameraFrame) -> RWDSlotAssignment | RWDContinuityBreak:
        plan = self._plan
        camera = frame.camera_index
        if camera not in plan.cameras:
            return RWDContinuityBreak(
                camera, f"camera {camera} delivered a frame but no enabled LED triggers it"
            )
        track = self._tracks.get(camera)
        if track is None:
            return self._first_frame(frame)
        if frame.frame_id <= track.last_frame_id:
            return RWDContinuityBreak(
                camera,
                f"camera {camera} repeated or reordered frame ID {frame.frame_id} after "
                f"{track.last_frame_id}",
            )
        if frame.frame_id != track.last_frame_id + 1:
            missing = frame.frame_id - track.last_frame_id - 1
            return RWDContinuityBreak(
                camera,
                f"camera {camera} frame ID jumped from {track.last_frame_id} to "
                f"{frame.frame_id}; {missing} frame(s) were not delivered",
            )
        nominal_ns = plan.period_s * 1e9
        period_ns = track.period_ns(nominal_ns)
        expected = plan.next_slot(camera, track.last_slot)
        predicted = track.first_timestamp_ns + (expected - track.first_slot) * period_ns
        residual_ns = frame.camera_timestamp_ns - predicted
        if abs(residual_ns) > self._tolerance_fraction * nominal_ns:
            step = (frame.camera_timestamp_ns - track.last_timestamp_ns) / period_ns
            expected_step = expected - track.last_slot
            if step - expected_step > 0.5:
                kind = "arrived after a missed exposure"
            elif step < expected_step - 0.5:
                kind = "arrived before its trigger slot"
            else:
                kind = "was off the trigger grid"
            return RWDContinuityBreak(
                camera,
                f"camera {camera} frame {frame.frame_id} {kind} "
                f"({residual_ns / 1e6:+.2f} ms from slot {expected})",
            )
        track.add(expected, frame.camera_timestamp_ns, frame.frame_id)
        if track.count >= self._frames_for_period_check:
            ratio = track.period_ns(nominal_ns) / nominal_ns
            if abs(ratio - 1.0) > self._period_tolerance:
                return RWDContinuityBreak(
                    camera,
                    f"RWD trigger period is {track.period_ns(nominal_ns) / 1e6:.4f} ms, not "
                    f"the commanded {nominal_ns / 1e6:.4f} ms at {plan.frame_rate_hz} Hz; "
                    "this frame rate is not supported by the board as commanded",
                    fatal=True,
                )
        alignment = self._observe_alignment(camera, expected, frame.host_received_s)
        if alignment is not None:
            return alignment
        pending = self._pending_phase.get(camera)
        if pending is not None:
            since_first_s = (frame.camera_timestamp_ns - track.first_timestamp_ns) * 1e-9
            pending.exposure_end_bound_host_s = min(
                pending.exposure_end_bound_host_s, frame.host_received_s - since_first_s
            )
            pending.frames += 1
            if pending.exposure_end_bound_host_s < pending.limit_host_s - self._phase_proof_guard_s:
                del self._pending_phase[camera]
            elif pending.frames >= self._frames_for_phase_proof:
                over_ms = (pending.exposure_end_bound_host_s - pending.limit_host_s) * 1e3
                return RWDContinuityBreak(
                    camera,
                    f"camera {camera}'s first frame arrived too late to establish wavelength "
                    f"phase ({over_ms:+.1f} ms from the limit at best over {pending.frames} "
                    "frames); a first trigger or frame may have been missed (reduce the "
                    "frame rate or camera/USB latency)",
                )
        return RWDSlotAssignment(expected, plan.wavelength_for_slot(expected))

    def _first_frame(self, frame: RWDCameraFrame) -> RWDSlotAssignment | RWDContinuityBreak:
        plan = self._plan
        camera = frame.camera_index
        slot = plan.first_slot(camera)
        # Causality, not a measured average USB latency: a completed later exposure
        # cannot arrive before its trigger plus exposure time. Beyond that boundary
        # the first delivered frame could be a later slot, even with consecutive IDs.
        # Fail closed at high rates/latencies rather than inventing an initial phase.
        # A late delivery alone is not proof of a later slot, so the next frames get
        # to bound this exposure's end before the run is rejected (see the class).
        next_slot = plan.next_slot(camera, slot)
        latest_unambiguous = self._enabled_host_s + next_slot * plan.period_s + plan.exposure_s
        if (
            plan.first_frame_phase_needs_arrival_bound(camera)
            and frame.host_received_s >= latest_unambiguous - self._phase_proof_guard_s
        ):
            self._pending_phase[camera] = _PendingPhase(latest_unambiguous, frame.host_received_s)
        slot0_host_s = frame.host_received_s - plan.exposure_s - slot * plan.period_s
        if self._slot0_host_s is None:
            self._slot0_host_s = slot0_host_s
            self._slot0_camera = camera
        self._tracks[camera] = _CameraTrack(
            first_slot=slot,
            first_timestamp_ns=frame.camera_timestamp_ns,
            last_slot=slot,
            last_frame_id=frame.frame_id,
            last_timestamp_ns=frame.camera_timestamp_ns,
        )
        alignment = self._observe_alignment(camera, slot, frame.host_received_s)
        if alignment is not None:
            return alignment
        return RWDSlotAssignment(slot, plan.wavelength_for_slot(slot))

    def _observe_alignment(
        self, camera: int, slot: int, host_received_s: float
    ) -> RWDContinuityBreak | None:
        """Tighten ``camera``'s slot-0 bound; compare cameras once each has enough frames."""

        if self._aligned:
            return None
        plan = self._plan
        bound = host_received_s - plan.exposure_s - slot * plan.period_s
        self._slot0_bounds[camera] = min(self._slot0_bounds.get(camera, bound), bound)
        counts = [self._tracks[c].count if c in self._tracks else 0 for c in plan.cameras]
        if min(counts) < self._frames_for_alignment:
            return None
        self._aligned = True
        bounds = {c: self._slot0_bounds[c] for c in plan.cameras}
        earliest = min(bounds, key=bounds.__getitem__)
        latest = max(bounds, key=bounds.__getitem__)
        offset_s = bounds[latest] - bounds[earliest]
        if offset_s > plan.period_s / 2:
            return RWDContinuityBreak(
                latest,
                f"camera {latest}'s first frames do not line up with camera {earliest}'s "
                f"({offset_s * 1e3:+.1f} ms at best over {self._frames_for_alignment} frames "
                "each); a first trigger may have been missed",
            )
        return None


@dataclass(frozen=True, slots=True)
class RWDAlignedEdge:
    edge: RWDInputEdge
    tick_us: int
    """The board tick, unwrapped, in microseconds (1 ms resolution)."""
    session_s: float


_RECENT_EDGES = 4096
"""Edges remembered to recognise a board retransmission, however late it arrives."""


@dataclass(slots=True)
class _PendingEdge:
    received: RWDInputEdge
    tick_us: int
    host_s: float


class RWDTTLClock:
    """Map board-clock TTL edges onto the session clock defined by the trigger grid.

    The board's millisecond tick and its trigger grid share one oscillator, so a single
    offset (the board time of session zero) maps every edge exactly up to that offset.
    The offset is estimated from host arrival times: frames arrive at least one exposure
    after their trigger, and edges arrive at least a serial transfer after they happen.
    The estimate uses the earliest arrivals of both near each edge, so its remaining
    error is the difference between the camera readout and serial delivery floors (a few
    milliseconds; bench characterization is pending).

    Edges are held until ``settle_edges`` have arrived or ``settle_s`` has passed since
    the first, then the offset is frozen so intervals between edges stay exact.

    Frames within ``window_s`` of an edge are preferred. When none is (edges while the
    LEDs are dark in sequential excitation), the clock waits for a frame after the last
    edge, or the end of the recording, and then uses the nearest frames at any distance.
    Board-to-host clock drift then adds to the offset's error in proportion to that
    distance, which ``anchor_distance_s`` reports. Edges are never dropped for lack of a
    nearby frame; only a recording with no frame at all leaves them unplaced.
    """

    def __init__(
        self,
        *,
        exposure_s: float,
        settle_edges: int = 8,
        settle_s: float = 10.0,
        window_s: float = 2.0,
    ) -> None:
        self.exposure_s = exposure_s
        self.settle_edges = settle_edges
        self.settle_s = settle_s
        self.window_s = window_s
        self.offset_s: float | None = None
        """Board time of session zero, in seconds, once frozen."""
        self.edges_used = 0
        self.duplicate_edges = 0
        """Exact repeats of a recent edge (board retransmissions), dropped."""
        self.late_edges = 0
        """Edges that arrived after a later one; placed by their own tick."""
        self._recent: deque[tuple[int, str, int]] = deque()
        self._recent_set: set[tuple[int, str, int]] = set()
        self.anchor_distance_s = 0.0
        """Host-time distance between the edge and frame that set the offset."""
        self._unwrapper = TickUnwrapper(32)
        self._frames: list[tuple[float, float]] = []
        self._pending: list[_PendingEdge] = []

    @property
    def aligned(self) -> bool:
        return self.offset_s is not None

    def observe_frame(self, host_received_s: float, session_s: float) -> None:
        if self.offset_s is None:
            self._frames.append((host_received_s, host_received_s - session_s))
            oldest = host_received_s - self.window_s - self.settle_s
            # Before the first TTL, retain only the neighborhood needed for alignment.
            while self._frames and self._frames[0][0] < oldest:
                del self._frames[0]

    def add_edge(self, edge: RWDInputEdge, host_s: float) -> bool:
        """Queue one edge; False if it repeats a recent edge exactly (a retransmission).

        An edge whose tick is earlier than one already received (a retransmission whose
        first copy was corrupted, or a repeat outside the transport's message window)
        is placed by its own board tick rather than stopping the recording.
        """

        try:
            tick_us = self._unwrapper.unwrap(edge.tick_ms) * 1000
        except ValueError:
            tick_us = self._unwrapper.unwrap_earlier(edge.tick_ms) * 1000
            late = True
        else:
            late = False
        identity = (edge.line, edge.edge, tick_us)
        if identity in self._recent_set:
            self.duplicate_edges += 1
            return False
        self._recent.append(identity)
        self._recent_set.add(identity)
        while len(self._recent) > _RECENT_EDGES:
            self._recent_set.discard(self._recent.popleft())
        if late:
            self.late_edges += 1
        bisect.insort(self._pending, _PendingEdge(edge, tick_us, host_s), key=lambda p: p.tick_us)
        return True

    def release(self, host_now_s: float, *, final: bool = False) -> tuple[RWDAlignedEdge, ...]:
        """Return edges that can be placed on the session clock, freezing the offset."""

        if not self._pending:
            return ()
        if self.offset_s is None:
            settled = (
                len(self._pending) >= self.settle_edges
                or host_now_s - self._pending[0].host_s >= self.settle_s
            )
            if not (settled or final):
                return ()
            estimate = self._estimate_offset(self.window_s)
            if estimate is None:
                # No frame near any edge. A frame after the last edge means none nearer
                # can still come, so use the nearest frames at any distance.
                last_frame_s = self._frames[-1][0] if self._frames else None
                if not final and (last_frame_s is None or last_frame_s < self._pending[-1].host_s):
                    return ()
                estimate = self._estimate_offset(math.inf)
                if estimate is None:
                    if not final:
                        return ()
                    raise ValueError(
                        f"{len(self._pending)} TTL edge(s) arrived but no camera frame can "
                        "anchor them"
                    )
            offset, self.anchor_distance_s = estimate
            self.offset_s = offset
            self.edges_used = len(self._pending)
            self._frames.clear()
        released = tuple(
            RWDAlignedEdge(item.received, item.tick_us, item.tick_us / 1e6 - self.offset_s)
            for item in self._pending
        )
        self._pending.clear()
        return released

    def _estimate_offset(self, window_s: float) -> tuple[float, float] | None:
        """The offset and the edge-to-frame distance it rests on, or None.

        Within ``window_s`` every edge with nearby frames votes; with an unbounded window
        each edge uses only its nearest frames, so the distance stays as small as the
        recording allows.
        """

        best: float | None = None
        distance_s = 0.0
        for item in self._pending:
            nearby = [
                (abs(host_s - item.host_s), offset)
                for host_s, offset in self._frames
                if abs(host_s - item.host_s) <= window_s
            ]
            if not nearby:
                continue
            if math.isinf(window_s):
                closest = min(gap for gap, _offset in nearby)
                nearby = [pair for pair in nearby if pair[0] <= closest + 1.0]
            candidate = min(offset for _gap, offset in nearby) - (item.host_s - item.tick_us / 1e6)
            if best is None or candidate > best:
                best = candidate
                distance_s = min(gap for gap, _offset in nearby)
        return None if best is None else (best - self.exposure_s, distance_s)


class RWDBrightnessCheck:
    """QC only: flag a run whose first camera-1 frames look like 410 and 470 swapped.

    It never assigns or changes a wavelength. It applies only when camera 1 images both
    410 and 470 nm and their mean frame brightness is clearly different.
    """

    def __init__(
        self,
        plan: RWDExcitationPlan,
        *,
        history_frames: int = 10,
        separation_sigmas: float = 4.0,
    ) -> None:
        self.plan = plan
        self.history_frames = history_frames
        self.separation_sigmas = separation_sigmas
        self._stats: dict[Wavelength, list[float]] = {}
        self._segment_first: dict[Wavelength, float] = {}
        self._held: list[tuple[Wavelength, float]] = []
        self._segment = 0
        self._checked = True

    @property
    def applies(self) -> bool:
        return {Wavelength.CONTROL_410, Wavelength.GREEN_470} <= set(self.plan.order)

    def start_segment(self, index: int) -> None:
        self._segment = index
        self._segment_first.clear()
        self._held.clear()
        self._checked = index == 0

    def observe(self, wavelength: Wavelength, mean_value: float) -> str | None:
        """Record one camera-1 frame mean; return a message if the new run looks swapped."""

        if not self.applies or wavelength not in (Wavelength.CONTROL_410, Wavelength.GREEN_470):
            return None
        if self._checked:
            self._add(wavelength, mean_value)
            return None
        # Keep a new run's frames out of the history until they have been compared.
        self._segment_first.setdefault(wavelength, mean_value)
        self._held.append((wavelength, mean_value))
        if len(self._segment_first) < 2:
            return None
        self._checked = True
        message = self._compare()
        for held_wavelength, held_value in self._held:
            self._add(held_wavelength, held_value)
        self._held.clear()
        return message

    def _add(self, wavelength: Wavelength, mean_value: float) -> None:
        values = self._stats.setdefault(wavelength, [0.0, 0.0, 0.0])
        values[0] += 1
        delta = mean_value - values[1]
        values[1] += delta / values[0]
        values[2] += delta * (mean_value - values[1])

    def _compare(self) -> str | None:
        low, high = Wavelength.CONTROL_410, Wavelength.GREEN_470
        stats = [self._stats.get(w) for w in (low, high)]
        if any(s is None or s[0] < self.history_frames for s in stats):
            return None
        (n_low, mean_low, m2_low), (n_high, mean_high, m2_high) = stats  # type: ignore[misc]
        sigma = max(math.sqrt(m2_low / (n_low - 1)), math.sqrt(m2_high / (n_high - 1)), 1e-9)
        if abs(mean_low - mean_high) < self.separation_sigmas * sigma:
            return None
        first_low, first_high = self._segment_first[low], self._segment_first[high]
        direct = abs(first_low - mean_low) + abs(first_high - mean_high)
        swapped = abs(first_low - mean_high) + abs(first_high - mean_low)
        if swapped < direct:
            return (
                f"run {self._segment}: the first 410 nm frame (mean {first_low:.1f}) and "
                f"470 nm frame (mean {first_high:.1f}) look swapped against earlier means "
                f"{mean_low:.1f} and {mean_high:.1f}"
            )
        return None
