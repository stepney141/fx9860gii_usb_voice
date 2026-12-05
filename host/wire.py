"""Pure-Python framing and validation for the calculator's PCM stream.

There are no USB or audio dependencies here.  All integers on the wire are
little-endian, including the signed 16-bit PCM samples.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
import math
import struct
import sys


FXLINK_HEADER = struct.Struct("<III16s16s")
PCM_HEADER = struct.Struct("<IIHH")
PROTOCOL_VERSION = 0x00000100
MAX_PAYLOAD = 8192
SAMPLE_RATE = 8000
FLAG_END = 0x0001
APPLICATION = b"calcvoice".ljust(16, b"\0")
PCM_TYPE = b"pcm_s16le".ljust(16, b"\0")
STATUS_TYPE = b"status".ljust(16, b"\0")


class ProtocolError(ValueError):
    """The stream does not match the documented wire format."""


@dataclass(frozen=True)
class Message:
    kind: str
    payload: bytes


@dataclass(frozen=True)
class PcmBlock:
    rate: int
    sequence: int
    sample_count: int
    flags: int
    samples: bytes

    @property
    def is_end(self) -> bool:
        return bool(self.flags & FLAG_END)


@dataclass(frozen=True)
class Status:
    text: str


class Framer:
    """Parse fxlink messages independently of USB read/packet boundaries.

    A partial header or payload is retained until the next feed().  No attempt
    is made to guess a new boundary after malformed input: the session fails.
    With the receiver's 4096-byte reads, retained data is bounded by one
    44-byte header plus MAX_PAYLOAD bytes.
    """

    def __init__(self) -> None:
        self._buffer = bytearray()

    @property
    def pending_bytes(self) -> int:
        return len(self._buffer)

    def feed(self, data: bytes) -> list[Message]:
        self._buffer.extend(data)
        messages = []
        while len(self._buffer) >= FXLINK_HEADER.size:
            version, size, transfer_size, app, kind = FXLINK_HEADER.unpack_from(
                self._buffer
            )
            if version != PROTOCOL_VERSION:
                raise ProtocolError(f"Unsupported fxlink version: 0x{version:08x}")
            if size > MAX_PAYLOAD:
                raise ProtocolError(f"Payload is too large: {size} > {MAX_PAYLOAD}")
            if transfer_size > MAX_PAYLOAD:
                raise ProtocolError(f"Invalid transfer_size: {transfer_size}")
            if app != APPLICATION:
                raise ProtocolError(f"Unexpected fxlink application: {app!r}")
            if kind not in (PCM_TYPE, STATUS_TYPE):
                raise ProtocolError(f"Unexpected calcvoice message type: {kind!r}")
            total = FXLINK_HEADER.size + size
            if len(self._buffer) < total:
                break
            payload = bytes(self._buffer[FXLINK_HEADER.size:total])
            del self._buffer[:total]
            messages.append(Message("pcm_s16le" if kind == PCM_TYPE else "status", payload))
        return messages

    def finish(self) -> None:
        if self._buffer:
            raise ProtocolError(
                f"Stream ended inside an fxlink message ({len(self._buffer)} buffered bytes)"
            )


class StreamValidator:
    """Validate sample format, sequence numbers and the explicit END marker.

    Sequence starts at zero and advances for each PCM message, including END.
    Status messages do not affect the sequence.  END must contain no samples.
    """

    def __init__(self) -> None:
        self.next_sequence = 0
        self.end_seen = False

    def accept(self, message: Message) -> PcmBlock | Status:
        if self.end_seen:
            raise ProtocolError("Message received after END")
        if message.kind == "status":
            try:
                return Status(message.payload.decode("utf-8"))
            except UnicodeDecodeError as exc:
                raise ProtocolError("Status payload is not UTF-8") from exc
        if message.kind != "pcm_s16le":
            raise ProtocolError(f"Unsupported message kind: {message.kind}")
        if len(message.payload) < PCM_HEADER.size:
            raise ProtocolError("PCM payload is shorter than its 12-byte subheader")
        rate, sequence, count, flags = PCM_HEADER.unpack_from(message.payload)
        if rate != SAMPLE_RATE:
            raise ProtocolError(f"Unexpected sample rate: {rate}, expected {SAMPLE_RATE}")
        if flags & ~FLAG_END:
            raise ProtocolError(f"Unknown PCM flags: 0x{flags:04x}")
        if len(message.payload) != PCM_HEADER.size + 2 * count:
            raise ProtocolError("PCM sample_count disagrees with payload length")
        if flags & FLAG_END:
            if count != 0:
                raise ProtocolError("END must have sample_count=0")
        elif count == 0:
            raise ProtocolError("An empty PCM message must carry END")
        if sequence != self.next_sequence:
            raise ProtocolError(
                f"PCM sequence discontinuity: expected {self.next_sequence}, got {sequence}"
            )
        self.next_sequence = (sequence + 1) & 0xFFFFFFFF
        self.end_seen = bool(flags & FLAG_END)
        return PcmBlock(rate, sequence, count, flags, message.payload[PCM_HEADER.size:])

    def finish(self) -> None:
        if not self.end_seen:
            raise ProtocolError("Stream ended without an END message; audio is incomplete")


def scale_s16le(samples: bytes, gain: float) -> bytes:
    """Apply playback volume with saturation, keeping the wire samples intact."""
    if len(samples) % 2:
        raise ProtocolError("16-bit PCM has an odd byte count")
    if not math.isfinite(gain) or gain < 0:
        raise ValueError("Gain must be finite and nonnegative")
    if gain == 1:
        return samples
    if gain == 0:
        return bytes(len(samples))
    values = array("h")
    values.frombytes(samples)
    if sys.byteorder != "little":
        values.byteswap()
    for i, value in enumerate(values):
        values[i] = max(-32768, min(32767, int(value * gain)))
    if sys.byteorder != "little":
        values.byteswap()
    return values.tobytes()
