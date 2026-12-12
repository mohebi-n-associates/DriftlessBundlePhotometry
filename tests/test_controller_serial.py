from collections.abc import Callable

from driftless_photometry.faults import AcquisitionFault, AcquisitionFaultCode
from driftless_photometry.hardware import (
    ControllerMessage,
    MessageType,
    SerialControllerTransport,
    decode_message,
    encode_message,
)


class _FakeSerial:
    def __init__(self, incoming: bytes = b"") -> None:
        self.is_open = True
        self.incoming = bytearray(incoming)
        self.writes: list[bytes] = []
        self.flush_count = 0

    @property
    def in_waiting(self) -> int:
        return len(self.incoming)

    def write(self, data: bytes) -> int:
        self.writes.append(data)
        return len(data)

    def read(self, size: int = 1) -> bytes:
        result = bytes(self.incoming[:size])
        del self.incoming[:size]
        return result

    def flush(self) -> None:
        self.flush_count += 1

    def close(self) -> None:
        self.is_open = False


def _factory(fake: _FakeSerial) -> Callable[..., _FakeSerial]:
    def make_serial(**kwargs) -> _FakeSerial:
        assert kwargs == {
            "port": "COM7",
            "baudrate": 1_000_000,
            "timeout": 0.1,
            "write_timeout": 0.1,
        }
        return fake

    return make_serial


def test_transport_hello_read_and_safe_close() -> None:
    ready = ControllerMessage(MessageType.READY, 10, {"firmware": "test"})
    fake = _FakeSerial(encode_message(ready))
    transport = SerialControllerTransport("COM7", serial_factory=_factory(fake))

    transport.open()
    assert decode_message(fake.writes[0]).message_type is MessageType.HELLO
    assert transport.read_available() == (ready,)
    assert transport.send(MessageType.CONFIG, {"fps": 30}) == 1
    transport.close()

    assert decode_message(fake.writes[1]).message_type is MessageType.CONFIG
    assert decode_message(fake.writes[2]).message_type is MessageType.STOP
    assert fake.is_open is False
    assert transport.is_open is False


def test_transport_context_closes_after_error() -> None:
    fake = _FakeSerial()
    try:
        with SerialControllerTransport("COM7", serial_factory=_factory(fake)) as transport:
            assert transport.read_available() == ()
            raise ValueError("application failure")
    except ValueError:
        pass
    assert decode_message(fake.writes[-1]).message_type is MessageType.STOP
    assert fake.is_open is False


def test_transport_delivers_a_damaged_line_and_its_neighbours() -> None:
    from driftless_photometry.hardware import MalformedControllerLine

    stop = ControllerMessage(MessageType.STOP, 12, {})
    damaged = bytearray(encode_message(ControllerMessage(MessageType.EXPOSURE, 11, {})))
    damaged[12] ^= 1
    fake = _FakeSerial(bytes(damaged) + encode_message(stop))
    transport = SerialControllerTransport("COM7", serial_factory=_factory(fake))
    transport.open()

    results = transport.read_available()

    assert isinstance(results[0], MalformedControllerLine)
    assert results[1] == stop  # before 0.4.38 the final STOP report could be stranded
    assert transport.read_available() == ()


def test_a_failed_hello_releases_the_port() -> None:
    import pytest

    class ShortWrites(_FakeSerial):
        def write(self, data: bytes) -> int:
            return len(data) - 1

    fake = ShortWrites()
    transport = SerialControllerTransport("COM7", serial_factory=_factory(fake))

    with pytest.raises(AcquisitionFault, match="short controller serial write"):
        transport.open()

    assert not fake.is_open and not transport.is_open  # held the COM port before 0.4.39


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_handshake_and_configuration_wait_for_the_controllers_answers() -> None:
    import pytest

    from driftless_photometry.hardware import ProtocolError

    ready = ControllerMessage(MessageType.READY, 0, {"protocol_version": 1, "firmware": "fw 1.0"})
    early_ttl = ControllerMessage(MessageType.TTL, 1, {"line": 1})
    ack = ControllerMessage(MessageType.ACK, 2, {"config_sequence": 1})
    fake = _FakeSerial(encode_message(ready) + encode_message(early_ttl) + encode_message(ack))
    transport = SerialControllerTransport(
        "COM7", serial_factory=_factory(fake), sleep=lambda _s: None
    )
    transport.open()

    assert transport.handshake()["firmware"] == "fw 1.0"
    assert transport.configure({"fps": 30}) == 1  # HELLO was 0
    assert transport.read_available() == (early_ttl,)  # kept, not swallowed

    silent = _FakeSerial()
    clock = _Clock()

    def tick(seconds: float) -> None:
        clock.now += seconds

    quiet = SerialControllerTransport(
        "COM7", serial_factory=_factory(silent), clock=clock, sleep=tick
    )
    quiet.open()
    with pytest.raises(ProtocolError, match="did not answer HELLO with READY"):
        quiet.handshake(timeout_s=0.5)


def test_service_sends_heartbeats_and_faults_a_silent_controller() -> None:
    import pytest

    from driftless_photometry.faults import AcquisitionFault

    fake = _FakeSerial()
    clock = _Clock()
    transport = SerialControllerTransport(
        "COM7", serial_factory=_factory(fake), clock=clock, heartbeat_interval_s=0.5
    )
    transport.open()
    clock.now = 0.6
    fake.incoming.extend(encode_message(ControllerMessage(MessageType.HEARTBEAT, 1, {})))
    transport.service()
    assert decode_message(fake.writes[-1]).message_type is MessageType.HEARTBEAT

    clock.now = 3.0  # nothing received for 2.4 s, past the 2 s watchdog
    with pytest.raises(AcquisitionFault, match="sent nothing"):
        transport.service()


class _BrokenWrites(_FakeSerial):
    def __init__(self) -> None:
        super().__init__()
        self.broken = False

    def write(self, data: bytes) -> int:
        if self.broken:
            raise OSError("device unplugged")
        return super().write(data)


def test_a_stop_that_cannot_be_sent_is_reported_after_the_port_is_released() -> None:
    import pytest

    fake = _BrokenWrites()
    transport = SerialControllerTransport("COM7", serial_factory=_factory(fake))
    transport.open()
    fake.broken = True

    with pytest.raises(AcquisitionFault, match="STOP could not be sent") as raised:
        transport.close()

    assert raised.value.code is AcquisitionFaultCode.CONTROLLER_DISCONNECT
    assert not fake.is_open and not transport.is_open


def test_an_unsent_stop_is_noted_on_the_error_that_closed_the_transport() -> None:
    import pytest

    fake = _BrokenWrites()
    with (
        pytest.raises(ValueError, match="application failure") as raised,
        SerialControllerTransport("COM7", serial_factory=_factory(fake)),
    ):
        fake.broken = True
        raise ValueError("application failure")

    assert any("STOP could not be sent" in note for note in raised.value.__notes__)
    assert not fake.is_open


def test_serial_read_errors_are_controller_disconnect_faults() -> None:
    import pytest

    class BrokenReads(_FakeSerial):
        @property
        def in_waiting(self) -> int:
            raise OSError("device unplugged")

    fake = BrokenReads()
    transport = SerialControllerTransport("COM7", serial_factory=_factory(fake))
    transport.open()

    with pytest.raises(AcquisitionFault, match="could not read") as raised:
        transport.read_available()
    assert raised.value.code is AcquisitionFaultCode.CONTROLLER_DISCONNECT
