"""Every GUI worker runs through one thread helper; its ordering is the contract."""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QObject, QThread, Signal

from driftless_photometry.gui.worker import BoardTaskWorker, ThreadWorker, start_worker_thread


class _Recorder(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, object]] = []
        self.threads: list[QThread] = []

    def result(self, value: object) -> None:
        self.calls.append(("result", value))

    def failure(self, text: str) -> None:
        self.calls.append(("failed", text.strip().splitlines()[-1]))

    def finished(self) -> None:
        self.calls.append(("finished", None))
        self.threads.append(QThread.currentThread())


def _run(qtbot, task) -> tuple[_Recorder, BoardTaskWorker, QThread]:
    recorder = _Recorder()
    worker = BoardTaskWorker(task)
    thread = start_worker_thread(
        recorder,
        worker,
        results=((worker.finished, recorder.result), (worker.failed, recorder.failure)),
        ends=(worker.finished, worker.failed),
        finished=recorder.finished,
    )
    assert not thread.isRunning(), "the caller starts the thread after recording it"
    thread.start()
    qtbot.waitUntil(lambda: any(kind == "finished" for kind, _ in recorder.calls), timeout=5000)
    return recorder, worker, thread


def test_result_is_handled_before_the_thread_reports_finished(qtbot) -> None:
    recorder, worker, _thread = _run(qtbot, lambda: 42)

    assert recorder.calls == [("result", 42), ("finished", None)]
    # The finished handler runs on the GUI thread, and the worker has been handed back.
    app_thread = QCoreApplication.instance().thread()
    assert recorder.threads == [app_thread]
    assert worker.thread() is app_thread


def test_failure_is_handled_before_the_thread_reports_finished(qtbot) -> None:
    def fail() -> None:
        raise RuntimeError("controller unplugged")

    recorder, _worker, _thread = _run(qtbot, fail)

    assert recorder.calls == [
        ("failed", "RuntimeError: controller unplugged"),
        ("finished", None),
    ]


def test_every_gui_worker_shares_the_thread_worker_run() -> None:
    from driftless_photometry.gui import worker as module

    workers = [
        module.AcquisitionWorker,
        module.PreviewWorker,
        module.LiveViewWorker,
        module.DeviceCheckWorker,
        module.BoardTaskWorker,
    ]
    for cls in workers:
        assert issubclass(cls, ThreadWorker)
        assert "run" not in vars(cls), f"{cls.__name__} must not redefine run"


class _Silent(ThreadWorker):
    done = Signal()

    def _work(self) -> None:
        self.done.emit()


def test_a_thread_worker_with_no_result_still_ends(qtbot) -> None:
    recorder = _Recorder()
    worker = _Silent()
    thread = start_worker_thread(
        recorder, worker, results=(), ends=(worker.done,), finished=recorder.finished
    )
    thread.start()
    qtbot.waitUntil(lambda: recorder.calls == [("finished", None)], timeout=5000)
