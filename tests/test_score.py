"""Check Python score files with the actual portable C decoder.

Files and the C shared library are built in a temporary directory. These
tests cover the file contract and hostile/corrupt lengths, not calculator
filesystem I/O, USB timing, or the SH4 ABI.
"""
from __future__ import annotations

import copy
import ctypes
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib


ROOT = Path(__file__).resolve().parents[1]
HEADER = struct.Struct("<8s6H3I")
EVENT = struct.Struct("<IHBBBBH")
RATE = 8000
OK, BAD_ARGUMENT, BAD_HEADER, BAD_LENGTH, BAD_CHECKSUM, BAD_EVENT = range(6)


class VoiceEvent(ctypes.Structure):
    _fields_ = [
        ("start_sample", ctypes.c_uint32),
        ("duration_samples", ctypes.c_uint32),
        ("pitch_millihz", ctypes.c_uint32),
        ("phoneme", ctypes.c_uint8),
        ("velocity", ctypes.c_uint8),
        ("reserved", ctypes.c_uint16),
    ]


class AccompEvent(ctypes.Structure):
    _fields_ = [
        ("start_sample", ctypes.c_uint32),
        ("duration_samples", ctypes.c_uint32),
        ("pitch_millihz", ctypes.c_uint32),
        ("channel", ctypes.c_uint8),
        ("velocity", ctypes.c_uint8),
        ("reserved", ctypes.c_uint16),
    ]


class Score(ctypes.Structure):
    _fields_ = [
        ("total_samples", ctypes.c_uint32),
        ("voice_count", ctypes.c_uint16),
        ("accompaniment_count", ctypes.c_uint16),
        ("voices", VoiceEvent * 320),
        ("accompaniment", AccompEvent * 256),
    ]


class GuardedScore(ctypes.Structure):
    _fields_ = [("before", ctypes.c_uint8 * 32), ("score", Score),
                ("after", ctypes.c_uint8 * 32)]


def with_crc(blob):
    result = bytearray(blob)
    struct.pack_into("<I", result, 28, zlib.crc32(result[:28] + result[32:]))
    return bytes(result)


def changed(blob, offset, fmt, value, *, refresh_crc=True):
    result = bytearray(blob)
    struct.pack_into("<" + fmt, result, offset, value)
    return with_crc(result) if refresh_crc else bytes(result)


def wire_score(voices, accompaniment=(), *, ticks=960, tpq=480, bpm=120):
    """Independent small wire fixtures, including boundaries a JSON needn't emit."""
    payload = b"".join(EVENT.pack(*event) for event in [*voices, *accompaniment])
    return with_crc(HEADER.pack(
        b"CVSCORE1", RATE, tpq, bpm, len(voices), len(accompaniment),
        0, ticks, len(payload), 0) + payload)


def one_note(**updates):
    document = {
        "tempo_bpm": 120, "ticks_per_quarter": 480, "tail_beats": 0,
        "voice": [{"note": "C4", "beats": 1, "phonemes": ["AA"]}],
    }
    document.update(updates)
    return document


class ScoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shlex.split(os.environ.get("CC", "cc"))
        if not compiler or shutil.which(compiler[0]) is None:
            raise unittest.SkipTest("A host C compiler is required for score decoder tests")
        cls.temporary = tempfile.TemporaryDirectory(prefix="calcvoice-score-")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.work = Path(cls.temporary.name)
        shared = cls.work / "score.so"
        subprocess.run(compiler + [
            "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
            "-shared", "-fPIC", str(ROOT / "calculator/score.c"),
            "-o", str(shared),
        ], check=True)
        cls.library = ctypes.CDLL(str(shared))
        cls.library.score_decode.argtypes = [
            ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t, ctypes.POINTER(Score)]
        cls.library.score_decode.restype = ctypes.c_int
        cls.library.score_decode_in_place.argtypes = [
            ctypes.POINTER(Score), ctypes.c_size_t,
        ]
        cls.library.score_decode_in_place.restype = ctypes.c_int
        spec = importlib.util.spec_from_file_location(
            "calcvoice_score_compiler_test", ROOT / "tools/compile_song.py")
        cls.compiler = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.compiler)
        cls.daisy_json = json.loads((ROOT / "songs/daisy_bell.json").read_text(encoding="utf-8"))
        # Compile the source independently before checking the bundled file.
        cls.source = cls.work / "daisy.json"
        cls.source.write_text(json.dumps(cls.daisy_json), encoding="utf-8")
        cls.daisy = cls.compile_cli("daisy")
        cls.voices = [(0, 240, 60, 1, 110, 0, 0),
                      (240, 240, 62, 8, 110, 0, 0)]
        cls.accompaniment = [(0, 240, 36, 0, 50, 0, 0),
                             (0, 240, 48, 1, 50, 0, 0),
                             (0, 240, 55, 2, 50, 0, 0),
                             (240, 240, 36, 0, 50, 0, 0)]
        cls.fixture = wire_score(cls.voices, cls.accompaniment)

    @classmethod
    def compile_cli(cls, name, *options):
        output = cls.work / (name + ".CV1")
        subprocess.run([
            sys.executable, str(ROOT / "tools/compile_song.py"), str(cls.source),
            "--output", str(output), *options,
        ], check=True, text=True, capture_output=True)
        return output.read_bytes()

    def test_cli_requires_a_selectable_output_name(self):
        command = [sys.executable, str(ROOT / "tools/compile_song.py"), str(self.source)]
        with tempfile.TemporaryDirectory() as directory:
            for options in ([], ["-o", "wrong.wav"], ["-o", "\u5343.CV1"],
                            ["-o", "x" * 60 + ".cv1"], ["-o", "bad?.CV1"]):
                result = subprocess.run(command + options, cwd=directory,
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(list(Path(directory).iterdir()), [])
            output = Path(directory) / ("A " + "x" * 57 + ".cV1")
            subprocess.run(command + ["-o", str(output)], check=True, capture_output=True)
            self.assertEqual(output.read_bytes(), self.daisy)

    def test_in_place_decode_matches_separate_buffers_at_track_limits(self):
        voices = [(i, 1, 36 + i % 49, 1, 127, 0, 0) for i in range(320)]
        backing = [(i // 3, 1, 24 + i % 73, i % 3, 64, 0, 0) for i in range(256)]
        for data in (self.daisy, wire_score(voices, backing),
                     wire_score(voices[:1], backing), wire_score(voices)):
            with self.subTest(size=len(data)):
                expected = self.decode(data)
                guarded = GuardedScore()
                ctypes.memset(ctypes.byref(guarded), 0xA5, ctypes.sizeof(guarded))
                ctypes.memmove(ctypes.byref(guarded.score), data, len(data))
                self.assertEqual(self.library.score_decode_in_place(
                    ctypes.byref(guarded.score), len(data)), OK)
                actual = guarded.score
                self.assertEqual(actual.total_samples, expected.total_samples)
                self.assertEqual(actual.voice_count, expected.voice_count)
                self.assertEqual(actual.accompaniment_count, expected.accompaniment_count)
                self.assertEqual([bytes(v) for v in actual.voices[:actual.voice_count]],
                                 [bytes(v) for v in expected.voices[:expected.voice_count]])
                self.assertEqual([bytes(a) for a in actual.accompaniment[:actual.accompaniment_count]],
                                 [bytes(a) for a in expected.accompaniment[:expected.accompaniment_count]])
                self.assertEqual(bytes(guarded.before), bytes([0xA5] * 32))
                self.assertEqual(bytes(guarded.after), bytes([0xA5] * 32))

    def decode(self, data, expected=OK, *, reported_size=None):
        source = (ctypes.c_uint8 * max(1, len(data)))()
        if data:
            ctypes.memmove(source, data, len(data))
        guarded = GuardedScore()
        ctypes.memset(ctypes.byref(guarded), 0xA5, ctypes.sizeof(guarded))
        rc = self.library.score_decode(
            source, len(data) if reported_size is None else reported_size,
            ctypes.byref(guarded.score))
        self.assertEqual(rc, expected)
        self.assertEqual(bytes(guarded.before), bytes([0xA5] * 32))
        self.assertEqual(bytes(guarded.after), bytes([0xA5] * 32))
        if expected != OK:
            self.assertEqual((guarded.score.total_samples, guarded.score.voice_count,
                              guarded.score.accompaniment_count), (0, 0, 0))
        return guarded.score

    def assert_wire_matches_decoder(self, data):
        score = self.decode(data)
        magic, rate, tpq, bpm, vc, ac, reserved, ticks, size, crc = HEADER.unpack_from(data)
        self.assertEqual((magic, rate, reserved, size),
                         (b"CVSCORE1", RATE, 0, len(data) - HEADER.size))
        self.assertEqual(crc, zlib.crc32(data[:28] + data[32:]))
        self.assertEqual((score.voice_count, score.accompaniment_count), (vc, ac))
        self.assertEqual(score.total_samples, ticks * RATE * 60 // (bpm * tpq))
        for index, event in enumerate(EVENT.iter_unpack(data[HEADER.size:])):
            start, duration, midi, kind, velocity, zero1, zero2 = event
            decoded = score.voices[index] if index < vc else score.accompaniment[index - vc]
            begin = start * RATE * 60 // (bpm * tpq)
            end = (start + duration) * RATE * 60 // (bpm * tpq)
            self.assertEqual((decoded.start_sample, decoded.duration_samples), (begin, end - begin))
            self.assertEqual(decoded.pitch_millihz, round(440000 * 2 ** ((midi - 69) / 12)))
            self.assertEqual(decoded.phoneme if index < vc else decoded.channel, kind)
            self.assertEqual((decoded.velocity, decoded.reserved, zero1, zero2),
                             (velocity, 0, 0, 0))
        return score

    def test_compiler_file_matches_c_decoder_and_daisy_duration(self):
        self.assertEqual(self.daisy, (ROOT / "demos/DAISY.CV1").read_bytes())
        bpm = self.daisy_json.get("tempo_bpm", 120)
        self.assertEqual(HEADER.unpack_from(self.daisy)[3], bpm)
        score = self.assert_wire_matches_decoder(self.daisy)
        self.assertEqual(score.total_samples, 97 * RATE * 60 // bpm)
        self.assertGreater(score.voice_count, 0)
        self.assertGreater(score.accompaniment_count, 0)
        # First sung note is D4; the first segment is the D consonant.
        self.assertEqual((score.voices[0].pitch_millihz, score.voices[0].phoneme),
                         (293665, 12))

    def test_cli_tempo_and_transpose_change_decoded_parameters(self):
        base = self.decode(self.daisy)
        changed_data = self.compile_cli("daisy-slower-up", "--tempo", "90", "--transpose", "12")
        score = self.assert_wire_matches_decoder(changed_data)
        self.assertEqual(score.total_samples, 97 * RATE * 60 // 90)
        self.assertEqual((score.voice_count, score.accompaniment_count),
                         (base.voice_count, base.accompaniment_count))
        for index in range(score.voice_count):
            self.assertAlmostEqual(score.voices[index].pitch_millihz,
                                   base.voices[index].pitch_millihz * 2, delta=1)
        for index in range(score.accompaniment_count):
            self.assertAlmostEqual(score.accompaniment[index].pitch_millihz,
                                   base.accompaniment[index].pitch_millihz * 2, delta=1)
        self.assertGreater(score.accompaniment[score.accompaniment_count - 1].start_sample,
                           base.accompaniment[base.accompaniment_count - 1].start_sample)

    def test_crc_covers_both_header_and_payload(self):
        self.decode(changed(self.fixture, 12, "H", 121, refresh_crc=False), BAD_CHECKSUM)
        self.decode(changed(self.fixture, HEADER.size + 8, "B", 109, refresh_crc=False), BAD_CHECKSUM)
        self.decode(changed(self.fixture, 28, "I", 0, refresh_crc=False), BAD_CHECKSUM)

    def test_invalid_headers_and_counts_are_rejected_before_event_access(self):
        fields = [
            (0, "8s", b"INVALID!"), (8, "H", 7999),
            (10, "H", 0), (10, "H", 961), (12, "H", 0), (12, "H", 241),
            (14, "H", 0), (14, "H", 321), (16, "H", 65535),
            (18, "H", 1), (20, "I", 0), (20, "I", 0xffffffff),
        ]
        for offset, fmt, value in fields:
            with self.subTest(offset=offset, value=value):
                self.decode(changed(self.fixture, offset, fmt, value), BAD_HEADER)

    def test_truncation_extra_bytes_and_payload_length_mismatch(self):
        cases = [b"", self.fixture[:31], self.fixture[:-1], self.fixture + b"\0",
                 self.fixture + bytes(8193 - len(self.fixture)),
                 changed(self.fixture, 24, "I", 0xffffffff),
                 changed(self.fixture, 14, "H", 1)]
        for data in cases:
            with self.subTest(length=len(data)):
                self.decode(data, BAD_LENGTH)
        # Reject an overflowing/untrusted size before reading its claimed extent.
        self.decode(self.fixture, BAD_LENGTH, reported_size=ctypes.c_size_t(-1).value)

    def test_voice_and_per_channel_overlap_are_rejected(self):
        # Adjacent voice events and simultaneous distinct accompaniment channels
        # are legitimate. A decoder must not reject polyphonic accompaniment.
        self.decode(self.fixture)
        second_voice = HEADER.size + EVENT.size
        self.decode(changed(self.fixture, second_voice, "I", 239), BAD_EVENT)
        second_accomp_kind = HEADER.size + (len(self.voices) + 1) * EVENT.size + 7
        self.decode(changed(self.fixture, second_accomp_kind, "B", 0), BAD_EVENT)
        self.decode(changed(self.fixture, second_accomp_kind, "B", 3), BAD_EVENT)
        unsorted = [(0, 60, 36, 0, 50, 0, 0),
                    (240, 60, 48, 1, 50, 0, 0),
                    (120, 60, 55, 2, 50, 0, 0)]
        self.decode(wire_score(self.voices, unsorted), BAD_EVENT)

    def test_event_bounds_prevent_wrapping_and_invalid_table_indices(self):
        fields = [
            (0, "I", 0xfffffff0), (0, "I", 960), (4, "H", 0), (4, "H", 65535),
            (6, "B", 23), (6, "B", 35), (6, "B", 85), (6, "B", 255),
            (7, "B", 255), (8, "B", 128), (9, "B", 1), (10, "H", 1),
        ]
        for offset, fmt, value in fields:
            with self.subTest(offset=offset, value=value):
                self.decode(changed(self.fixture, HEADER.size + offset, fmt, value), BAD_EVENT)

    def test_largest_duration_and_shortest_tick_convert_without_overflow(self):
        # Slowest supported clock: 9600 ticks are exactly 600 seconds.
        data = wire_score([(0, 9600, 36, 1, 127, 0, 0)],
                          ticks=9600, tpq=24, bpm=40)
        score = self.assert_wire_matches_decoder(data)
        self.assertEqual(score.total_samples, 4800000)
        self.decode(changed(data, 20, "I", 9601), BAD_HEADER)
        # Fastest clock: a one-tick event must remain nonzero (2 samples).
        data = wire_score([(0, 1, 84, 1, 127, 0, 0)],
                          [(0, 1, 24, 0, 127, 0, 0), (0, 1, 96, 1, 127, 0, 0)],
                          ticks=1, tpq=960, bpm=240)
        self.assertEqual(self.assert_wire_matches_decoder(data).total_samples, 2)

    def test_maximum_voice_count_fits_output_and_next_count_is_rejected(self):
        document = one_note(ticks_per_quarter=960, tempo_bpm=240)
        document["voice"] = [{"note": "C4", "beats": "1/960", "phonemes": ["AA"]}
                             for _ in range(320)]
        data = self.compiler.compile_score(document)
        score = self.assert_wire_matches_decoder(data)
        self.assertEqual(score.voice_count, 320)
        self.assertGreater(score.voices[319].duration_samples, 0)
        document["voice"].append(copy.deepcopy(document["voice"][0]))
        with self.assertRaises(self.compiler.ScoreError):
            self.compiler.compile_score(document)

    def test_compiler_rejects_unrepresentable_event_and_total_tick_overflow(self):
        document = one_note(ticks_per_quarter=960, tempo_bpm=240)
        document["voice"][0]["beats"] = "65535/960"
        data = self.compiler.compile_score(document)
        self.assertEqual(EVENT.unpack_from(data, HEADER.size)[1], 65535)
        self.assert_wire_matches_decoder(data)
        document["voice"][0]["beats"] = "65536/960"
        with self.assertRaises(self.compiler.ScoreError):
            self.compiler.compile_score(document)
        document = one_note(ticks_per_quarter=24, tempo_bpm=40)
        document["voice"].insert(0, {"note": None, "beats": "4294967295/24"})
        with self.assertRaises(self.compiler.ScoreError):
            self.compiler.compile_score(document)

    def test_minimum_diphthong_budget_does_not_depend_on_vowel_order(self):
        for phones, expected_kinds in ((["AA", "AY"], [1, 1, 8]),
                                       (["AY", "AA"], [1, 8, 1])):
            with self.subTest(phones=phones):
                document = one_note()
                document["voice"][0].update(beats="1/160", phonemes=phones)
                data = self.compiler.compile_score(document)
                events = list(EVENT.iter_unpack(data[HEADER.size:]))
                self.assertEqual([event[1] for event in events], [1, 1, 1])
                self.assertEqual([event[3] for event in events], expected_kinds)
                score = self.assert_wire_matches_decoder(data)
                self.assertEqual((score.voice_count, score.total_samples), (3, 25))

    def test_compiler_rejects_invalid_tempo_pitch_and_fraction(self):
        for options in ({"tempo": 0}, {"tempo": True}, {"transpose": 25}, {"transpose": 24}):
            with self.subTest(options=options), self.assertRaises(self.compiler.ScoreError):
                # C5 + 24 would exceed the supported vocal range.
                document = one_note()
                document["voice"][0]["note"] = "C5"
                self.compiler.compile_score(document, **options)
        for beats in (True, 0, "-1", "1/1000000"):
            with self.subTest(beats=beats), self.assertRaises(self.compiler.ScoreError):
                document = one_note()
                document["voice"][0]["beats"] = beats
                self.compiler.compile_score(document)


if __name__ == "__main__":
    unittest.main(verbosity=2)
