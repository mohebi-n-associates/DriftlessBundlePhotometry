"""Versioned, checksummed controller wire protocol and lifecycle guard."""

from __future__ import annotations

import json
import zlib
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

PROTOCOL_VERSION = 1
_PREFIX = b"DBP1|"
_MAX_LINE_BYTES = 16_384
_CHECKSUM_DIGITS = frozenset(b"0123456789ABCDEF")


class ProtocolError(RuntimeError):
    """A controller message failed framing, checksum, or schema validation."""


class MessageType(StrEnum):
    HELLO = "HELLO"
    READY = "READY"
    CONFIG = "CONFIG"
    ACK = "ACK"
    ARM = "ARM"
    START = "START"
    STOP = "STOP"
    ERROR = "ERROR"
    HEARTBEAT = "HEARTBEAT"
    EXPOSURE = "EXPOSURE"
    TTL = "TTL"


class ControllerState(StrEnum):
    DISCONNECTED = "DISCONNECTED"
    READY = "READY"
    CONFIGURED = "CONFIGURED"
    ARMED = "ARMED"
    RUNNING = "RUNNING"
    ERROR = "ERROR"


@dataclass(frozen=True, slots=True)
class ControllerMessage:
    message_type: MessageType
    sequence: int
    payload: dict[str, Any]

    def __post_init__(self) -> None:
        if self.sequence < 0:
            raise ValueError("message sequence must be non-negative")


@dataclass(frozen=True, slots=True)
class MalformedControllerLine:
    """A received line that failed framing, checksum, or schema validation."""

    raw: bytes
    reason: str


def _canonical(document: object) -> bytes:
    """Sorted keys, no spaces, UTF-8 as is, no NaN or Infinity: the one wire spelling."""

    return json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _refuse_constant(name: str) -> object:
    raise ValueError(f"{name} is not valid protocol JSON")


def encode_message(message: ControllerMessage) -> bytes:
    """Encode one canonical UTF-8 JSON message with a CRC32 and newline delimiter."""

    document = {
        "payload": message.payload,
        "sequence": message.sequence,
        "type": message.message_type.value,
        "version": PROTOCOL_VERSION,
    }
    try:
        body = _canonical(document)
    except ValueError as error:  # NaN or Infinity in the payload
        raise ProtocolError(f"controller message cannot be encoded: {error}") from error
    checksum = f"{zlib.crc32(body) & 0xFFFFFFFF:08X}".encode("ascii")
    return _PREFIX + body + b"|" + checksum + b"\n"


