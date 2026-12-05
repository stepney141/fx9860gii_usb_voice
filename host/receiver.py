#!/usr/bin/env python3
"""Receive calculator-generated PCM over USB and play it or save a WAV.

The PC performs no synthesis. WAV files preserve the received PCM; --gain
only changes playback volume. --no-play records as fast as the calculator
can generate samples, without an unbounded memory buffer.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import errno
import math
from pathlib import Path
import queue
import signal
import sys
import threading
import time
import wave

try:
    from .wire import Framer, PcmBlock, ProtocolError, SAMPLE_RATE, Status, StreamValidator, scale_s16le
except ImportError:
    from wire import Framer, PcmBlock, ProtocolError, SAMPLE_RATE, Status, StreamValidator, scale_s16le


VID, PID = 0x07CF, 0x6101
QUEUE_BLOCKS = 12
PREBUFFER_SAMPLES = 1024  # 128 ms at 8000 Hz; four normal 256-sample blocks.
USB_READ_SIZE = 4096
USB_TIMEOUT_MS = 200


class ReceiverError(RuntimeError):
    pass


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def load_usb():
    try:
        import usb.core
        import usb.util
    except ImportError as exc:
        raise ReceiverError("PyUSB is missing. Install pyusb in the active Python environment.") from exc
    return usb


def usb_error_message(exc: Exception) -> str:
    if getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM):
        return "USB permission denied. Install the supplied udev rule, reload rules, and reconnect the cable."
    if getattr(exc, "errno", None) == errno.EBUSY:
        return "USB interface is busy. Close fxlink, p7, or another calculator receiver."
    return str(exc)


def interface_matches(interface) -> bool:
    return (
        interface.bInterfaceClass == 0xFF
        and interface.bInterfaceSubClass == 0x77
        and interface.bInterfaceProtocol == 0
        and interface.bAlternateSetting == 0
    )


def list_devices(usb) -> int:
    devices = list(usb.core.find(find_all=True, idVendor=VID, idProduct=PID))
    if not devices:
        print("No USB device with VID:PID 07cf:6101 is connected.")
        return 0
    for dev in devices:
        try:
            print(f"Bus {dev.bus:03d} device {dev.address:03d}: 07cf:6101")
            for config in dev:
                for interface in config:
                    label = "gint bulk (compatible)" if interface_matches(interface) else "other / Casio OS mode"
                    print(
                        f"  config={config.bConfigurationValue} interface={interface.bInterfaceNumber} "
                        f"alt={interface.bAlternateSetting} "
                        f"class={interface.bInterfaceClass:02x}/{interface.bInterfaceSubClass:02x}/"
                        f"{interface.bInterfaceProtocol:02x} {label}"
                    )
                    for endpoint in interface:
                        print(
                            f"    endpoint=0x{endpoint.bEndpointAddress:02x} "
                            f"attributes=0x{endpoint.bmAttributes:02x} "
                            f"max_packet={endpoint.wMaxPacketSize}"
                        )
        except usb.core.USBError as exc:
            log(usb_error_message(exc))
            return 1
        finally:
            usb.util.dispose_resources(dev)
    return 0


def wait_for_interface(usb):
    """Wait without claiming the Casio OS's unrelated ff/00 interface."""
    log("Waiting for calcvoice on USB. Start the add-in and connect the USB cable. Ctrl+C cancels this wait.")
    os_notice = False
    while True:
        matches = []
        devices = list(usb.core.find(find_all=True, idVendor=VID, idProduct=PID))
        try:
            for dev in devices:
                for config in dev:
                    for interface in config:
                        if interface_matches(interface):
                            matches.append((dev, config.bConfigurationValue, interface.bInterfaceNumber))
            if len(matches) > 1:
                raise ReceiverError("More than one compatible calculator is connected. Connect only the one used for this demo.")
            if matches:
                chosen, config_value, interface_number = matches[0]
                for dev in devices:
                    if dev is not chosen:
                        usb.util.dispose_resources(dev)
                try:
                    config = chosen.get_active_configuration()
                except usb.core.USBError as exc:
                    # PyUSB uses this exact exception for an unconfigured device.
                    # Permission and other errors must not trigger reconfiguration.
                    if getattr(exc, "strerror", None) != "Configuration not set":
                        raise
                    chosen.set_configuration(config_value)
                    config = chosen.get_active_configuration()
                if config.bConfigurationValue != config_value:
                    raise ReceiverError("The calculator has another active USB configuration; reconnect and restart the add-in.")
                interface = config[(interface_number, 0)]
                if not interface_matches(interface):
                    raise ReceiverError("The calculator changed USB mode during connection; restart the receiver.")
                endpoints = [
                    ep for ep in interface
                    if usb.util.endpoint_type(ep.bmAttributes) == usb.util.ENDPOINT_TYPE_BULK
                    and usb.util.endpoint_direction(ep.bEndpointAddress) == usb.util.ENDPOINT_IN
                ]
                if len(endpoints) != 1:
                    raise ReceiverError("Expected exactly one bulk IN endpoint in the gint interface.")
                if chosen.is_kernel_driver_active(interface_number):
                    raise ReceiverError("A kernel driver owns the gint interface. It will not be detached automatically.")
                usb.util.claim_interface(chosen, interface_number)
                return chosen, interface_number, endpoints[0]
            if devices and not os_notice:
                log("Calculator detected in Casio OS/LINK mode. Exit LINK and launch calcvoice; reconnect the cable if needed.")
                os_notice = True
        except Exception:
            for dev in devices:
                usb.util.dispose_resources(dev)
            raise
        for dev in devices:
            usb.util.dispose_resources(dev)
        time.sleep(0.25)


