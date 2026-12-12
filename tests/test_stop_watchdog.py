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
