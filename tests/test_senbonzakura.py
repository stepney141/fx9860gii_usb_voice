"""Source-preserving chorus import and continuation through the real C code.

The checks concern timing, pitch, event validation, and signal continuity.
They do not establish Japanese intelligibility or SH4 real-time performance.
"""
from __future__ import annotations

import ctypes
from fractions import Fraction
import importlib.util
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

from test_score import BAD_EVENT, Score, wire_score


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import compile_song
import import_musicxml


class SenbonzakuraTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="calcvoice-chorus-")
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
        cls.lib.song_synth_render.argtypes = [ctypes.POINTER(ctypes.c_int16), ctypes.c_uint]
        cls.lib.song_synth_render.restype = ctypes.c_uint
        cls.mapping = json.loads((ROOT / "songs/senbonzakura_first_chorus_map.json").read_text())
        cls.document, cls.report = import_musicxml.import_excerpt(
            ROOT / "songs/senbonzakura_source.musicxml", cls.mapping)

    def decode(self, data, expected=0):
        encoded = (ctypes.c_uint8 * len(data)).from_buffer_copy(data)
        result = Score()
        self.assertEqual(self.lib.score_decode(encoded, len(data), ctypes.byref(result)), expected)
        return result

    def render(self, score, block=257):
        self.assertEqual(self.lib.song_synth_init(ctypes.byref(score), False), 0)
        result = []
        while len(result) < score.total_samples:
            output = (ctypes.c_int16 * block)()
            count = self.lib.song_synth_render(output, block)
            self.assertGreater(count, 0)
            result.extend(output[:count])
        return result

    def test_import_preserves_every_original_pitch_and_rest_interval(self):
        # Independently read the source, without using the importer timeline.
        root = ET.parse(ROOT / "songs/senbonzakura_source.musicxml").getroot()
        pitch_class = dict(zip("CDEFGAB", (0, 2, 4, 5, 7, 9, 11)))
        source = []
        tick = 0
        for measure in root.find("part").findall("measure"):
            for note in measure.findall("note"):
                end = tick + int(note.findtext("duration"))
                if end > 122640 and tick < 185160:
                    pitch = note.find("pitch")
                    midi = None if pitch is None else ((int(pitch.findtext("octave")) + 1) * 12
                        + pitch_class[pitch.findtext("step")] + int(pitch.findtext("alter", "0")))
                    source.append((max(tick, 122640) - 122640, min(end, 185160) - 122640, midi))
                tick = end
        target = []
        tick = 0
        for item in self.document["voice"]:
            end = tick + int(Fraction(item["beats"]) * 960)
            target.append((tick, end, item["note"]))
            tick = end
        self.assertEqual((len(source), tick), (424, 62520))
        cursor = 0
        for start, end, pitch in source:
            while target[cursor][1] <= start:
                cursor += 1
            i = cursor
            while target[i][0] < end:
                self.assertEqual(target[i][2], pitch, (start, end, target[i]))
                if target[i][1] >= end:
                    break
                i += 1
        self.assertEqual((self.report["midi_min"], self.report["midi_max"]), (56, 74))
        self.assertEqual(self.report["tempo_bpm"], 154)

    def test_complete_requested_reading_and_editorial_boundaries_are_recorded(self):
        expected = ("せんぼんざくらよるにまぎれきみのこえもとどかないよ"
                    "ここわうたげはがねのおりそのだんとーだいでみおろして"
                    "さんぜんせかいとこよのやみなげくうたもきこえないよ"
                    "せいらんのそらはるかかなたそのこーせんじゅーでうちぬいて")
        self.assertEqual(self.report["reading"], expected)
        self.assertEqual(self.report["mora_count"], 103)
        edits = [m for m in self.mapping["moras"] if m["basis"] == "editorial_initial_value"]
        self.assertEqual(len(edits), 10)
        self.assertTrue(all(m["note"] for m in edits))

    def test_reading_map_cannot_silently_apply_to_a_different_source(self):
        changed = dict(self.mapping, source_sha256="0" * 64)
        with self.assertRaisesRegex(compile_song.ScoreError, "SHA-256"):
            import_musicxml.import_excerpt(ROOT / "songs/senbonzakura_source.musicxml", changed)

    def test_generated_json_and_binary_match_included_files_and_decode(self):
        self.assertEqual(self.document, json.loads((ROOT / "songs/senbonzakura_first_chorus.json").read_text()))
        data = compile_song.compile_score(self.document)
        self.assertEqual(data, (ROOT / "demos/SENBON.CV1").read_bytes())
        score = self.decode(data)
        self.assertEqual((len(data), score.voice_count, score.accompaniment_count), (3476, 287, 0))
        self.assertEqual(score.total_samples, 206103)
        self.assertEqual(sum(bool(score.voices[i].reserved) for i in range(score.voice_count)), 107)

    def test_decoder_rejects_invalid_continuation_chains(self):
        aa, iy = compile_song.PHONE_ID["AA"], compile_song.PHONE_ID["IY"]
        valid = [(0, 240, 60, aa, 110, 0, 0), (240, 240, 64, aa, 110, 1, 0)]
        score = self.decode(wire_score(valid))
        self.assertEqual(score.voices[1].reserved, 1)
        invalid = [
            [(0, 480, 60, aa, 110, 1, 0)],
            [valid[0], (241, 239, 64, aa, 110, 1, 0)],
            [valid[0], (240, 240, 64, iy, 110, 1, 0)],
            [valid[0], (240, 240, 64, aa, 110, 2, 0)],
        ]
        for events in invalid:
            with self.subTest(events=events):
                self.decode(wire_score(events), BAD_EVENT)
        self.decode(wire_score([valid[0]], [(0, 240, 48, 0, 50, 1, 0)]), BAD_EVENT)
        score.voices[0].reserved = 1
        self.assertEqual(self.lib.song_synth_init(ctypes.byref(score), False), -1)

    def test_pitch_splits_do_not_retrigger_unvoiced_consonant_envelopes(self):
        for phone in ("K", "CH", "SH"):
            kind = compile_song.PHONE_ID[phone]
            baseline = self.decode(wire_score([(0, 480, 60, kind, 110, 0, 0)], ticks=480))
            split = [(0, 60, 60, kind, 110, 0, 0),
                     (60, 140, 67, kind, 110, 1, 0),
                     (200, 280, 64, kind, 110, 1, 0)]
            continued = self.decode(wire_score(split, ticks=480))
            retriggered = self.decode(wire_score([(*row[:5], 0, 0) for row in split], ticks=480))
            with self.subTest(phone=phone):
                self.assertEqual(self.render(continued), self.render(baseline))
                self.assertNotEqual(self.render(retriggered), self.render(baseline))

    def test_same_pitch_continuation_is_identical_to_one_sustained_vowel(self):
        kind = compile_song.PHONE_ID["JP_A"]
        whole = self.decode(wire_score([(0, 480, 57, kind, 110, 0, 0)], ticks=480))
        split = self.decode(wire_score([(0, 479, 57, kind, 110, 0, 0),
                                       (479, 1, 57, kind, 110, 1, 0)], ticks=480))
        self.assertEqual(self.render(whole), self.render(split))

    def test_compiler_rejects_invalid_continuation_inputs(self):
        def document(voice):
            return {"voice": voice, "tempo_bpm": 120, "tail_beats": 0}
        a = {"note": "A3", "beats": 1, "phonemes": ["JP_A"]}
        bad = [
            [{**a, "continuation": True}],
            [a, {"note": None, "beats": 1}, {**a, "continuation": True}],
            [a, {**a, "phonemes": ["JP_I"], "continuation": True}],
            [a, {**a, "phonemes": ["K", "JP_A"], "continuation": True}],
            [a, {**a, "continuation": 1}],
        ]
        for voice in bad:
            with self.subTest(voice=voice):
                with self.assertRaises(compile_song.ScoreError):
                    compile_song.compile_score(document(voice))
        changed = self.decode(compile_song.compile_score(document([
            {"note": "A3", "beats": 1, "kana": "か"},
            {"note": "C4", "beats": 1, "kana": "ー"},
        ])))
        self.assertEqual(changed.voices[2].reserved, 1)

    def test_complete_chorus_is_bounded_and_independent_of_render_block_size(self):
        score = self.decode(compile_song.compile_score(self.document))
        whole = self.render(score, block=score.total_samples)
        self.assertEqual(whole, self.render(score, block=137))
        self.assertGreater(max(map(abs, whole)), 100)
        self.assertLess(max(map(abs, whole)), 31000)
        self.assertFalse(any(whole[202987:]), "The last beat is silence, not more lyrics")


if __name__ == "__main__":
    unittest.main()
