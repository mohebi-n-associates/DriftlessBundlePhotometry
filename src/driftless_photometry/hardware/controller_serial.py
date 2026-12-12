"""Single-owner serial transport for the versioned timing-controller protocol."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from contextlib import suppress
from typing import Protocol

from driftless_photometry.faults import AcquisitionFault, AcquisitionFaultCode

from .controller_protocol import (
    PROTOCOL_VERSION,
    ControllerMessage,
    MalformedControllerLine,
    MessageStreamDecoder,
    MessageType,
    ProtocolError,
    encode_message,
)


def _link_fault(action: str, error: OSError) -> AcquisitionFault:
    return AcquisitionFault(
        AcquisitionFaultCode.CONTROLLER_DISCONNECT,
        f"timing controller serial port: {action}: {error}",
    )


class SerialLike(Protocol):
    is_open: bool
    in_waiting: int

    def write(self, data: bytes) -> int: ...

    def read(self, size: int = 1) -> bytes: ...

    def flush(self) -> None: ...

    def close(self) -> None: ...


SerialFactory = Callable[..., SerialLike]


class SerialControllerTransport:
    """Own one serial port and send STOP before every close.

    One lock covers writing, reading, and closing, so a ``close`` from another thread
    (the GUI's, say) cannot pull the port from under a read. Serial-port errors come out
    as ``AcquisitionFault(CONTROLLER_DISCONNECT)`` rather than raw ``OSError``.
    """

    def __init__(
        self,
        port: str,
        *,
        baudrate: int = 1_000_000,
        timeout_s: float = 0.1,
        serial_factory: SerialFactory | None = None,
        heartbeat_interval_s: float = 0.5,
        watchdog_timeout_s: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not port:
            raise ValueError("serial port must not be empty")
        if baudrate <= 0 or timeout_s <= 0:
            raise ValueError("baudrate and timeout must be positive")
        if not 0 < heartbeat_interval_s < watchdog_timeout_s:
            raise ValueError("the heartbeat interval must be shorter than the watchdog timeout")
        self._port_name = port
        self._baudrate = baudrate
        self._timeout_s = timeout_s
        self._serial_factory = serial_factory
        self._serial: SerialLike | None = None
        self._decoder = MessageStreamDecoder()
        self._next_sequence = 0
        self._lock = threading.RLock()
        self._heartbeat_interval_s = heartbeat_interval_s
        self._watchdog_timeout_s = watchdog_timeout_s
        self._clock = clock
        self._sleep = sleep
        self._pending: list[ControllerMessage | MalformedControllerLine] = []
        self._last_sent_s = 0.0
        self._last_received_s = 0.0
        self.firmware: str | None = None

    @property
    def is_open(self) -> bool:
        return self._serial is not None and self._serial.is_open

    def open(self) -> None:
        if self.is_open:
            raise RuntimeError("controller serial transport is already open")
        factory = self._serial_factory
        if factory is None:
            from serial import Serial

            factory = Serial
        self._serial = factory(
            port=self._port_name,
            baudrate=self._baudrate,
            timeout=self._timeout_s,
            write_timeout=self._timeout_s,
        )
        try:
            self.send(
                MessageType.HELLO,
                {"host": "driftless-bundle-photometry", "protocol_version": PROTOCOL_VERSION},
            )
            self._last_received_s = self._clock()  # the watchdog runs from the open
        except BaseException:
            # Release the port: left open, Windows keeps the COM port busy until exit.
            port, self._serial = self._serial, None
            with suppress(Exception):
                port.close()
            raise

    def send(self, message_type: MessageType, payload: dict[str, object]) -> int:
        with self._lock:
            serial_port = self._require_open()
            sequence = self._next_sequence
            encoded = encode_message(ControllerMessage(message_type, sequence, payload))
            try:
                written = serial_port.write(encoded)
                if written != len(encoded):
                    raise OSError(
                        f"short controller serial write: {written} of {len(encoded)} bytes"
                    )
                serial_port.flush()
            except OSError as error:
                raise _link_fault(f"could not send {message_type.value}", error) from error
            self._next_sequence += 1
            self._last_sent_s = self._clock()
            return sequence

    def read_available(self) -> tuple[ControllerMessage | MalformedControllerLine, ...]:
        """Every complete line received so far, in order, including malformed ones."""

        with self._lock:
            serial_port = self._require_open()
            try:
                waiting = serial_port.in_waiting
                # Feed even with nothing new: buffered lines must still be delivered.
                data = serial_port.read(waiting) if waiting > 0 else b""
            except OSError as error:
                raise _link_fault("could not read", error) from error
            received = self._decoder.feed(data)
            if received:
                self._last_received_s = self._clock()
            pending, self._pending = self._pending, []
            return (*pending, *received)

    def handshake(self, timeout_s: float = 2.0) -> dict[str, object]:
        """Wait for the controller's READY to the HELLO sent on open; return its payload.

        READY must name this host's protocol version and the firmware identity.
        """

        ready = self._wait_for(
            lambda m: m.message_type is MessageType.READY,
            timeout_s,
            "answer HELLO with READY",
        )
        version = ready.payload.get("protocol_version")
        firmware = ready.payload.get("firmware")
        if version != PROTOCOL_VERSION or not firmware:
            raise ProtocolError(
                f"controller READY must name protocol version {PROTOCOL_VERSION} and its "
                f"firmware; got {ready.payload}"
            )
        self.firmware = str(firmware)
        return dict(ready.payload)

    def configure(self, payload: dict[str, object], timeout_s: float = 2.0) -> int:
        """Send CONFIG and wait for the ACK that names its sequence; return the sequence."""

        sequence = self.send(MessageType.CONFIG, payload)
        self._wait_for(
            lambda m: (
                m.message_type is MessageType.ACK and m.payload.get("config_sequence") == sequence
            ),
            timeout_s,
            f"acknowledge configuration {sequence}",
        )
        return sequence

    def service(self) -> tuple[ControllerMessage | MalformedControllerLine, ...]:
        """Read what arrived, send a heartbeat when due, and enforce the watchdog.

        Call regularly from the owning thread. A controller silent for longer than the
        watchdog timeout raises ``AcquisitionFault(CONTROLLER_DISCONNECT)``: the
        firmware must then have turned its LEDs off on its own watchdog.
        """

        received = self.read_available()
        now = self._clock()
        if now - self._last_received_s > self._watchdog_timeout_s:
            raise AcquisitionFault(
                AcquisitionFaultCode.CONTROLLER_DISCONNECT,
                f"the timing controller sent nothing for {now - self._last_received_s:.1f} s "
                f"(watchdog {self._watchdog_timeout_s:g} s)",
            )
        if now - self._last_sent_s >= self._heartbeat_interval_s:
            self.send(MessageType.HEARTBEAT, {})
        return received

    def _wait_for(self, matches, timeout_s: float, what: str) -> ControllerMessage:
        deadline = self._clock() + timeout_s
        kept: list[ControllerMessage | MalformedControllerLine] = []
        try:
            while True:
                batch = self.read_available()
                for index, item in enumerate(batch):
                    if isinstance(item, ControllerMessage) and matches(item):
                        kept.extend(batch[index + 1 :])  # what came after it is kept too
                        return item
                    kept.append(item)
                if self._clock() >= deadline:
                    raise ProtocolError(f"the controller did not {what} within {timeout_s:g} s")
                self._sleep(0.005)
        finally:
            # Everything else stays for the next read, in order.
            self._pending = kept + self._pending

    def close(self) -> None:
        """Send STOP, then release the port, even if STOP could not be sent.

        A STOP that could not be sent is reported after the port is released, as a
        controller-disconnect fault: the LEDs then rely on the firmware's own watchdog,
        and the operator must be told.
        """

        with self._lock:
            serial_port = self._serial
            if serial_port is None:
                return
            failure: Exception | None = None
            try:
                if serial_port.is_open:
                    try:
                        self.send(MessageType.STOP, {"reason": "host_transport_close"})
                    except (AcquisitionFault, RuntimeError) as error:
                        failure = error
            finally:
                with suppress(OSError):
                    serial_port.close()
                self._serial = None
                self._decoder = MessageStreamDecoder()
            if failure is not None:
                raise AcquisitionFault(
                    AcquisitionFaultCode.CONTROLLER_DISCONNECT,
                    f"STOP could not be sent to the timing controller before closing "
                    f"({failure}); its LEDs are off only if its watchdog turned them off",
                ) from failure

    def _require_open(self) -> SerialLike:
        if not self.is_open or self._serial is None:
            raise RuntimeError("controller serial transport is not open")
        return self._serial

    def __enter__(self) -> SerialControllerTransport:
        self.open()
        return self

    def __exit__(self, exc_type: object, exc: BaseException | None, _tb: object) -> None:
        try:
            self.close()
        except AcquisitionFault as error:
            if exc is None:
                raise
            exc.add_note(str(error))  # keep the original error; report the unsent STOP
