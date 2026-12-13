"""Qt worker that owns a headless acquisition engine."""

from __future__ import annotations

import inspect
import threading
import traceback
from collections.abc import Callable, Iterable
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, QThread, Signal, SignalInstance, Slot

from driftless_photometry.acquisition import (
    AcquisitionCancelled,
    AcquisitionEngine,
    AcquisitionProgress,
    LiveFrame,
    preview_duration_s,
    run_live_view,
    run_preview,
)
from driftless_photometry.config import RWDSourceConfig, SessionConfig
from driftless_photometry.hardware import RigSource, RWDRig, SimulatedRig
from driftless_photometry.hardware.rwd_devices import RWDDeviceReport
from driftless_photometry.state import AcquisitionState

from .display_mailbox import DisplayMailbox

RigFactory = Callable[[SessionConfig], RigSource]
DeviceChecker = Callable[[SessionConfig], RWDDeviceReport]


def default_rig_factory(config: SessionConfig) -> RigSource:
    """RWD settings drive the RWD hardware; Custom settings run the simulator."""

    if isinstance(config.source, RWDSourceConfig):
        return RWDRig(config)
    return SimulatedRig(config, realtime=True)


def hand_back_to_gui_thread(worker: QObject) -> None:
    """Move a finished worker back to the GUI thread before its ``run`` returns.

    Workers are owned by Python and run in their own QThread. Releasing one from the GUI
    thread while Qt also ran its ``deleteLater`` in the worker thread deleted it twice
    and crashed DBF. Returned to the GUI thread, a worker has one owner thread, and the
    window simply drops its reference once the thread has finished.
    """

    app = QCoreApplication.instance()
    if app is not None and worker.thread() is not app.thread():
        worker.moveToThread(app.thread())


def start_worker_thread(
    parent: QObject,
    worker: ThreadWorker,
    *,
    results: Iterable[tuple[SignalInstance, Callable[..., object]]],
    ends: Iterable[SignalInstance],
    finished: Callable[[], object],
) -> QThread:
    """Give ``worker`` its own QThread, wired the one way every DBF worker is wired.

    Each ``results`` signal is connected to its handler before any ``ends`` signal is
    connected to ``thread.quit``, so the GUI thread handles a worker's result before it
    learns that the thread has finished. ``finished`` runs on the GUI thread once the
    thread has stopped, and the thread then deletes itself. The thread is returned
    unstarted: the caller records it as its running operation, then starts it.
    """

    thread = QThread(parent)
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    for signal, handler in results:
        signal.connect(handler)
    for signal in ends:
        signal.connect(thread.quit)
    thread.finished.connect(finished)
    thread.finished.connect(thread.deleteLater)
    return thread


class ThreadWorker(QObject):
    """A worker that runs once in its own QThread and then returns to the GUI thread.

    Subclasses do their work in ``_work`` and report every outcome through signals;
    ``_work`` must not raise.
    """

    @Slot()
    def run(self) -> None:
        try:
            self._work()
        finally:
            hand_back_to_gui_thread(self)

    def _work(self) -> None:
        raise NotImplementedError


class AcquisitionWorker(ThreadWorker):
    progress = Signal(object)
    finalization_progress = Signal(object)
    state_changed = Signal(str)
    completed = Signal(object)
    failed = Signal(str)
    cancelled = Signal(str)

    def __init__(
        self,
        config: SessionConfig,
        duration_s: float,
        rig_factory: RigFactory = default_rig_factory,
        preparation_events: tuple[tuple[str, str], ...] = (),
    ) -> None:
        super().__init__()
        self._config = config
        self._duration_s = duration_s
        self._preparation_events = preparation_events
        self._engine = AcquisitionEngine()
        self._rig_factory = rig_factory
        self.display_mailbox = DisplayMailbox(config)

    def _work(self) -> None:
        try:
            result = self._engine.run(
                self._config,
                self._rig_factory(self._config),
                duration_s=self._duration_s,
                on_progress=self._emit_progress,
                on_state=self._emit_state,
                on_finalization=self.finalization_progress.emit,
                preparation_events=self._preparation_events,
            )
        except AcquisitionCancelled as cancelled:
            self.cancelled.emit(str(cancelled))
        except BaseException:
            self.failed.emit(traceback.format_exc())
        else:
            self.completed.emit(result)

    def request_stop(self) -> None:
        """Thread-safe stop request; callable directly from the GUI thread."""

        self._engine.stop()

    @property
    def recovery_path(self) -> Path | None:
        return self._engine.recovery_path

    def mark_event(self, name: str, source: str) -> None:
        """Thread-safe operator event mark, timed now."""

        self._engine.mark_event(name, source)

    def add_note(self, text: str, fiber_ids: tuple[str, ...]) -> None:
        """Thread-safe timestamped operator note for the given ROIs, timed now."""

        self._engine.add_note(text, fiber_ids)

    def trigger_output(self, port: int) -> None:
        """Thread-safe manual start of a TTL output program."""

        self._engine.trigger_output(port)

    def log_signal_warning(self, timestamp_s: float, fiber_id: str, detail: str) -> None:
        """Thread-safe: log a live signal-check warning in the recording."""

        self._engine.log_signal_warning(timestamp_s, fiber_id, detail)

    def log_snr(self, timestamp_s: float, fiber_id: str, detail: str) -> None:
        """Thread-safe: log one ROI's live SNR in the recording."""

        self._engine.log_system_event(timestamp_s, "roi_snr", f"{fiber_id}: {detail}")

    def _emit_progress(self, progress: AcquisitionProgress) -> None:
        if self.display_mailbox.publish(progress):
            self.progress.emit(None)

    def _emit_state(self, state: AcquisitionState) -> None:
        self.state_changed.emit(state.value)


