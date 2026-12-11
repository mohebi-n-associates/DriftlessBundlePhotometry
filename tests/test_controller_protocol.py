import sys
import zlib

import pytest

from driftless_photometry.hardware import (
    ControllerLifecycleGuard,
    ControllerMessage,
    ControllerState,
    MalformedControllerLine,
    MessageStreamDecoder,
    MessageType,
    ProtocolError,
    ThorlabsSDKUnavailable,
    decode_message,
    encode_message,
    require_sdk,
    sdk_status,
)


def _message(message_type: MessageType, sequence: int = 1) -> ControllerMessage:
    return ControllerMessage(message_type, sequence, {"voltage_v": 1.25})


def test_protocol_round_trip_and_fragmented_stream() -> None:
    first = _message(MessageType.EXPOSURE, 7)
    second = _message(MessageType.TTL, 8)
    encoded = encode_message(first) + encode_message(second)
    decoder = MessageStreamDecoder()

    assert decoder.feed(encoded[:5]) == ()
    assert decoder.feed(encoded[5:19]) == ()
    assert decoder.feed(encoded[19:]) == (first, second)


def test_protocol_rejects_corruption_and_unknown_version() -> None:
    encoded = bytearray(encode_message(_message(MessageType.READY)))
    encoded[10] ^= 1
    with pytest.raises(ProtocolError, match="checksum mismatch"):
        decode_message(bytes(encoded))

    # Re-sign the edited body so the version check itself is reached (before 0.4.38
    # this test stopped at the checksum and never exercised it).
    body = encode_message(_message(MessageType.READY))[len(b"DBP1|") : -10]
    body = body.replace(b'"version":1', b'"version":2')
    wrong_version = b"DBP1|" + body + f"|{zlib.crc32(body) & 0xFFFFFFFF:08X}".encode() + b"\n"
    with pytest.raises(ProtocolError, match="unsupported controller protocol version: 2"):
        decode_message(wrong_version)


def test_decoder_keeps_good_messages_around_a_corrupt_line_and_never_raises() -> None:
    first, third = _message(MessageType.EXPOSURE, 1), _message(MessageType.EXPOSURE, 3)
    corrupt = bytearray(encode_message(_message(MessageType.EXPOSURE, 2)))
    corrupt[12] ^= 1
    decoder = MessageStreamDecoder()

    results = decoder.feed(encode_message(first) + bytes(corrupt) + encode_message(third))

    assert results[0] == first and results[2] == third  # seq 1 was lost before 0.4.38
    assert isinstance(results[1], MalformedControllerLine)
    assert "checksum mismatch" in results[1].reason


def test_decoder_skips_noise_before_a_line_and_bounds_its_buffer() -> None:
    decoder = MessageStreamDecoder()
    message = _message(MessageType.READY)
    assert decoder.feed(b"\x00boot garbage" + encode_message(message)) == (message,)

    results = decoder.feed(b"\n" + b"x" * 20_000)  # a newline, then an endless line
    assert isinstance(results[-1], MalformedControllerLine)
    assert "maximum length" in results[-1].reason
    assert decoder.feed(encode_message(message)) == (message,)


def test_controller_lifecycle_guard_defaults_to_safe_led_state() -> None:
    guard = ControllerLifecycleGuard()
    ready = ControllerMessage(MessageType.READY, 0, {"protocol_version": 1, "firmware": "t"})
    assert guard.leds_must_be_off
    assert guard.observe(ready) is ControllerState.READY
    with pytest.raises(ProtocolError, match="invalid controller transition"):
        guard.observe(_message(MessageType.ARM))  # arming needs an accepted configuration
    assert guard.observe(_message(MessageType.ACK)) is ControllerState.CONFIGURED
    assert guard.observe(_message(MessageType.ARM)) is ControllerState.ARMED
    assert guard.observe(_message(MessageType.TTL)) is ControllerState.ARMED  # TTL start
    assert guard.observe(_message(MessageType.START)) is ControllerState.RUNNING
    assert not guard.leds_must_be_off
    assert guard.observe(_message(MessageType.EXPOSURE)) is ControllerState.RUNNING
    assert guard.observe(_message(MessageType.TTL)) is ControllerState.RUNNING
    assert guard.observe(_message(MessageType.STOP)) is ControllerState.CONFIGURED
    assert guard.leds_must_be_off
    with pytest.raises(ProtocolError, match="invalid controller transition"):
        guard.observe(_message(MessageType.START))
    with pytest.raises(ProtocolError, match="restarted"):
        guard.observe(_message(MessageType.HELLO))
    assert guard.state is ControllerState.ERROR
    assert guard.observe(ready) is ControllerState.READY  # handshake again after a reset


def test_guard_refuses_a_ready_without_version_and_firmware() -> None:
    guard = ControllerLifecycleGuard()
    with pytest.raises(ProtocolError, match="protocol version 1"):
        guard.observe(ControllerMessage(MessageType.READY, 0, {"protocol_version": 2}))


@pytest.mark.skipif(sys.platform == "win32", reason="non-Windows boundary test")
def test_thorlabs_sdk_is_lazy_and_fails_helpfully_off_windows() -> None:
    status = sdk_status()
    assert status.platform_supported is False
    assert status.sdk_importable is False
    with pytest.raises(ThorlabsSDKUnavailable, match="Windows"):
        require_sdk()


def _signed(body: bytes, checksum: bytes | None = None) -> bytes:
    if checksum is None:
        checksum = f"{zlib.crc32(body) & 0xFFFFFFFF:08X}".encode()
    return b"DBP1|" + body + b"|" + checksum + b"\n"


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b'{"payload":{},"sequence":1,"type":"READY","version":true}', "version: True"),
        (b'{"payload":{},"sequence":1,"type":"READY","version":1.0}', "version: 1.0"),
        (b'{"payload":{"v":NaN},"sequence":1,"type":"EXPOSURE","version":1}', "UTF-8 JSON"),
        (
            b'{"payload":{"v":Infinity},"sequence":1,"type":"EXPOSURE","version":1}',
            "UTF-8 JSON",
        ),
        (b'{"sequence":1,"payload":{},"type":"READY","version":1}', "not canonical"),
        (b'{"payload": {}, "sequence": 1, "type": "READY", "version": 1}', "not canonical"),
        (
            b'{"payload":{"a":1,"a":2},"sequence":1,"type":"EXPOSURE","version":1}',
            "not canonical",
        ),
    ],
)
def test_decoder_accepts_only_the_canonical_spelling(body: bytes, reason: str) -> None:
    with pytest.raises(ProtocolError, match=reason):
        decode_message(_signed(body))


@pytest.mark.parametrize("checksum", [b"0x1234AB", b"1234_ABC", b" 1234ABC", b"1234abcd", b"123"])
def test_checksum_must_be_eight_upper_case_hex_digits(checksum: bytes) -> None:
    body = b'{"payload":{},"sequence":1,"type":"READY","version":1}'
    with pytest.raises(ProtocolError, match="eight hexadecimal digits"):
        decode_message(_signed(body, checksum))


def test_a_payload_with_nan_cannot_be_encoded() -> None:
    message = ControllerMessage(MessageType.EXPOSURE, 1, {"voltage_v": float("nan")})
    with pytest.raises(ProtocolError, match="cannot be encoded"):
        encode_message(message)


def test_non_ascii_text_round_trips_in_its_canonical_form() -> None:
    message = ControllerMessage(MessageType.ERROR, 3, {"detail": "LED 470 nm \u2013 off"})
    assert decode_message(encode_message(message)) == message