@dataclass
class ReaderState:
    done: threading.Event = field(default_factory=threading.Event)
    error: Exception | None = None


def read_usb(usb, endpoint, output: queue.Queue, stop: threading.Event, state: ReaderState) -> None:
    framer, validator = Framer(), StreamValidator()
    max_packet = endpoint.wMaxPacketSize & 0x07FF
    try:
        if max_packet <= 0:
            raise ProtocolError("USB endpoint has an invalid maximum packet size")
        read_size = ((USB_READ_SIZE + max_packet - 1) // max_packet) * max_packet
        while not stop.is_set():
            try:
                raw = endpoint.read(read_size, timeout=USB_TIMEOUT_MS)
            except usb.core.USBTimeoutError:
                continue  # Keep partial messages; a timeout is not a new boundary.
            except usb.core.USBError as exc:
                if getattr(exc, "errno", None) == errno.ENODEV or getattr(exc, "backend_error_code", None) == -4:
                    raise ReceiverError("USB disconnected before END; any recorded audio is incomplete.") from exc
                raise ReceiverError(usb_error_message(exc)) from exc
            if not raw:
                continue
            messages = framer.feed(bytes(raw))
            for index, message in enumerate(messages):
                item = validator.accept(message)
                if isinstance(item, Status):
                    log(f"Calculator status: {item.text!r}")
                    continue
                if item.is_end:
                    if index != len(messages) - 1:
                        raise ProtocolError("Extra message after END")
                    framer.finish()
                    validator.finish()
                # Stop USB reads while the finite playback queue is full.
                while not stop.is_set():
                    try:
                        output.put(item, timeout=0.1)
                        break
                    except queue.Full:
                        continue
                if item.is_end or stop.is_set():
                    return
    except Exception as exc:
        state.error = exc
    finally:
        state.done.set()


@dataclass
class InterruptControl:
    active: bool = False
    count: int = 0
    draining: bool = False
    forced: bool = False

    def handle(self, signum, frame) -> None:
        self.count += 1
        if not self.active or self.count >= 2:
            self.forced = self.active
            raise KeyboardInterrupt
        self.draining = True


@dataclass
class Stats:
    samples: int = 0
    blocks: int = 0
    underruns: int = 0
    audio_failure: str | None = None
    recording_failure: str | None = None


def consume(output, state, control, audio, recording, gain: float, stats: Stats) -> None:
    pending: list[PcmBlock] = []
    pending_samples = 0
    audio_started = False
    audio_aborted = False
    drain_notice = False
    recording_enabled = recording is not None

    def service_drain() -> None:
        nonlocal audio_aborted, drain_notice
        if not control.draining:
            return
        pending.clear()
        if audio is not None and not audio_aborted:
            try:
                audio.abort()
            except Exception:
                pass
            audio_aborted = True
        if not drain_notice:
            log("Playback stopped. Draining USB until END; press EXIT on the calculator to end early.")
            log("A second Ctrl+C forces disconnection and may leave the calculator waiting for USB.")
            drain_notice = True

    def play(block: PcmBlock) -> None:
        nonlocal audio_started
        service_drain()
        if audio is None or control.draining:
            return
        try:
            if not audio_started:
                audio.start()
                audio_started = True
            if audio.write(scale_s16le(block.samples, gain)):
                stats.underruns += 1
        except Exception as exc:
            stats.audio_failure = str(exc)
            log(f"Audio output failed: {exc}. Continuing to drain USB.")
            control.draining = True
            service_drain()

    while True:
        service_drain()
        try:
            block = output.get(timeout=0.1)
        except queue.Empty:
            if state.done.is_set():
                if state.error is not None:
                    raise state.error
                raise ProtocolError("USB reader stopped without delivering END")
            continue
        if block.is_end:
            if not control.draining:
                for queued in list(pending):
                    play(queued)
            return
        stats.samples += block.sample_count
        stats.blocks += 1
        if recording_enabled:
            try:
                recording.writeframesraw(block.samples)
            except Exception as exc:
                stats.recording_failure = str(exc)
                recording_enabled = False
                log(f"WAV write failed: {exc}. Continuing to drain USB.")
                control.draining = True
                service_drain()
        if audio is None or control.draining:
            continue
        if not audio_started:
            pending.append(block)
            pending_samples += block.sample_count
            if pending_samples < PREBUFFER_SAMPLES:
                continue
            for queued in list(pending):
                play(queued)
            pending.clear()
        else:
            play(block)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="List matching USB device/interface metadata once, then exit")
    parser.add_argument("--output", type=Path, metavar="PATH.wav", help="Record unchanged received PCM to a new WAV file; existing files are not overwritten")
    parser.add_argument("--no-play", action="store_true", help="Record without playback (requires --output); generation may run faster than real time")
    parser.add_argument("--gain", type=float, default=0.35, help="Playback gain, 0..4 (default: 0.35); does not change the WAV")
    parser.add_argument("--device", help="PortAudio output device index or name; default is the system output")
    args = parser.parse_args(argv)
    if not math.isfinite(args.gain) or not 0 <= args.gain <= 4:
        parser.error("--gain must be a finite number between 0 and 4")
    if args.no_play and not args.output and not args.list:
        parser.error("--no-play requires --output PATH.wav")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    usb = dev = audio = recording = recording_file = reader = None
    interface_number = None
    stop = threading.Event()
    state = ReaderState()
    control = InterruptControl()
    stats = Stats()
    completed = False
    result = 1
    old_handler = signal.signal(signal.SIGINT, control.handle)
    try:
        usb = load_usb()
        if args.list:
            return list_devices(usb)
        # Fail before claiming USB if the audio backend or destination is invalid.
        if not args.no_play:
            try:
                import sounddevice as sd
            except ImportError as exc:
                raise ReceiverError("sounddevice is missing. Install it in the active Python environment.") from exc
            audio_device = args.device
            if audio_device is not None:
                try:
                    audio_device = int(audio_device)
                except ValueError:
                    pass
            audio = sd.RawOutputStream(
                samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                blocksize=256, latency="high", device=audio_device,
            )
        if args.output:
            recording_file = args.output.open("xb")
            recording = wave.open(recording_file, "wb")
            recording.setnchannels(1)
            recording.setsampwidth(2)
            recording.setframerate(SAMPLE_RATE)
        dev, interface_number, endpoint = wait_for_interface(usb)
        control.active = True
        log(f"Connected: interface {interface_number}, bulk IN 0x{endpoint.bEndpointAddress:02x}; PCM 8000 Hz, mono, signed 16-bit LE.")
        output = queue.Queue(maxsize=QUEUE_BLOCKS)
        reader = threading.Thread(target=read_usb, args=(usb, endpoint, output, stop, state), daemon=True, name="usb-pcm-reader")
        reader.start()
        consume(output, state, control, audio, recording, args.gain, stats)
        completed = True
        result = 130 if control.count else (1 if stats.audio_failure or stats.recording_failure else 0)
    except KeyboardInterrupt:
        result = 130
        if control.forced:
            log("Forced stop before END. The calculator may remain waiting for USB; this is not a verified safe cancellation path.")
        else:
            log("Cancelled while waiting for the calculator.")
    except Exception as exc:
        result = 1
        log(f"Error: {usb_error_message(exc)}")
        if control.active:
            log("The stream did not finish normally. The calculator may still be waiting for USB.")
    finally:
        stop.set()
        if reader is not None:
            reader.join(timeout=2)
        if audio is not None:
            try:
                if completed and not control.draining:
                    audio.stop()  # Let already-written samples finish on normal END.
                else:
                    audio.abort()
            except Exception as exc:
                log(f"Audio cleanup: {exc}")
            try:
                audio.close()
            except Exception as exc:
                log(f"Audio close: {exc}")
        if recording is not None:
            try:
                recording.close()  # Finalize the WAV header, even after interruption.
            except Exception as exc:
                log(f"WAV finalization failed: {exc}")
                result = 1
        if recording_file is not None:
            try:
                recording_file.close()
            except Exception as exc:
                log(f"WAV file close failed: {exc}")
                result = 1
        if dev is not None:
            if reader is not None and reader.is_alive():
                log("USB reader did not stop; leaving its handle to process cleanup.")
            else:
                try:
                    usb.util.release_interface(dev, interface_number)
                    usb.util.dispose_resources(dev)
                except Exception as exc:
                    log(f"USB cleanup: {exc}")
        control.active = False
        signal.signal(signal.SIGINT, old_handler)
    if not args.list:
        log(f"Received {stats.samples} samples ({stats.samples / SAMPLE_RATE:.3f} s) in {stats.blocks} PCM blocks; END={'yes' if completed else 'no'}.")
        if args.output and recording_file is not None:
            log(f"WAV: {args.output} (received PCM, before playback gain)")
        if stats.underruns:
            log(f"PortAudio reported {stats.underruns} output underrun(s).")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
