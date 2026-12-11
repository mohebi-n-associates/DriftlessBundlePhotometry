from pathlib import Path

import pytest

from driftless_photometry.config import SessionConfig, Wavelength, demo_config
from driftless_photometry.hardware.rwd_controller_protocol import (
    RWDExcitationMode,
    RWDFunction,
    RWDInputEdge,
    RWDLed,
)
from driftless_photometry.hardware.rwd_timing import (
    RWDBrightnessCheck,
    RWDCameraFrame,
    RWDContinuityBreak,
    RWDExcitationPlan,
    RWDSegmentTracker,
    RWDSlotAssignment,
    RWDTTLClock,
)

W410, W470, W560 = Wavelength.CONTROL_410, Wavelength.GREEN_470, Wavelength.RED_560


def _config(tmp_path: Path, enabled: tuple[Wavelength, ...] = (W410, W470, W560), **camera):
    payload = demo_config(tmp_path, fiber_count=1, system="rwd").model_dump()
    for channel in payload["channels"]:
        channel["enabled"] = channel["wavelength_nm"] in enabled
    payload["channels"][1]["power_percent"] = 12.5
    payload["camera"].update(camera)
    return SessionConfig.model_validate(payload)


@pytest.mark.parametrize(
    ("enabled", "mode", "cameras"),
    [
        ((W410, W470, W560), RWDExcitationMode.INTERLEAVED_410_470_560, (1, 2)),
        ((W410, W470), RWDExcitationMode.INTERLEAVED_410_470, (1,)),
        ((W470, W560), RWDExcitationMode.INTERLEAVED_470_560, (1, 2)),
        ((W560,), RWDExcitationMode.CONTINUOUS, (2,)),
        ((W410,), RWDExcitationMode.CONTINUOUS, (1,)),
    ],
)
def test_plan_selects_board_mode_cycle_and_cameras(tmp_path: Path, enabled, mode, cameras) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path, enabled))

    assert plan.mode is mode
    assert plan.order == tuple(sorted(enabled))
    assert plan.cameras == cameras
    assert plan.reference_camera == (2 if enabled == (W560,) else 1)


def test_plan_slots_follow_the_board_cycle_per_camera(tmp_path: Path) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path))

    assert [plan.wavelength_for_slot(slot) for slot in range(6)] == [W410, W470, W560] * 2
    assert [plan.camera_for_slot(slot) for slot in range(6)] == [1, 1, 2, 1, 1, 2]
    assert plan.first_slot(1) == 0
    assert plan.first_slot(2) == 2
    assert [plan.next_slot(1, slot) for slot in (0, 1, 3)] == [1, 3, 4]
    assert plan.next_slot(2, 2) == 5
    with pytest.raises(ValueError, match="no enabled LED triggers camera 2"):
        RWDExcitationPlan.from_config(_config(tmp_path, (W410, W470))).first_slot(2)


def test_plan_commands_set_every_led_then_timing_and_mode(tmp_path: Path) -> None:
    plan = RWDExcitationPlan.from_config(
        _config(tmp_path, (W470, W560), requested_fps=25.0, exposure_us=12_340)
    )

    commands = plan.commands()

    functions = [command.function for command in commands]
    assert functions == [RWDFunction.LED_VALUE, RWDFunction.LED_ENABLE] * 3 + [
        RWDFunction.CAMERA_TIMING,
        RWDFunction.EXCITATION_MODE,
    ]
    by_led = {command.data[0]: command.data for command in commands[:6:2]}
    assert by_led[RWDLed.LED_410][2:] == (0).to_bytes(2, "big")
    assert by_led[RWDLed.LED_470][2:] == (1250).to_bytes(2, "big")
    assert by_led[RWDLed.LED_560][2:] == (500).to_bytes(2, "big")
    enables = {command.data[0]: command.data[1] for command in commands[1:6:2]}
    assert enables == {RWDLed.LED_410: 0, RWDLed.LED_470: 1, RWDLed.LED_560: 1}
    assert commands[6].data == (25).to_bytes(2, "big") + (1234).to_bytes(2, "big")
    assert commands[7].data[0] == RWDExcitationMode.INTERLEAVED_470_560