def decode_message(line: bytes) -> ControllerMessage:
    """Decode and validate one complete wire line."""

    if len(line) > _MAX_LINE_BYTES:
        raise ProtocolError("controller message exceeds maximum length")
    stripped = line.rstrip(b"\r\n")
    if not stripped.startswith(_PREFIX):
        raise ProtocolError("controller message has an invalid prefix")
    try:
        body, checksum_text = stripped[len(_PREFIX) :].rsplit(b"|", 1)
    except ValueError as error:
        raise ProtocolError("controller message has no checksum") from error
    # Exactly eight upper-case digits: int(..., 16) alone also took "0x", "_", spaces.
    if len(checksum_text) != 8 or not set(checksum_text) <= _CHECKSUM_DIGITS:
        raise ProtocolError("controller message checksum is not eight hexadecimal digits")
    received_checksum = int(checksum_text, 16)
    expected_checksum = zlib.crc32(body) & 0xFFFFFFFF
    if received_checksum != expected_checksum:
        raise ProtocolError("controller message checksum mismatch")
    try:
        document = json.loads(body, parse_constant=_refuse_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        # ValueError also covers integers beyond Python's digit limit, NaN and Infinity.
        raise ProtocolError("controller message is not valid UTF-8 JSON") from error
    if not isinstance(document, dict) or set(document) != {
        "payload",
        "sequence",
        "type",
        "version",
    }:
        raise ProtocolError("controller message schema is invalid")
    version = document["version"]
    # bool is an int and 1.0 == 1, so compare the type too: "version": true is not 1.
    if type(version) is not int or version != PROTOCOL_VERSION:
        raise ProtocolError(f"unsupported controller protocol version: {version!r}")
    if not isinstance(document["sequence"], int) or isinstance(document["sequence"], bool):
        raise ProtocolError("controller message sequence must be an integer")
    if document["sequence"] < 0:
        raise ProtocolError("controller message sequence must be non-negative")
    if not isinstance(document["payload"], dict):
        raise ProtocolError("controller message payload must be an object")
    try:
        message_type = MessageType(document["type"])
    except ValueError as error:
        raise ProtocolError(f"unknown controller message type: {document['type']}") from error
    # One spelling per message (sorted keys, no spaces, no duplicate keys), so the
    # checksum covers exactly what is decoded.
    if _canonical(document) != body:
        raise ProtocolError("controller message JSON is not canonical")
    return ControllerMessage(message_type, document["sequence"], document["payload"])


class MessageStreamDecoder:
    """Incrementally decode fragmented serial input without unbounded buffering.

    ``feed`` never raises: every complete line comes back in order, either as a
    ``ControllerMessage`` or as a ``MalformedControllerLine`` for the caller to count
    and record. Raising on a bad line lost every valid message decoded before it in the
    same read. Noise before a line (a controller booting, say) is skipped by decoding
    from the line's last protocol prefix.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> tuple[ControllerMessage | MalformedControllerLine, ...]:
        self._buffer.extend(data)
        results: list[ControllerMessage | MalformedControllerLine] = []
        while True:
            delimiter = self._buffer.find(b"\n")
            if delimiter < 0:
                break
            line = bytes(self._buffer[: delimiter + 1])
            del self._buffer[: delimiter + 1]
            if not line.strip():
                continue
            start = line.rfind(_PREFIX)
            try:
                results.append(decode_message(line[max(start, 0) :]))
            except ProtocolError as error:
                results.append(MalformedControllerLine(line[:256], str(error)))
        if len(self._buffer) > _MAX_LINE_BYTES:
            results.append(
                MalformedControllerLine(
                    bytes(self._buffer[:256]),
                    "unterminated controller message exceeds maximum length",
                )
            )
            self._buffer.clear()
        return tuple(results)


_GUARD_TRANSITIONS: dict[tuple[ControllerState, MessageType], ControllerState] = {
    (ControllerState.DISCONNECTED, MessageType.READY): ControllerState.READY,
    (ControllerState.ERROR, MessageType.READY): ControllerState.READY,
    (ControllerState.READY, MessageType.ACK): ControllerState.CONFIGURED,
    (ControllerState.CONFIGURED, MessageType.ACK): ControllerState.CONFIGURED,
    (ControllerState.CONFIGURED, MessageType.ARM): ControllerState.ARMED,
    (ControllerState.ARMED, MessageType.START): ControllerState.RUNNING,
    (ControllerState.ARMED, MessageType.STOP): ControllerState.CONFIGURED,
    (ControllerState.RUNNING, MessageType.STOP): ControllerState.CONFIGURED,
}


class ControllerLifecycleGuard:
    """Follow the controller's reported state and reject unsafe or out-of-order reports.

    Only messages from the controller are observed. It answers the host's ``HELLO``
    with ``READY`` (carrying its protocol version and firmware identity), accepts a
    configuration with an ``ACK`` naming the CONFIG's sequence, and confirms ``ARM``,
    ``START``, and ``STOP`` by sending the same type. Arming needs an acknowledged
    configuration. TTL edges may arrive while armed (a TTL start condition) or running;
    exposures only while running. A ``HELLO`` from the controller after the handshake
    means it restarted, which is an error.
    """

    def __init__(self) -> None:
        self.state = ControllerState.DISCONNECTED

    @property
    def leds_must_be_off(self) -> bool:
        return self.state is not ControllerState.RUNNING

    def observe(self, message: ControllerMessage) -> ControllerState:
        kind = message.message_type
        if kind is MessageType.ERROR:
            self.state = ControllerState.ERROR
            return self.state
        if kind is MessageType.HEARTBEAT:
            return self.state
        if kind is MessageType.HELLO:
            if self.state is not ControllerState.DISCONNECTED:
                self.state = ControllerState.ERROR
                raise ProtocolError("controller sent HELLO after the handshake; it restarted")
            return self.state
        if kind is MessageType.READY:
            version = message.payload.get("protocol_version")
            if version != PROTOCOL_VERSION or not message.payload.get("firmware"):
                raise ProtocolError(
                    f"controller READY must name protocol version {PROTOCOL_VERSION} and its "
                    f"firmware; got {message.payload}"
                )
        if kind is MessageType.TTL:
            if self.state not in {ControllerState.ARMED, ControllerState.RUNNING}:
                raise ProtocolError(f"received TTL while controller is {self.state}")
            return self.state
        if kind is MessageType.EXPOSURE:
            if self.state is not ControllerState.RUNNING:
                raise ProtocolError(f"received EXPOSURE while controller is {self.state}")
            return self.state
        target = _GUARD_TRANSITIONS.get((self.state, kind))
        if target is None:
            raise ProtocolError(f"invalid controller transition: {self.state} + {kind}")
        self.state = target
        return self.state

    def disconnected(self) -> None:
        self.state = ControllerState.DISCONNECTED
