# CalcVoice USB protocol

The calculator generates signed 16-bit, mono PCM at 8,000 samples/s. The PC
receives and plays those samples; it does not synthesize the voice.

## USB transport

The reference is gint 2.10.0's `usb_ff_bulk` interface on SH4 fx-9860GII.
The host matches VID `07cf`, PID `6101`, and interface class/subclass/protocol
`ff/77/00`. It discovers the bulk IN endpoint from the descriptors rather than
assuming an endpoint number. It does not detach an existing kernel driver or
reset an already configured device.

All message integers and PCM samples are **little-endian**. SH4 native sample
arrays must therefore be serialized explicitly. The host accepts split headers,
split payloads, or multiple messages in a single USB read. USB packet boundaries
are not message boundaries.

## fxlink v1 envelope

The envelope is the 44-byte gint fxlink header, equivalent to Python
`struct.Struct('<III16s16s')`.

| Offset | Size | Meaning |
|---|---|---|
| 0 | 4 | Version `0x00000100`. |
| 4 | 4 | Payload length, excluding these 44 bytes. |
| 8 | 4 | gint transfer size; the reference helper supplies 2048. |
| 12 | 16 | ASCII `calcvoice`, padded with NUL bytes. |
| 28 | 16 | ASCII `pcm_s16le`, padded with NUL bytes. |

`usb_fxlink_fill_header()` encodes this envelope. The calculator must not swap
its fields a second time. The receiver rejects payload lengths above 8192.

## PCM payload

The subheader is 12 bytes, equivalent to `struct.Struct('<IIHH')`.

| Offset | Size | Meaning |
|---|---|---|
| 0 | 4 | Sample rate, always 8000. |
| 4 | 4 | Sequence number, starting at zero. |
| 8 | 2 | Number of samples in this message. |
| 10 | 2 | Flags; bit 0 means END and all other bits are reserved. |
| 12 | 2 × count | Signed 16-bit little-endian PCM. |

Normal frames contain 256 samples, have flags zero, and total 568 bytes
including the envelope. Sequence advances by one per PCM frame.
An END frame has the next sequence number, count zero, and flags one.
The score determines the number of PCM frames. If the remaining audio is shorter
than 256 samples, the last data frame carries the remaining samples. The
receiver reads through END for both a complete performance and an early EXIT.

The host also understands an optional `status` envelope type containing UTF-8.
Status messages do not advance the PCM sequence. The [calculator sender](calculator/main.c) emits PCM frames and END. Messages or leftover partial data after END are invalid.

## Flow control and termination

The calculator renders one block, writes its envelope and payload without DMA,
and commits it asynchronously. The static completion flag remains alive until
the operation finishes. Keys are polled while waiting. Buffers are reused only
after completion.

The host reads in multiples of the endpoint maximum packet size, using a
4096-byte target read size. A bounded queue holds at most 12 decoded messages;
blocking playback eventually applies backpressure to USB. Four normal blocks
are buffered before playback begins. This is not a measured latency guarantee.

Normal stop is cooperative: the host must continue reading through END. The
first Ctrl+C stops playback but continues to receive, and the calculator's EXIT
requests END after the current transfer. There is no verified recovery from
physical disconnection or a forced receiver kill. The reference gint driver's
synchronous timeout functions are deliberately not used as a cancellation API.

This is a prototype application protocol, not USB Audio Class. A generic USB
speaker or sound-card driver cannot consume these messages directly.

## Score input is a separate phase

Transfer `.CV1` files to the root of the calculator's flash storage using its
ordinary CASIO data-transfer mode. The add-in reads and validates the selected
file before the USB audio stream begins. The [score format](SCORE_FORMAT.md)
describes how notes, phonemes, and accompaniment events are encoded.
No WAV, recorded syllable, or per-sample waveform is present in that file.
The host receiver's default mode plays the stream without writing a file.
