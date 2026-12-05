#!/usr/bin/env python3
"""Compile and check the portable C synth on the host, without USB or gint.

This verifies arithmetic, the reference tone, rendering continuity and modes.
It does not measure calculator CPU time, USB throughput or hardware audio.
Only Python's standard library and a C99 compiler are needed.
"""
import array
import ctypes
import math
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
RATE = 8000


class SynthTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="fx9860-synth-")
        cls.work = Path(cls.temp.name)
        compiler = shlex.split(os.environ.get("CC", "cc"))
        base = compiler + [
            "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
            "-I", str(ROOT / "calculator"), str(ROOT / "calculator/synth.c"),
        ]
        cls.renderer = cls.work / "render_synth"
        subprocess.run(base + [
            str(ROOT / "tests/render_synth.c"), "-o", str(cls.renderer),
        ], check=True)
        shared = cls.work / "synth.so"
        subprocess.run(base + ["-shared", "-fPIC", "-o", str(shared)], check=True)
        cls.lib = ctypes.CDLL(str(shared))
        cls.lib.synth_init.argtypes = [ctypes.c_uint]
        cls.lib.synth_init.restype = None
        cls.lib.synth_set_mode.argtypes = [ctypes.c_uint]
        cls.lib.synth_set_mode.restype = None
        cls.lib.synth_render.argtypes = [
            ctypes.POINTER(ctypes.c_int16), ctypes.c_uint,
        ]
        cls.lib.synth_render.restype = None

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def samples(self, count):
        data = (ctypes.c_int16 * count)()
        self.lib.synth_render(data, count)
        return list(data)

    def render(self, mode, count):
        self.lib.synth_init(mode)
        return self.samples(count)

    def test_reference_tone_frequency_and_wav_format(self):
        path = self.work / "tone.wav"
        subprocess.run([str(self.renderer), str(path), "0", "1"], check=True)
        with wave.open(str(path), "rb") as audio:
            self.assertEqual(
                (audio.getnchannels(), audio.getsampwidth(),
                 audio.getframerate(), audio.getnframes()),
                (1, 2, RATE, RATE),
            )
            signal = array.array("h", audio.readframes(RATE))
            if sys.byteorder != "little":
                signal.byteswap()
        self.assertEqual(signal[0], 0)
        crossings = [
            i - 1 + (-signal[i - 1]) / (signal[i] - signal[i - 1])
            for i in range(801, 7200)
            if signal[i - 1] <= 0 < signal[i]
        ]
        frequency = (len(crossings) - 1) * RATE / (crossings[-1] - crossings[0])
        self.assertAlmostEqual(frequency, 440.0, delta=0.1)
        self.assertLessEqual(max(map(abs, signal)), 8000)

    def test_all_modes_are_bounded_non_silent_and_distinct(self):
        signals = [self.render(mode, 5 * RATE) for mode in range(3)]
        for signal in signals:
            self.assertLessEqual(max(map(abs, signal)), 12000)
            self.assertLess(max(map(abs, signal)), 20000)
            rms = math.sqrt(sum(x * x for x in signal) / len(signal))
            self.assertGreater(rms, 300.0)
            self.assertLess(abs(sum(signal) / len(signal)), 200.0)
        self.assertNotEqual(signals[0], signals[1])
        self.assertNotEqual(signals[0], signals[2])
        self.assertNotEqual(signals[1], signals[2])
        # The melody's later notes must differ from a held /a/.
        difference = math.sqrt(
            sum((a - b) ** 2 for a, b in zip(signals[1][4000:], signals[2][4000:]))
            / (len(signals[1]) - 4000)
        )
        self.assertGreater(difference, 500.0)

    def test_chunk_boundaries_do_not_change_the_audio(self):
        reference = self.render(1, 12000)
        self.lib.synth_init(1)
        result = []
        chunks = [1, 17, 128, 511, 3, 256]
        i = 0
        while len(result) < len(reference):
            count = min(chunks[i % len(chunks)], len(reference) - len(result))
            result.extend(self.samples(count))
            i += 1
        self.assertEqual(result, reference)

    def test_mode_switch_fades_then_starts_the_requested_voice(self):
        reference = self.render(2, 2000)
        self.lib.synth_init(0)
        self.samples(1000)
        self.lib.synth_set_mode(2)
        switched = self.samples(2160)
        self.assertLessEqual(max(map(abs, switched)), 12000)
        self.assertLess(abs(switched[159]), 60)
        self.assertEqual(switched[160:], reference)

    def test_note_envelopes_are_silent_at_boundaries(self):
        melody = self.render(1, 7201)
        for boundary in (0, 3599, 3600, 7199, 7200):
            self.assertEqual(melody[boundary], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