def _frames(plan, slots, *, camera_ns_per_s=1e9, offset_ns=0, host_offset_s=0.013, first_id=7):
    """Synthetic frames for the given slots; returns (camera, frame) in arrival order."""

    period = plan.period_s
    ids: dict[int, int] = {}
    frames = []
    for slot in slots:
        camera = plan.camera_for_slot(slot)
        frame_id = ids.setdefault(camera, first_id)
        ids[camera] = frame_id + 1
        trigger = slot * period
        frames.append(
            RWDCameraFrame(
                camera,
                frame_id,
                offset_ns + round(trigger * camera_ns_per_s),
                trigger + plan.exposure_s + host_offset_s,
            )
        )
    return frames


def test_tracker_assigns_slots_from_each_cameras_first_frame(tmp_path: Path) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path))
    tracker = RWDSegmentTracker(plan, enabled_host_s=0.0)

    results = [tracker.observe(frame) for frame in _frames(plan, range(9))]

    assert results == [RWDSlotAssignment(slot, plan.wavelength_for_slot(slot)) for slot in range(9)]
    assert tracker.start_delay_s == pytest.approx(0.013)


def test_tracker_follows_camera_clock_rate_differences(tmp_path: Path) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path, (W410, W470)))
    tracker = RWDSegmentTracker(plan, enabled_host_s=0.0)

    frames = _frames(plan, range(400), camera_ns_per_s=1e9 * (1 + 80e-6), offset_ns=5_000)
    results = [tracker.observe(frame) for frame in frames]

    assert all(isinstance(result, RWDSlotAssignment) for result in results)
    assert tracker.camera_period_ns(1) == pytest.approx(50e6 * (1 + 80e-6))


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        ("missing", "arrived after a missed exposure"),
        ("id_gap", "frame ID jumped from 9 to 11"),
        ("repeat", "repeated or reordered frame ID 9"),
        ("early", "arrived before its trigger slot"),
        ("jitter", "was off the trigger grid"),
    ],
)
def test_tracker_breaks_the_run_on_any_discontinuity(tmp_path: Path, edit, message) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path, (W410, W470)))
    tracker = RWDSegmentTracker(plan, enabled_host_s=0.0)
    frames = _frames(plan, range(6))
    for frame in frames[:3]:
        assert isinstance(tracker.observe(frame), RWDSlotAssignment)
    nxt = frames[3]
    if edit == "missing":
        nxt = _frames(plan, range(6))[4]
        nxt = RWDCameraFrame(1, 10, nxt.camera_timestamp_ns, nxt.host_received_s)
    elif edit == "id_gap":
        nxt = RWDCameraFrame(1, 11, nxt.camera_timestamp_ns, nxt.host_received_s)
    elif edit == "repeat":
        nxt = RWDCameraFrame(1, 9, nxt.camera_timestamp_ns, nxt.host_received_s)
    elif edit == "early":
        nxt = RWDCameraFrame(1, 10, nxt.camera_timestamp_ns - 40_000_000, nxt.host_received_s)
    else:
        nxt = RWDCameraFrame(1, 10, nxt.camera_timestamp_ns + 15_000_000, nxt.host_received_s)

    result = tracker.observe(nxt)

    assert isinstance(result, RWDContinuityBreak)
    assert not result.fatal
    assert message in result.reason


def test_tracker_rejects_a_camera_that_no_enabled_led_triggers(tmp_path: Path) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path, (W410, W470)))
    tracker = RWDSegmentTracker(plan, enabled_host_s=0.0)

    result = tracker.observe(RWDCameraFrame(2, 0, 0, 0.01))

    assert isinstance(result, RWDContinuityBreak)
    assert "no enabled LED triggers it" in result.reason


def test_tracker_flags_cameras_whose_first_frames_do_not_line_up(tmp_path: Path) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path))
    tracker = RWDSegmentTracker(plan, enabled_host_s=0.0)
    # Camera 2 missed its first trigger: every one of its frames is a cycle late.
    frames = [
        frame
        if frame.camera_index == 1
        else RWDCameraFrame(
            2, frame.frame_id, frame.camera_timestamp_ns, frame.host_received_s + 3 * plan.period_s
        )
        for frame in _frames(plan, range(9))
    ]

    for frame in frames:
        result = tracker.observe(frame)
        if isinstance(result, RWDContinuityBreak):
            break
        assert tracker.phase_pending  # nothing of the run may be released before it
    else:
        pytest.fail("the misaligned camera was not flagged")
    assert "do not line up" in result.reason