class _WorkerOwnedSource:
    """A rig built on the worker's own thread, with requests that may arrive first.

    The recording worker always built its rig in ``_work``; preview and live view built
    theirs on the GUI thread (audit G-L4). The rig now belongs to the thread that drives
    it. LED-power and gain requests made before it exists are kept and applied once it
    does; a stop requested before it exists stops it as soon as it is built.
    """

    def __init__(self, config: SessionConfig, rig_factory: RigFactory) -> None:
        self._config = config
        self._factory = rig_factory
        self._lock = threading.Lock()
        self._source: RigSource | None = None
        self._pending: list[tuple[str, tuple[object, ...]]] = []
        self._stopped = False

    def build(self) -> RigSource:
        """Build the rig; call from the worker thread."""

        source = self._factory(self._config)
        with self._lock:
            self._source = source
            pending, self._pending = self._pending, []
            stopped = self._stopped
        for name, args in pending:
            self._call(source, name, args)
        if stopped:
            source.stop()
        return source

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            source = self._source
        if source is not None:
            source.stop()

    def request(self, name: str, *args: object) -> None:
        with self._lock:
            source = self._source
            if source is None:
                self._pending.append((name, args))
                return
        self._call(source, name, args)

    @staticmethod
    def _call(source: RigSource, name: str, args: tuple[object, ...]) -> None:
        method = getattr(source, name, None)
        if method is not None:
            method(*args)


class _StreamingWorker(ThreadWorker):
    """A preview or live view: it owns its rig, and takes stop and LED-power requests."""

    def __init__(self, config: SessionConfig, rig_factory: RigFactory) -> None:
        super().__init__()
        self._config = config
        self.display_mailbox = DisplayMailbox(config)
        self._source = _WorkerOwnedSource(config, rig_factory)
        self._stop_requested = threading.Event()

    def request_stop(self) -> None:
        """Thread-safe stop request."""

        self._stop_requested.set()
        self._source.stop()

    def request_led_power(self, wavelength, percent: float) -> None:
        self._source.request("request_led_power", wavelength, percent)


class PreviewWorker(_StreamingWorker):
    """Run the non-recording acquisition preflight off the GUI thread."""

    progress = Signal(object)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        config: SessionConfig,
        rig_factory: RigFactory = default_rig_factory,
        *,
        duration_s: float | None = None,
        allow_power_changes: bool = False,
    ) -> None:
        super().__init__(config, rig_factory)
        self.duration_s = preview_duration_s(config) if duration_s is None else duration_s
        self._allow_power_changes = allow_power_changes

    def _work(self) -> None:
        try:
            result = run_preview(
                self._config,
                self._source.build(),
                duration_s=self.duration_s,
                on_progress=self._emit_progress,
                allow_power_changes=self._allow_power_changes,
                stop_requested=self._stop_requested,
            )
        except BaseException:
            self.failed.emit(traceback.format_exc())
        else:
            self.completed.emit(result)

    def _emit_progress(self, progress: AcquisitionProgress) -> None:
        if self.display_mailbox.publish(progress):
            self.progress.emit(None)


class LiveViewWorker(_StreamingWorker):
    """Stream camera frames for focusing and ROI placement; records nothing."""

    frame = Signal(object)
    completed = Signal(int)
    failed = Signal(str)

    def __init__(
        self,
        config: SessionConfig,
        rig_factory: RigFactory = default_rig_factory,
        duration_s: float | None = None,
    ) -> None:
        super().__init__(config, rig_factory)
        self._duration_s = duration_s

    def _work(self) -> None:
        try:
            limit = {} if self._duration_s is None else {"duration_s": self._duration_s}
            count = run_live_view(
                self._config,
                self._source.build(),
                on_frame=self._emit_frame,
                stop_requested=self._stop_requested,
                **limit,
            )
        except BaseException:
            self.failed.emit(traceback.format_exc())
        else:
            self.completed.emit(count)

    def _emit_frame(self, frame: LiveFrame) -> None:
        if self.display_mailbox.publish(frame):
            self.frame.emit(None)

    def request_gain(self, gain_db: float, camera: int | None = None) -> None:
        """Change a camera's gain (or both) while streaming, if the source supports it."""

        self._source.request("request_gain", gain_db, camera)


class DeviceCheckWorker(ThreadWorker):
    """Check the RWD controller and cameras off the GUI thread; no LED is switched on."""

    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, config: SessionConfig, checker: DeviceChecker) -> None:
        super().__init__()
        self._config = config
        self._checker = checker

    def _work(self) -> None:
        try:
            report = self._checker(self._config)
        except BaseException:
            self.failed.emit(traceback.format_exc())
        else:
            self.finished.emit(report)


class BoardTaskWorker(ThreadWorker):
    """Run one short controller task off the GUI thread, such as an output test."""

    finished = Signal(object)
    failed = Signal(str)
    cancelled = Signal(str)

    def __init__(self, task: Callable[[], object]) -> None:
        super().__init__()
        self._task = task
        self._stop = threading.Event()

    def request_stop(self) -> None:
        self._stop.set()

    def call(self, function: Callable[..., object], *args: object) -> object:
        """Pass cancellation to hardware tasks that support it (test doubles may not)."""
        kwargs = (
            {"cancelled": self._stop.is_set}
            if "cancelled" in inspect.signature(function).parameters
            else {}
        )
        if self._stop.is_set():
            raise InterruptedError("Task stopped before it started")
        return function(*args, **kwargs)

    def _work(self) -> None:
        try:
            result = self._task()
        except InterruptedError as error:
            self.cancelled.emit(str(error))
        except BaseException:
            self.failed.emit(traceback.format_exc())
        else:
            self.finished.emit(result)
