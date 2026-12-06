"""Japanese input through the real C decoder and synthesizer.

These are signal/format tests, not a listening test or hardware verification.
Legacy hashes were measured before this extension from the original project.
"""
from __future__ import annotations

import array
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

from test_score import Score

ROOT = Path(__file__).resolve().parents[1]
LEGACY_SCORE_SHA256 = "1163ecb65c14bded3ee7596e227d4b720d0f582225fdaa2f69e70f15ad54a2a0"
LEGACY_PCM_SHA256 = {
    False: "5f020398fe4a7aac37e3af8746deee649a07c321f15f09c45965ce420c31f6ff",
    True: "e44a3304b0d3e5cec45bd5581e19186acc7e1fc99c3ec922622ccfca5e35636d",
}
LEGACY_PHONES = "SIL AA AE AH AO EH ER IH IY UH UW B D G P T K M N NG L R W Y F V TH DH S Z SH ZH HH CH JH".split()


def note(kana, beats=1, pitch="A3"):
    return {"note": pitch, "beats": beats, "kana": kana}


def document(voice):
    return {"tempo_bpm": 120, "ticks_per_quarter": 480, "tail_beats": 0, "voice": voice}


class JapaneseScoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="calcvoice-japanese-")
        cls.addClassCleanup(cls.temp.cleanup)
        shared = Path(cls.temp.name) / "song.so"
        subprocess.run(shlex.split(os.environ.get("CC", "cc")) + [
            "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-pedantic",
            "-shared", "-fPIC", str(ROOT / "calculator/song_synth.c"),
            str(ROOT / "calculator/score.c"), "-o", str(shared),
        ], check=True)
        cls.lib = ctypes.CDLL(str(shared))
        cls.lib.score_decode.argtypes = [ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t,
                                        ctypes.POINTER(Score)]
        cls.lib.score_decode.restype = ctypes.c_int
        cls.lib.song_synth_init.argtypes = [ctypes.POINTER(Score), ctypes.c_bool]
        cls.lib.song_synth_init.restype = ctypes.c_int
        cls.lib.song_synth_init_engine.argtypes = [ctypes.POINTER(Score), ctypes.c_bool, ctypes.c_int]
        cls.lib.song_synth_render.argtypes = [ctypes.POINTER(ctypes.c_int16), ctypes.c_uint]
        cls.lib.song_synth_render.restype = ctypes.c_uint
        spec = importlib.util.spec_from_file_location("japanese_score_compiler", ROOT / "tools/compile_song.py")
        cls.compiler = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.compiler)

    def decode(self, data):
        encoded = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
        score = Score()
        self.assertEqual(self.lib.score_decode(encoded, len(data), ctypes.byref(score)), 0)
        return score

    def compile(self, source):
        return self.decode(self.compiler.compile_score(source))

    def render(self, score, accompaniment=False, chunks=None, additive=False):
        if additive:
            self.assertEqual(self.lib.song_synth_init_engine(ctypes.byref(score), accompaniment, 1), 0)
        else:
            self.assertEqual(self.lib.song_synth_init(ctypes.byref(score), accompaniment), 0)
        signal = []
        index = 0
        while len(signal) < score.total_samples:
            size = chunks[index % len(chunks)] if chunks else score.total_samples
            output = (ctypes.c_int16 * size)()
            count = self.lib.song_synth_render(output, size)
            self.assertGreater(count, 0)
            signal.extend(output[:count])
            index += 1
        self.assertLessEqual(max(map(abs, signal), default=0), 31000)
        return signal

    def phone_names(self, score):
        return [self.compiler.PHONEMES[score.voices[i].phoneme] for i in range(score.voice_count)]

    def test_daisy_at_original_tempo_retains_legacy_binary_and_pcm(self):
        self.assertEqual(self.compiler.PHONEMES[:len(LEGACY_PHONES)], LEGACY_PHONES)
        source = json.loads((ROOT / "songs/daisy_bell.json").read_text(encoding="utf-8"))
        data = self.compiler.compile_score(source, tempo=120)
        self.assertEqual(hashlib.sha256(data).hexdigest(), LEGACY_SCORE_SHA256)
        score = self.decode(data)
        self.assertEqual(score.total_samples, 388000)
        for accompaniment, digest in LEGACY_PCM_SHA256.items():
            with self.subTest(accompaniment=accompaniment):
                pcm = array.array("h", self.render(score, accompaniment, additive=True))
                if sys.byteorder != "little":
                    pcm.byteswap()
                self.assertEqual(hashlib.sha256(pcm.tobytes()).hexdigest(), digest)

    def test_five_japanese_vowels_use_distinct_nonzero_spectra(self):
        signatures = []
        for kana, phone in zip("あいうえお", ("JP_A", "JP_I", "JP_U", "JP_E", "JP_O")):
            with self.subTest(kana=kana):
                score = self.compile(document([note(kana)]))
                self.assertEqual(self.phone_names(score), [phone])
                signal = self.render(score)
                self.assertGreater(max(map(abs, signal)), 100)
                signatures.append(tuple(signal))
        self.assertEqual(len(set(signatures)), 5)
        # Japanese u is not an alias to the existing English UW waveform.
        english_u = self.compile(document([{"note": "A3", "beats": 1, "phonemes": ["UW"]}]))
        self.assertNotEqual(signatures[2], tuple(self.render(english_u)))

    def test_katakana_and_composed_dakuten_match_hiragana(self):
        reference = self.compiler.compile_score(document([note("ぎゃ")]))
        for spelling in ("ギャ", "ｷﾞｬ", "き\u3099ゃ"):
            with self.subTest(spelling=spelling):
                self.assertEqual(self.compiler.compile_score(document([note(spelling)])), reference)

    def test_yoon_and_consonant_sequences_fit_one_mora(self):
        for kana, expected in {
            "きゃ": ["K", "Y", "JP_A"], "しゃ": ["SH", "JP_A"],
            "にゅ": ["N", "Y", "JP_U"], "りょ": ["JP_R", "Y", "JP_O"],
            "つ": ["T", "S", "JP_U"], "ふ": ["F", "JP_U"],
        }.items():
            with self.subTest(kana=kana):
                score = self.compile(document([note(kana)]))
                self.assertEqual(self.phone_names(score), expected)
                self.assertEqual(sum(score.voices[i].duration_samples for i in range(score.voice_count)), 4000)
                self.assertGreater(max(map(abs, self.render(score))), 100)

    def test_same_pitch_long_mark_is_identical_to_a_sustained_vowel(self):
        split = self.compiler.compile_score(document([note("あ"), note("ー", 2)]))
        held = self.compiler.compile_score(document([note("あ", 3)]))
        self.assertEqual(split, held)
        score = self.decode(split)
        self.assertEqual((score.voice_count, score.total_samples), (1, 12000))
        signal = self.render(score)
        self.assertTrue(any(signal[3900:4100]))
        self.assertEqual(signal, self.render(self.decode(held)))

    def test_long_mark_repeats_only_vowel_at_a_new_pitch(self):
        score = self.compile(document([note("か"), note("ー", pitch="C4")]))
        self.assertEqual(self.phone_names(score), ["K", "JP_A", "JP_A"])
        self.assertEqual(score.voices[2].start_sample, 4000)
        self.assertEqual(score.voices[2].pitch_millihz, 261626)
        self.assertEqual(score.total_samples, 8000)
        self.assertTrue(any(self.render(score)[4000:]))

    def test_closure_and_rests_are_silent_while_nasal_is_voiced(self):
        score = self.compile(document([
            note("か"), note("っ"), note("か"), note("ん"),
            {"note": None, "beats": 1},
        ]))
        signal = self.render(score)
        self.assertTrue(any(signal[:4000]))
        self.assertFalse(any(signal[4000:8000]), "The sokuon approximation is a full closure")
        self.assertTrue(any(signal[8000:12000]))
        self.assertGreater(max(map(abs, signal[12000:16000])), 50)
        self.assertFalse(any(signal[16000:20000]))

    def test_explicit_japanese_phonemes_match_kana_input(self):
        kana = document([note("ら"), note("ん"), note("っ"), note("か")])
        explicit = document([
            {"note": "A3", "beats": 1, "phonemes": ["JP_R", "JP_A"]},
            {"note": "A3", "beats": 1, "phonemes": ["JP_N"]},
            {"note": "A3", "beats": 1, "phonemes": ["JP_Q"]},
            {"note": "A3", "beats": 1, "phonemes": ["K", "JP_A"]},
        ])
        self.assertEqual(self.compiler.compile_score(kana), self.compiler.compile_score(explicit))

    def test_supported_morae_decode_and_generate_sound_except_closure(self):
        for kana in self.compiler.JAPANESE_MORAE:
            with self.subTest(kana=kana):
                score = self.compile(document([note(kana), note("か")] if kana == "っ" else [note(kana)]))
                signal = self.render(score)
                if kana == "っ":
                    self.assertEqual(len(signal), 8000)
                    self.assertFalse(any(signal[:4000]))
                    self.assertTrue(any(signal[4000:]))
                else:
                    self.assertEqual(len(signal), 4000)
                    self.assertGreater(max(map(abs, signal)), 50)

    def test_ambiguous_or_unsupported_inputs_are_rejected(self):
        invalid = [
            document([note("こんにちは")]), document([note("歌")]),
            document([note("ka")]), document([note("あー")]),
            document([note("ぁ")]), document([note("ー")]),
            document([note("あ"), {"note": None, "beats": 1}, note("ー")]),
            document([note("ん"), note("ー")]),
            document([note("っ"), note("ー")]),
            document([note("っ"), note("さ")]),
            document([note("っ"), note("しゃ")]),
            document([note("っ"), note("あ")]),
            document([note("っ")]),
            document([{"note": "A3", "beats": 1, "phonemes": ["AA"]}, note("ー")]),
            document([{"note": "A3", "beats": 1, "kana": "あ", "phonemes": ["JP_A"]}]),
            document([{"note": None, "beats": 1, "kana": "あ"}]),
        ]
        for source in invalid:
            with self.subTest(source=source):
                with self.assertRaises(self.compiler.ScoreError):
                    self.compiler.compile_score(source)

    def test_long_marks_keep_event_and_score_limits(self):
        too_long = document([note("あ", 100), note("ー", 100)])
        with self.assertRaises(self.compiler.ScoreError):
            self.compiler.compile_score(too_long)
        too_many = document([note("きゃ") for _ in range(107)])
        with self.assertRaises(self.compiler.ScoreError):
            self.compiler.compile_score(too_many)

    def test_voice_only_has_no_three_four_meter_constraint(self):
        # Four-beat phrases and arbitrary note durations need no accompaniment.
        score = self.compile(document([note("あ", "3/2"), note("い", "1/2"),
                                       note("う"), note("え")]))
        self.assertEqual(score.total_samples, 16000)
        self.assertEqual(score.accompaniment_count, 0)
        self.assertGreater(max(map(abs, self.render(score))), 100)

    def test_original_diagnostic_is_independent_of_render_block_size(self):
        source = json.loads((ROOT / "songs/japanese_diagnostic.json").read_text(encoding="utf-8"))
        score = self.compile(source)
        self.assertEqual(score.total_samples, 104000)
        whole = self.render(score)
        self.assertEqual(whole, self.render(score, chunks=[1, 17, 256, 1023, 3]))
        self.assertFalse(any(whole[-4000:]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