def test_tracker_ignores_one_late_first_delivery_when_aligning_cameras(tmp_path: Path) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path))
    tracker = RWDSegmentTracker(plan, enabled_host_s=0.0)
    frames = _frames(plan, range(9))
    # Camera 2's first frame reaches the host 0.7 periods late (USB scatter), the rest
    # on time. Comparing single first arrivals restarted the run for nothing.
    late = frames[2]
    frames[2] = RWDCameraFrame(
        2, late.frame_id, late.camera_timestamp_ns, late.host_received_s + 0.7 * plan.period_s
    )

    results = [tracker.observe(frame) for frame in frames]

    assert all(isinstance(r, RWDSlotAssignment) for r in results)
    assert not tracker.phase_pending


@pytest.mark.parametrize("lost_slots", [1, 2, 3])
def test_first_frame_loss_cannot_establish_a_false_phase(tmp_path: Path, lost_slots: int):
    plan = RWDExcitationPlan.from_config(_config(tmp_path, (W410, W470)))
    tracker = RWDSegmentTracker(plan, enabled_host_s=0.0)
    frames = _frames(plan, range(lost_slots, lost_slots + 8))

    results = [tracker.observe(frame) for frame in frames]

    # The frames are held as unproven, then the run breaks; none is ever confirmed.
    assert all(isinstance(result, RWDSlotAssignment) for result in results[:-1])
    assert tracker.phase_pending
    assert isinstance(results[-1], RWDContinuityBreak)
    assert "too late to establish wavelength phase" in results[-1].reason


def test_a_late_first_delivery_is_proven_by_a_later_frames_camera_timestamp(tmp_path: Path):
    config = _config(tmp_path, (W410, W470), requested_fps=120.0, exposure_us=5000)
    plan = RWDExcitationPlan.from_config(config)
    tracker = RWDSegmentTracker(plan, enabled_host_s=0.0)
    # Every frame's exposure ends 1 ms after the earliest possible time. The host
    # receives the first two 9 ms late and the third 6 ms late; one period is 8.333 ms.
    first, second, third = (
        RWDCameraFrame(f.camera_index, f.frame_id, f.camera_timestamp_ns, f.host_received_s + late)
        for f, late in zip(
            _frames(plan, range(3), host_offset_s=0.001), (0.009, 0.009, 0.006), strict=True
        )
    )

    assert tracker.observe(first) == RWDSlotAssignment(0, W410)
    assert tracker.phase_pending
    assert tracker.observe(second) == RWDSlotAssignment(1, W470)
    assert tracker.phase_pending
    assert tracker.observe(third) == RWDSlotAssignment(2, W410)
    assert not tracker.phase_pending


def test_tracker_fails_when_the_board_period_differs_from_the_command(tmp_path: Path) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path, (W410, W470), requested_fps=30.0))
    tracker = RWDSegmentTracker(plan, enabled_host_s=0.0)
    # Firmware that rounded 30 Hz to a 33 ms period would drift 1 % per trigger.
    frames = _frames(plan, range(40), camera_ns_per_s=1e9 * 0.99)

    results = [tracker.observe(frame) for frame in frames]

    fatal = [result for result in results if isinstance(result, RWDContinuityBreak)]
    assert fatal and fatal[0].fatal
    assert "not the commanded 33.3300 ms" in fatal[0].reason


def _edge(tick_ms: int, line: int = 1, edge: str = "rising") -> RWDInputEdge:
    return RWDInputEdge(line, edge, tick_ms)  # type: ignore[arg-type]


def test_ttl_clock_freezes_one_offset_from_the_earliest_arrivals() -> None:
    clock = RWDTTLClock(exposure_s=0.01, settle_edges=3)
    zero_board_s = 1000.0
    host_minus_board_s = 50.0
    for slot in range(40):
        session_s = slot * 0.05
        latency = 0.01 + 0.003 + (0.002 if slot % 3 else 0.0)
        clock.observe_frame(zero_board_s + session_s + host_minus_board_s + latency, session_s)
    for board_s, latency in ((1000.300, 0.006), (1000.900, 0.002), (1001.200, 0.009)):
        clock.add_edge(_edge(round(board_s * 1000)), board_s + host_minus_board_s + latency)
        if board_s < 1001.2:
            assert clock.release(board_s + host_minus_board_s + latency) == ()

    released = clock.release(1051.3)

    assert clock.offset_s == pytest.approx(zero_board_s + 0.003 - 0.002)
    assert [edge.session_s for edge in released] == pytest.approx([0.299, 0.899, 1.199])
    assert [edge.tick_us for edge in released] == [1_000_300_000, 1_000_900_000, 1_001_200_000]
    clock.add_edge(_edge(1_001_500), 1051.6)
    assert [edge.session_s for edge in clock.release(1051.6)] == pytest.approx([1.499])


