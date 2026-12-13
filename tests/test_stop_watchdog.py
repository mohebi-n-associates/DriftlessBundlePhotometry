import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from driftless_photometry.gui.stop_watchdog import StopWatchdog


def watchdog(tmp_path: Path) -> StopWatchdog:
    stamp = datetime(2026, 11, 28, 18, 4, 19, tzinfo=UTC)
    return StopWatchdog(tmp_path / "logs", clock=lambda: stamp)


def test_a_stop_that_reaches_saving_leaves_no_file(tmp_path: Path) -> None:
    dog = watchdog(tmp_path)
    path = dog.arm("recording", 30, detail="Recording spool: D:/Data/x.photometry-spool")
    assert path is not None and path.exists() and dog.armed
    assert "Recording spool: D:/Data/x.photometry-spool" in path.read_text(encoding="utf-8")
    assert dog.disarm(keep=False) is None
    assert not path.exists() and not dog.armed


def test_an_overdue_stop_dumps_every_thread_including_a_blocked_one(tmp_path: Path) -> None:
    release = threading.Event()

    def stuck_in_camera_shutdown() -> None:
        release.wait(5)

    thread = threading.Thread(target=stuck_in_camera_shutdown, name="frozen-owner")
    thread.start()
    try:
        dog = watchdog(tmp_path)
        path = dog.arm("recording", 0.2)
        # faulthandler fires from its own native thread; wait for its dump rather than
        # for a fixed time, which a loaded CI runner can outlast.
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if "stuck_in_camera_shutdown" in path.read_text(encoding="utf-8", errors="replace"):
                break
            time.sleep(0.05)
        kept = dog.disarm(keep=True)
    finally:
        release.set()
        thread.join()
    assert kept == path and path.exists()
    text = path.read_text(encoding="utf-8")
    assert "Stop of recording requested" in text
    assert "stuck_in_camera_shutdown" in text  # the blocked thread's stack is named
    assert "watchdog closed" in text


def test_rearming_replaces_the_previous_timer_and_file(tmp_path: Path) -> None:
    times = iter([datetime(2026, 11, 28, 18, 4, s, tzinfo=UTC) for s in range(0, 60, 2)])
    dog = StopWatchdog(tmp_path / "logs", clock=lambda: next(times))
    first = dog.arm("preview", 30)
    second = dog.arm("recording", 30)
    assert first is not None and second is not None and first != second
    assert not first.exists() and second.exists()
    dog.disarm(keep=False)


def test_an_unwritable_log_folder_disables_the_watchdog_without_failing(tmp_path: Path) -> None:
    blocker = tmp_path / "logs"
    blocker.write_text("not a folder", encoding="utf-8")
    dog = StopWatchdog(blocker)
    assert dog.arm("recording", 30) is None
    assert not dog.armed


def test_rearming_within_a_second_never_touches_a_kept_dump(tmp_path: Path) -> None:
    dog = watchdog(tmp_path)  # a frozen clock: every arm happens in the same second
    kept = dog.arm("recording", 30)
    assert dog.disarm(keep=True) == kept
    kept_text = kept.read_text(encoding="utf-8")

    fresh = dog.arm("recording", 30)
    dog.disarm(keep=False)

    assert fresh != kept and not fresh.exists()
    assert kept.read_text(encoding="utf-8") == kept_text  # neither appended to nor deleted


def test_only_the_newest_dumps_are_kept(tmp_path: Path) -> None:
    import os

    from driftless_photometry.gui.stop_watchdog import KEEP_DUMPS

    logs = tmp_path / "logs"
    logs.mkdir()
    for index in range(KEEP_DUMPS + 5):
        old = logs / f"stop-watchdog-20260101-0000{index:02d}.txt"
        old.write_text("old", encoding="utf-8")
        os.utime(old, (1_000_000 + index, 1_000_000 + index))
    (logs / "dbf-errors.log").write_text("kept", encoding="utf-8")

    path = watchdog(tmp_path).arm("recording", 30)

    dumps = sorted(logs.glob("stop-watchdog-*.txt"))
    assert len(dumps) == KEEP_DUMPS and path in dumps
    assert not (logs / "stop-watchdog-20260101-000000.txt").exists()  # the oldest went
    assert (logs / "dbf-errors.log").exists()


def test_saving_watch_names_what_it_waits_for(tmp_path: Path) -> None:
    dog = watchdog(tmp_path)
    path = dog.arm(
        "saving",
        900,
        headline="Saving: Writing partial NWB for fiber-1.",
        waiting_for="saving had made no further progress",
    )
    text = path.read_text(encoding="utf-8")
    assert "Saving: Writing partial NWB for fiber-1." in text
    assert "If saving had made no further progress after 900 s" in text
    dog.disarm(keep=False)
