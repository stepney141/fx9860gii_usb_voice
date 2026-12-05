"""USB-free regression checks for framing, sequence integrity and PCM volume."""

from pathlib import Path
import queue
import struct
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host"))
from wire import Framer, Message, PcmBlock, ProtocolError, Status, StreamValidator, scale_s16le
import receiver


def frame(samples=(0, 1000, -1000), sequence=0, rate=8000, flags=0):
    payload = struct.pack("<IIHH", rate, sequence, len(samples), flags)
    payload += struct.pack("<" + "h" * len(samples), *samples)
    return envelope(payload)


def envelope(payload, app=b"calcvoice", kind=b"pcm_s16le", version=0x100, size=None):
    return struct.pack("<III16s16s", version, len(payload) if size is None else size, 2048, app, kind) + payload


class ProtocolTests(unittest.TestCase):
    def test_header_is_44_bytes_and_payload_is_12_bytes_plus_pcm(self):
        encoded = frame((0x1234, -2))
        self.assertEqual(len(encoded), 44 + 12 + 4)
        self.assertEqual(encoded[:12], bytes.fromhex("000100001000000000080000"))
        self.assertEqual(encoded[-4:], bytes.fromhex("3412feff"))

    def test_every_possible_split_retains_identical_messages(self):
        data = frame(tuple(range(256))) + frame((), sequence=1, flags=1)
        for split in range(len(data) + 1):
            with self.subTest(split=split):
                framer = Framer()
                messages = framer.feed(data[:split]) + framer.feed(data[split:])
                framer.finish()
                validator = StreamValidator()
                blocks = [validator.accept(message) for message in messages]
                validator.finish()
                self.assertEqual(len(blocks), 2)
                self.assertEqual(blocks[0].sample_count, 256)
                self.assertTrue(blocks[1].is_end)

    def test_single_byte_chunks_and_coalesced_frames(self):
        data = frame() + frame((7,), sequence=1) + frame((), sequence=2, flags=1)
        framer = Framer()
        result = []
        for byte in data:
            result.extend(framer.feed(bytes([byte])))
        validator = StreamValidator()
        self.assertEqual([validator.accept(item).sequence for item in result], [0, 1, 2])
        validator.finish()
        framer.finish()

    def test_large_payload_is_rejected_from_header_alone(self):
        with self.assertRaisesRegex(ProtocolError, "too large"):
            Framer().feed(envelope(b"", size=8193))

    def test_wrong_header_is_rejected_without_resynchronization(self):
        for kwargs in ({"version": 2}, {"app": b"wrong"}, {"kind": b"unknown"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ProtocolError):
                Framer().feed(envelope(b"", **kwargs))

    def test_disconnect_in_partial_header_or_payload_is_rejected(self):
        for data in (frame()[:1], frame()[:43], frame()[:-1]):
            framer = Framer()
            framer.feed(data)
            with self.assertRaisesRegex(ProtocolError, "inside an fxlink message"):
                framer.finish()

    def test_sequence_gap_duplicate_and_wrong_initial_sequence(self):
        for first, second in ((0, 2), (0, 0), (1, 2)):
            with self.subTest(first=first, second=second), self.assertRaisesRegex(ProtocolError, "sequence"):
                validator = StreamValidator()
                for message in Framer().feed(frame(sequence=first) + frame(sequence=second)):
                    validator.accept(message)

    def test_rate_count_and_flags_validation(self):
        invalid = [
            frame(rate=16000), frame(flags=2), frame((), flags=0), frame((1,), flags=1),
            envelope(struct.pack("<IIHH", 8000, 0, 2, 0) + b"\0\0"),
            envelope(b"short"),
        ]
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(ProtocolError):
                StreamValidator().accept(Framer().feed(data)[0])

    def test_status_does_not_advance_sequence(self):
        data = envelope("準備完了".encode(), kind=b"status") + frame() + frame((), sequence=1, flags=1)
        validator = StreamValidator()
        events = [validator.accept(message) for message in Framer().feed(data)]
        self.assertIsInstance(events[0], Status)
        self.assertEqual(events[0].text, "準備完了")
        self.assertIsInstance(events[1], PcmBlock)
        validator.finish()

    def test_end_is_required_and_terminal(self):
        validator = StreamValidator()
        validator.accept(Framer().feed(frame())[0])
        with self.assertRaisesRegex(ProtocolError, "without an END"):
            validator.finish()
        validator.accept(Framer().feed(frame((), sequence=1, flags=1))[0])
        validator.finish()
        with self.assertRaisesRegex(ProtocolError, "after END"):
            validator.accept(Message("status", b"late"))

    def test_gain_preserves_length_endian_sign_and_original_data(self):
        original = struct.pack("<hhhh", 32767, -32768, 1000, -1000)
        result = scale_s16le(original, 0.5)
        self.assertEqual(struct.unpack("<hhhh", result), (16383, -16384, 500, -500))
        self.assertEqual(struct.unpack("<hhhh", original), (32767, -32768, 1000, -1000))
        self.assertEqual(scale_s16le(original, 0), bytes(len(original)))
        self.assertEqual(scale_s16le(original, 1), original)
        self.assertEqual(struct.unpack("<hhhh", scale_s16le(original, 4)), (32767, -32768, 4000, -4000))


class FakeUsbError(OSError):
    def __init__(self, message, error_code=None, errno=None):
        super().__init__(errno, message)
        self.backend_error_code = error_code


class FakeTimeout(FakeUsbError):
    pass


def fake_usb():
    return SimpleNamespace(
        core=SimpleNamespace(USBError=FakeUsbError, USBTimeoutError=FakeTimeout),
        util=SimpleNamespace(
            ENDPOINT_TYPE_BULK=2, ENDPOINT_IN=0x80,
            endpoint_type=lambda attributes: attributes & 3,
            endpoint_direction=lambda address: address & 0x80,
            claim_interface=Mock(), dispose_resources=Mock(),
        ),
    )


class ReceiverTests(unittest.TestCase):
    def test_timeout_does_not_discard_a_partial_header(self):
        encoded = frame() + frame((), sequence=1, flags=1)
        endpoint = SimpleNamespace(wMaxPacketSize=512, read=Mock(side_effect=[
            encoded[:20], FakeTimeout("timeout"), encoded[20:],
        ]))
        output, state = queue.Queue(maxsize=4), receiver.ReaderState()
        receiver.read_usb(fake_usb(), endpoint, output, threading.Event(), state)
        self.assertIsNone(state.error)
        self.assertTrue(state.done.is_set())
        self.assertEqual(output.get_nowait().sequence, 0)
        self.assertTrue(output.get_nowait().is_end)
        self.assertEqual(endpoint.read.call_args.args[0] % 512, 0)

    def test_full_queue_stops_further_usb_reads_and_cancellation_unblocks_it(self):
        second_read, third_read = threading.Event(), threading.Event()
        read_count = 0

        def read(size, timeout):
            nonlocal read_count
            sequence = read_count
            read_count += 1
            if read_count == 2:
                second_read.set()
            if read_count == 3:
                third_read.set()
            return frame(sequence=sequence)

        output = queue.Queue(maxsize=1)
        state, stop = receiver.ReaderState(), threading.Event()
        endpoint = SimpleNamespace(wMaxPacketSize=512, read=read)
        thread = threading.Thread(target=receiver.read_usb, args=(fake_usb(), endpoint, output, stop, state))
        thread.start()
        try:
            self.assertTrue(second_read.wait(1), "USB reader never filled its queue")
            self.assertFalse(third_read.wait(0.15), "USB continued reading despite a full queue")
            self.assertEqual(output.qsize(), 1)
        finally:
            stop.set()
            thread.join(1)
        self.assertFalse(thread.is_alive(), "Queue cancellation deadlocked")

    def test_first_interrupt_stops_playback_but_records_and_drains_through_end(self):
        validator, output = StreamValidator(), queue.Queue()
        original = []
        for sequence in range(10):
            block = validator.accept(Framer().feed(frame((1000,) * 256, sequence=sequence))[0])
            output.put(block)
            original.append(block.samples)
        output.put(validator.accept(Framer().feed(frame((), sequence=10, flags=1))[0]))
        state, stats = receiver.ReaderState(), receiver.Stats()
        state.done.set()
        control = receiver.InterruptControl(active=True)
        recorded, played_at_sample = [], []

        def write(samples):
            played_at_sample.append(stats.samples)
            self.assertEqual(struct.unpack_from("<h", samples)[0], 350)
            control.handle(None, None)
            return False

        audio = SimpleNamespace(start=Mock(), write=write, abort=Mock())
        recording = SimpleNamespace(writeframesraw=recorded.append)
        with patch.object(receiver, "log"):
            receiver.consume(output, state, control, audio, recording, 0.35, stats)
        self.assertEqual(played_at_sample, [1024], "Playback should prebuffer 128 ms and stop after Ctrl+C")
        self.assertEqual(recorded, original, "Recording must preserve all incoming PCM while draining")
        self.assertEqual(stats.samples, 2560)
        self.assertTrue(output.empty(), "END was not drained")
        audio.abort.assert_called_once()
        with self.assertRaises(KeyboardInterrupt):
            control.handle(None, None)
        self.assertTrue(control.forced)

    def test_audio_error_drains_to_end_instead_of_stranding_the_calculator(self):
        validator, output = StreamValidator(), queue.Queue()
        for message in Framer().feed(frame((1,) * 256) + frame((), sequence=1, flags=1)):
            output.put(validator.accept(message))
        state, stats = receiver.ReaderState(), receiver.Stats()
        state.done.set()
        control = receiver.InterruptControl(active=True)
        audio = SimpleNamespace(start=Mock(), write=Mock(side_effect=RuntimeError("device lost")), abort=Mock())
        with patch.object(receiver, "log"):
            receiver.consume(output, state, control, audio, None, 0.35, stats)
        self.assertEqual(stats.audio_failure, "device lost")
        self.assertTrue(control.draining)
        self.assertTrue(output.empty())

    def test_existing_configuration_is_not_reset_and_endpoint_is_discovered(self):
        for unconfigured in (False, True):
            with self.subTest(unconfigured=unconfigured):
                usb = fake_usb()
                endpoint = SimpleNamespace(bEndpointAddress=0x83, bmAttributes=2, wMaxPacketSize=512)

                class Interface(list):
                    bInterfaceNumber, bAlternateSetting = 2, 0
                    bInterfaceClass, bInterfaceSubClass, bInterfaceProtocol = 0xFF, 0x77, 0

                class Configuration:
                    bConfigurationValue = 1

                    def __iter__(self):
                        return iter([interface])

                    def __getitem__(self, pair):
                        self_pair = (2, 0)
                        if pair != self_pair:
                            raise KeyError(pair)
                        return interface

                class Device:
                    def __iter__(self):
                        return iter([configuration])

                interface, configuration, device = Interface([endpoint]), Configuration(), Device()
                device.is_kernel_driver_active = Mock(return_value=False)
                device.set_configuration = Mock()
                device.get_active_configuration = Mock(side_effect=(
                    [FakeUsbError("Configuration not set"), configuration] if unconfigured else [configuration]
                ))
                usb.core.find = Mock(return_value=[device])
                with patch.object(receiver, "log"):
                    actual_device, number, actual_endpoint = receiver.wait_for_interface(usb)
                self.assertIs(actual_device, device)
                self.assertEqual(number, 2)
                self.assertIs(actual_endpoint, endpoint)
                usb.util.claim_interface.assert_called_once_with(device, 2)
                if unconfigured:
                    device.set_configuration.assert_called_once_with(1)
                else:
                    device.set_configuration.assert_not_called()


if __name__ == "__main__":
    unittest.main()