def test_ttl_clock_releases_after_its_settle_time_or_at_the_end() -> None:
    clock = RWDTTLClock(exposure_s=0.01, settle_edges=10, settle_s=5.0)
    clock.observe_frame(10.02, 0.0)
    clock.add_edge(_edge(100), 10.05)
    assert clock.release(14.0) == ()
    assert len(clock.release(15.1)) == 1

    unanchored = RWDTTLClock(exposure_s=0.01)
    unanchored.add_edge(_edge(100), 10.05)
    assert unanchored.release(10.1, final=False) == ()
    with pytest.raises(
        ValueError, match="1 TTL edge\\(s\\) arrived but no camera frame can anchor them"
    ):
        unanchored.release(10.1, final=True)


def test_ttl_clock_anchors_edges_far_from_any_frame_on_the_nearest_frames() -> None:
    # Edges in the middle of a long dark window: no frame within the 2 s window.
    clock = RWDTTLClock(exposure_s=0.01, settle_edges=2)
    host_minus_board_s = 50.0
    for slot in range(20):  # lit 0-1 s
        clock.observe_frame(1000.0 + slot * 0.05 + host_minus_board_s + 0.012, slot * 0.05)
    clock.add_edge(_edge(1_005_000), 1005.0 + host_minus_board_s + 0.002)
    clock.add_edge(_edge(1_005_100), 1005.1 + host_minus_board_s + 0.002)
    # Waits: a frame after the edges may still come and none so far is after them.
    assert clock.release(1056.0) == ()
    for slot in range(180, 200):  # relit 9-10 s
        clock.observe_frame(1000.0 + slot * 0.05 + host_minus_board_s + 0.012, slot * 0.05)

    released = clock.release(1060.0)

    assert [edge.session_s for edge in released] == pytest.approx([5.0, 5.1], abs=0.005)
    assert clock.anchor_distance_s == pytest.approx(3.91, abs=0.01)


def test_ttl_clock_places_dark_edges_at_the_end_of_a_recording() -> None:
    clock = RWDTTLClock(exposure_s=0.01)
    clock.observe_frame(10.012, 0.0)
    clock.add_edge(_edge(4_000), 14.002)  # board ms; host 10 s ahead of the board
    assert clock.release(15.0) == ()
    released = clock.release(15.0, final=True)
    assert [edge.session_s for edge in released] == pytest.approx([4.0], abs=0.005)


def test_ttl_clock_unwraps_board_ticks_and_places_late_edges_by_their_tick() -> None:
    clock = RWDTTLClock(exposure_s=0.01)
    clock.add_edge(_edge((1 << 32) - 2), 1.0)
    clock.add_edge(_edge(3), 1.005)
    clock.observe_frame(1.0, 0.0)
    released = clock.release(2.0, final=True)
    assert released[1].tick_us - released[0].tick_us == 5_000

    # An edge older than one already received no longer stops the recording.
    assert clock.add_edge(_edge(1, edge="falling"), 2.0) is True
    assert clock.late_edges == 1
    (late,) = clock.release(2.1)
    assert late.tick_us == ((1 << 32) + 1) * 1000


def test_ttl_clock_drops_exact_repeats_and_orders_out_of_order_edges() -> None:
    clock = RWDTTLClock(exposure_s=0.01, settle_edges=3)
    clock.observe_frame(10.012, 0.0)
    assert clock.add_edge(_edge(100), 10.1)
    assert clock.add_edge(_edge(200, edge="falling"), 10.2)
    # The board's late retransmission of the first edge, and a corrupted-then-resent
    # edge that arrives after a later one.
    assert clock.add_edge(_edge(100), 11.5) is False
    assert clock.add_edge(_edge(150, line=2), 11.6) is True

    released = clock.release(11.7)

    assert [edge.tick_us for edge in released] == [100_000, 150_000, 200_000]
    assert (clock.duplicate_edges, clock.late_edges) == (1, 1)


