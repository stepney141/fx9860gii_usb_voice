"""Portable C song synthesis checks. No calculator or audio device is used."""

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
PEAK_BOUND = 31000
PHONES = "SIL AA AE AH AO EH ER IH IY UH UW B D G P T K M N NG L R W Y F V TH DH S Z SH ZH HH CH JH".split()
PHONE = {name: index for index, name in enumerate(PHONES)}


class VoiceEvent(ctypes.Structure):
    _fields_ = [
        ("start_sample", ctypes.c_uint32), ("duration_samples", ctypes.c_uint32),
        ("pitch_millihz", ctypes.c_uint32), ("phoneme", ctypes.c_uint8),
        ("velocity", ctypes.c_uint8), ("reserved", ctypes.c_uint16),
    ]


class AccompEvent(ctypes.Structure):
    _fields_ = [
        ("start_sample", ctypes.c_uint32), ("duration_samples", ctypes.c_uint32),
        ("pitch_millihz", ctypes.c_uint32), ("channel", ctypes.c_uint8),
        ("velocity", ctypes.c_uint8), ("reserved", ctypes.c_uint16),
    ]


class Score(ctypes.Structure):
    _fields_ = [
        ("total_samples", ctypes.c_uint32), ("voice_count", ctypes.c_uint16),
        ("accompaniment_count", ctypes.c_uint16), ("voices", VoiceEvent * 320),
        ("accompaniment", AccompEvent * 256),
    ]


def make_score(total, voices=(), accompaniment=()):
    score = Score()
    score.total_samples = total
    score.voice_count = len(voices)
    score.accompaniment_count = len(accompaniment)
    for i, (start, duration, pitch, phone, velocity) in enumerate(voices):
        score.voices[i] = VoiceEvent(start, duration, pitch, PHONE[phone], velocity, 0)
    for i, (start, duration, pitch, channel, velocity) in enumerate(accompaniment):
        score.accompaniment[i] = AccompEvent(start, duration, pitch, channel, velocity, 0)
    return score


def rms(samples):
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


def tone_magnitude(samples, frequency):
    """Projection onto one frequency; enough to detect an unwanted partial."""
    angle = 2 * math.pi * frequency / RATE
    real = sum(sample * math.cos(angle * i) for i, sample in enumerate(samples))
    imaginary = sum(sample * math.sin(angle * i) for i, sample in enumerate(samples))
    return math.hypot(real, imaginary) / len(samples)


class SongSynthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="calcvoice-song-")
        cls.work = Path(cls.temp.name)
        compiler = shlex.split(os.environ.get("CC", "cc"))
        base = compiler + [
            "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
            "-I", str(ROOT / "calculator"), str(ROOT / "calculator/song_synth.c"),
            str(ROOT / "calculator/score.c"),
        ]
        shared = cls.work / "song.so"
        subprocess.run(base + ["-shared", "-fPIC", "-o", str(shared)], check=True)
        cls.renderer = cls.work / "render_song"
        subprocess.run(base + [str(ROOT / "tests/render_song.c"), "-o", str(cls.renderer)], check=True)
        cls.lib = ctypes.CDLL(str(shared))
        cls.lib.song_synth_init.argtypes = [ctypes.POINTER(Score), ctypes.c_bool]
        cls.lib.song_synth_init.restype = ctypes.c_int
        cls.lib.song_synth_render.argtypes = [ctypes.POINTER(ctypes.c_int16), ctypes.c_uint]
        cls.lib.song_synth_render.restype = ctypes.c_uint
        cls.lib.song_synth_position.argtypes = []
        cls.lib.song_synth_position.restype = ctypes.c_uint32
        cls.lib.song_synth_set_accompaniment.argtypes = [ctypes.c_bool]
        cls.lib.song_synth_set_accompaniment.restype = None
        cls.lib.song_synth_set_voice.argtypes = [ctypes.c_bool]
        cls.lib.song_synth_set_voice.restype = None
        cls.lib.song_synth_accompaniment_peak.argtypes = []
        cls.lib.song_synth_accompaniment_peak.restype = ctypes.c_uint16
        cls.lib.score_decode.argtypes = [ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t, ctypes.POINTER(Score)]
        cls.lib.score_decode.restype = ctypes.c_int

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def initialize(self, score, accompaniment=False):
        self.assertEqual(self.lib.song_synth_init(ctypes.byref(score), accompaniment), 0)

    def samples(self, capacity):
        data = (ctypes.c_int16 * capacity)()
        count = self.lib.song_synth_render(data, capacity)
        return list(data[:count])

    def render(self, score, accompaniment=False):
        self.initialize(score, accompaniment)
        return self.samples(score.total_samples)

    def daisy_score(self):
        data = (ROOT / "demos/DAISY.CV1").read_bytes()
        encoded = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
        score = Score()
        self.assertEqual(self.lib.score_decode(encoded, len(data), ctypes.byref(score)), 0)
        return score

    def test_all_phonemes_are_finite_bounded_and_non_silent_except_sil(self):
        signatures = {}
        for phone in PHONES:
            with self.subTest(phone=phone):
                score = make_score(2400, [(0, 2400, 220000, phone, 127)])
                samples = self.render(score)
                self.assertEqual(len(samples), 2400)
                self.assertLessEqual(max(map(abs, samples)), 20000)
                self.assertEqual(samples[0], 0)
                self.assertEqual(samples[-1], 0)
                if phone == "SIL":
                    self.assertFalse(any(samples))
                else:
                    self.assertGreater(max(map(abs, samples)), 50)
                    signatures[phone] = tuple(samples)
        self.assertNotEqual(signatures["AA"], signatures["IY"])
        self.assertNotEqual(signatures["AA"], signatures["UW"])
        self.assertNotEqual(signatures["S"], signatures["SH"])
        self.assertNotEqual(signatures["S"], signatures["Z"])

    def test_formant_bands_follow_vowel_at_two_pitches(self):
        # Measure a harmonic near each vowel's F1 and F2. Short windows
        # tolerate the 5 Hz vibrato; skip the attack and release.
        for pitch in (125, 150):
            spectra = {}
            for phone in ("AA", "IY"):
                score = make_score(2400, [(0, 2400, pitch * 1000, phone, 127)])
                signal = self.render(score)[320:1920]
                for center in (280, 700, 1100, 2250):
                    frequency = round(center / pitch) * pitch
                    spectra[phone, center] = sum(
                        tone_magnitude(signal[i:i + 200], frequency)
                        for i in range(0, len(signal), 200)
                    )
            for center, stronger, weaker in ((280, "IY", "AA"), (700, "AA", "IY"),
                                             (1100, "AA", "IY"), (2250, "IY", "AA")):
                with self.subTest(pitch=pitch, center=center):
                    self.assertGreater(spectra[stronger, center], 2 * spectra[weaker, center])

    def test_unvoiced_stops_have_closure_before_their_bursts(self):
        for phone in ("P", "T", "K"):
            with self.subTest(phone=phone):
                signal = self.render(make_score(800, [(0, 800, 220000, phone, 127)]))
                self.assertFalse(any(signal[:720]))
                self.assertGreater(max(map(abs, signal[720:])), 50)
        affricate = self.render(make_score(900, [(0, 900, 220000, "CH", 127)]))
        self.assertFalse(any(affricate[:300]))
        self.assertTrue(any(affricate[300:]))

    def test_score_gaps_duration_and_terminal_render(self):
        score = make_score(4000, [
            (300, 900, 220000, "AA", 127), (1800, 900, 246942, "IY", 127),
        ])
        self.initialize(score)
        data = (ctypes.c_int16 * 4500)(*([12345] * 4500))
        self.assertEqual(self.lib.song_synth_render(data, 4500), 4000)
        self.assertEqual(list(data[4000:]), [12345] * 500)
        for start, end in ((0, 300), (1200, 1800), (2700, 4000)):
            self.assertFalse(any(data[start:end]))
        self.assertEqual(data[1199], 0)
        self.assertEqual(data[2699], 0)
        self.assertEqual(self.lib.song_synth_position(), 4000)
        self.assertEqual(self.lib.song_synth_render(data, 4500), 0)

    def test_chunk_sizes_do_not_change_voice_noise_or_accompaniment(self):
        voices = [
            (0, 240, 220000, "D", 110), (240, 1200, 220000, "EH", 115),
            (1440, 400, 220000, "IY", 110), (1840, 320, 246942, "Z", 110),
            (2160, 1000, 246942, "IY", 115), (3160, 280, 220000, "SIL", 100),
            (3440, 800, 195998, "M", 110), (4240, 1600, 195998, "AH", 115),
        ]
        accompaniment = [
            (0, 1800, 110000, 0, 127), (700, 1600, 261626, 1, 127),
            (700, 1600, 329628, 2, 127), (3000, 1800, 146832, 0, 100),
        ]
        score = make_score(6400, voices, accompaniment)
        reference = self.render(score, True)
        self.initialize(score, True)
        actual = []
        chunks = [1, 17, 256, 1023, 3, 131]
        index = 0
        while len(actual) < score.total_samples:
            actual.extend(self.samples(chunks[index % len(chunks)]))
            index += 1
        self.assertEqual(actual, reference)
        self.assertLessEqual(max(map(abs, actual)), PEAK_BOUND)

    def test_accompaniment_toggle_keeps_timing_and_reaches_silence(self):
        score = make_score(8000, accompaniment=[
            (0, 8000, 110000, 0, 127), (0, 8000, 261626, 1, 127),
            (0, 8000, 329628, 2, 127),
        ])
        reference = self.render(score, True)
        self.assertGreater(rms(reference), 100, "A silent reference must not pass the toggle test")
        self.initialize(score, False)
        self.assertFalse(any(self.samples(2000)))
        self.lib.song_synth_set_accompaniment(True)
        enabled = self.samples(2000)
        self.assertEqual(enabled[160:], reference[2160:4000])
        self.lib.song_synth_set_accompaniment(False)
        disabled = self.samples(2000)
        self.assertFalse(any(disabled[160:]))
        self.assertEqual(self.lib.song_synth_position(), 6000)

    def test_each_accompaniment_channel_is_audible_bounded_and_silent_when_disabled(self):
        for channel in range(3):
            for pitch in (440000, 1900000):
                with self.subTest(channel=channel, pitch=pitch):
                    score = make_score(4000, accompaniment=[(0, 4000, pitch, channel, 127)])
                    enabled = self.render(score, True)
                    peak = max(map(abs, enabled))
                    self.assertGreater(rms(enabled), 100)
                    self.assertGreater(peak, 100)
                    self.assertLessEqual(peak, PEAK_BOUND)
                    self.assertEqual(self.lib.song_synth_accompaniment_peak(), peak)
                    if pitch == 1900000:
                        # At 1.9 kHz, 2f exceeds 3.6 kHz and 4f would alias
                        # to 400 Hz. Neither should be an audible partial.
                        fundamental = tone_magnitude(enabled, 1900)
                        self.assertLess(tone_magnitude(enabled, 3800), fundamental * 0.05)
                        self.assertLess(tone_magnitude(enabled, 400), fundamental * 0.05)
                    disabled = self.render(score, False)
                    self.assertFalse(any(disabled))
                    self.assertEqual(self.lib.song_synth_accompaniment_peak(), 0)

        # Exercise full velocity with all three channels, a vowel and a
        # voiced/noisy consonant, rather than only the quieter shipped score.
        loud = make_score(8000, [
            (0, 4000, 220000, "AA", 127), (4000, 4000, 220000, "ZH", 127),
        ], [
            (0, 8000, 110000, 0, 127), (0, 8000, 220000, 1, 127),
            (0, 8000, 330000, 2, 127),
        ])
        mixed = self.render(loud, True)
        self.assertLessEqual(max(map(abs, mixed)), PEAK_BOUND)
        self.assertGreater(self.lib.song_synth_accompaniment_peak(), 100)

    def test_daisy_backing_is_the_nonzero_mix_difference_at_the_intended_level(self):
        score = self.daisy_score()
        voice = self.render(score, False)
        self.assertEqual(self.lib.song_synth_accompaniment_peak(), 0)
        mixed = self.render(score, True)
        reported_peak = self.lib.song_synth_accompaniment_peak()
        self.initialize(score, True)
        self.lib.song_synth_set_voice(False)  # At position zero this is immediate.
        backing = self.samples(score.total_samples)
        self.assertEqual([m - v for m, v in zip(mixed, voice)], backing)
        self.assertGreater(rms(backing), 100, "The shipped accompaniment must not be silent")
        self.assertEqual(reported_peak, max(map(abs, backing)))
        self.assertEqual(self.lib.song_synth_accompaniment_peak(), reported_peak)
        ratio_db = 20 * math.log10(rms(backing) / rms(voice))
        self.assertGreaterEqual(ratio_db, -15)
        self.assertLessEqual(ratio_db, -8)
        self.assertLessEqual(max(map(abs, mixed)), PEAK_BOUND)

        # An independently suppressed voice must agree with the new mute API.
        no_voice = Score.from_buffer_copy(bytes(score))
        no_voice.voice_count = 0
        self.assertEqual(self.render(no_voice, True), backing)

    def test_voice_mute_preserves_phoneme_noise_state_time_and_gain_recovery(self):
        phones = ("AA", "S", "Z", "IY", "SH", "M", "AE", "AH")
        score = make_score(12000, [
            (i * 1500, 1500, 220000, phone, 110) for i, phone in enumerate(phones)
        ], [
            (0, 12000, 110000, 0, 100), (0, 12000, 261626, 1, 100),
            (0, 12000, 329628, 2, 100),
        ])
        reference = self.render(score, True)
        self.initialize(score, True)
        self.lib.song_synth_set_voice(False)
        backing = self.samples(score.total_samples)
        self.assertNotEqual(reference, backing)

        self.initialize(score, True)
        self.assertEqual(self.samples(2000), reference[:2000])
        self.lib.song_synth_set_voice(False)
        fading = self.samples(2000)
        self.assertEqual(fading[160:], backing[2160:4000])
        self.assertEqual(self.samples(2000), backing[4000:6000])
        self.lib.song_synth_set_voice(True)
        restored = self.samples(2000)
        self.assertEqual(restored[160:], reference[6160:8000])
        self.assertNotEqual(restored[160:], backing[6160:8000])
        self.assertEqual(self.lib.song_synth_position(), 8000)

    def test_bad_scores_are_rejected_without_advancing(self):
        invalid = []
        score = make_score(1000, [(0, 1000, 220000, "AA", 128)])
        invalid.append(score)
        invalid.append(make_score(1000, [(0, 1001, 220000, "AA", 100)]))
        invalid.append(make_score(1000, [(0, 800, 220000, "AA", 100), (500, 500, 220000, "IY", 100)]))
        invalid.append(make_score(1000, accompaniment=[(0, 1000, 110000, 3, 100)]))
        score = make_score(1000, [(0, 1000, 220000, "AA", 100)])
        score.voices[0].phoneme = 255  # Outside both English and appended Japanese IDs.
        invalid.append(score)
        for score in invalid:
            with self.subTest(score=score):
                self.assertNotEqual(self.lib.song_synth_init(ctypes.byref(score), True), 0)
                self.assertEqual(self.samples(10), [])
                self.assertEqual(self.lib.song_synth_position(), 0)

    def test_daisy_binary_decodes_and_host_renderer_writes_complete_wav(self):
        path = ROOT / "demos/DAISY.CV1"
        score = self.daisy_score()
        output = self.work / "daisy.wav"
        subprocess.run([str(self.renderer), str(path), str(output), "1"], check=True)
        with wave.open(str(output), "rb") as wav:
            self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, RATE))
            self.assertEqual(wav.getnframes(), score.total_samples)
            signal = array.array("h", wav.readframes(wav.getnframes()))
        if sys.byteorder != "little":
            signal.byteswap()
        self.assertLessEqual(max(map(abs, signal)), PEAK_BOUND)
        self.assertGreater(math.sqrt(sum(sample * sample for sample in signal) / len(signal)), 200)
        self.assertFalse(any(signal[-100:]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