def test_brightness_check_flags_a_run_that_starts_swapped(tmp_path: Path) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path))
    check = RWDBrightnessCheck(plan)
    check.start_segment(0)
    for index in range(12):
        assert check.observe(W410, 500.0 + index % 2) is None
        assert check.observe(W470, 900.0 + index % 2) is None

    check.start_segment(1)
    assert check.observe(W410, 901.0) is None
    message = check.observe(W470, 500.0)
    assert message is not None and "look swapped" in message

    check.start_segment(2)
    assert check.observe(W410, 500.5) is None
    assert check.observe(W470, 900.5) is None


def test_brightness_check_stays_quiet_when_it_cannot_tell(tmp_path: Path) -> None:
    single = RWDBrightnessCheck(RWDExcitationPlan.from_config(_config(tmp_path, (W470, W560))))
    assert not single.applies

    plan = RWDExcitationPlan.from_config(_config(tmp_path))
    check = RWDBrightnessCheck(plan)
    for index in range(12):
        check.observe(W410, 700.0 + 20 * (index % 2))
        check.observe(W470, 705.0 + 20 * (index % 2))
    check.start_segment(1)
    check.observe(W410, 725.0)
    assert check.observe(W470, 700.0) is None


@pytest.mark.parametrize(
    ("fps", "period_ms"),
    [(10, 100.0), (15, 66.66), (20, 50.0), (30, 33.33), (100, 10.0), (120, 8.333)],
)
def test_plan_uses_the_boards_measured_trigger_period(tmp_path: Path, fps, period_ms) -> None:
    plan = RWDExcitationPlan.from_config(
        _config(tmp_path, (W470,), requested_fps=float(fps), exposure_us=1000)
    )

    assert plan.period_s == pytest.approx(period_ms / 1000, abs=1e-12)


def test_tracker_accepts_crystal_offsets_but_not_a_wrong_period_model(tmp_path: Path) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path, (W410, W470), requested_fps=30.0))
    crystal = RWDSegmentTracker(plan, enabled_host_s=0.0)
    frames = _frames(plan, range(60), camera_ns_per_s=1e9 * (1 - 24e-6))
    assert all(isinstance(crystal.observe(frame), RWDSlotAssignment) for frame in frames)

    wrong = RWDSegmentTracker(plan, enabled_host_s=0.0)
    # Timing at exactly 1/30 s would be 1000 ppm off the board's 33.330 ms.
    frames = _frames(plan, range(60), camera_ns_per_s=1e9 * (1 + 1e-3))
    results = [wrong.observe(frame) for frame in frames]
    assert any(isinstance(result, RWDContinuityBreak) and result.fatal for result in results)


@pytest.mark.parametrize(
    ("enabled", "camera", "needed"),
    [
        ((W410, W470), 1, True),  # even 410/470 alternation: only arrival time tells
        ((W410, W470, W560), 1, False),  # steps 1, 2, 1, 2 reveal a shifted start
        ((W410, W470, W560), 2, False),  # one wavelength per camera
        ((W470, W560), 1, False),
        ((W470,), 1, False),
    ],
)
def test_arrival_bound_applies_only_where_timing_cannot_reveal_a_missed_trigger(
    tmp_path: Path, enabled, camera: int, needed: bool
) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path, enabled))

    assert plan.first_frame_phase_needs_arrival_bound(camera) is needed


def test_three_led_late_first_frame_is_accepted_and_a_missed_trigger_still_caught(
    tmp_path: Path,
) -> None:
    plan = RWDExcitationPlan.from_config(_config(tmp_path))
    frames = _frames(plan, range(8))
    late = RWDCameraFrame(1, frames[0].frame_id, frames[0].camera_timestamp_ns, 0.5)
    tracker = RWDSegmentTracker(plan, enabled_host_s=0.0)
    assert isinstance(tracker.observe(late), RWDSlotAssignment)

    # Camera 1 missed slot 0: its first frame is really slot 1, its second slot 3.
    shifted = RWDSegmentTracker(plan, enabled_host_s=0.0)
    first = RWDCameraFrame(1, 0, frames[1].camera_timestamp_ns, 0.5)
    second = RWDCameraFrame(1, 1, frames[3].camera_timestamp_ns, 0.6)
    assert isinstance(shifted.observe(first), RWDSlotAssignment)
    result = shifted.observe(second)
    assert isinstance(result, RWDContinuityBreak)
    assert "missed exposure" in result.reason
