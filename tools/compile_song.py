#!/usr/bin/env python3
"""Compile note/phoneme/accompaniment JSON to a small calculator score.

No PCM, waveform synthesis, recorded audio or speech engine is used here.
The calculator generates the samples from the resulting event parameters.
"""
from __future__ import annotations

import argparse
from fractions import Fraction
import json
from pathlib import Path
import re
import struct
import sys
import unicodedata
import zlib

SAMPLE_RATE = 8000
MAX_VOICE_EVENTS = 320
VOICE_CONTINUATION = 1
HEADER = struct.Struct("<8sHHHHHHIII")
EVENT = struct.Struct("<IHBBBBH")
PHONEMES = (
    "SIL AA AE AH AO EH ER IH IY UH UW B D G P T K M N NG L R W Y "
    "F V TH DH S Z SH ZH HH CH JH "
    "JP_A JP_I JP_U JP_E JP_O JP_N JP_R JP_Q"
).split()
PHONE_ID = {name: i for i, name in enumerate(PHONEMES)}
JP_VOWELS = set("JP_A JP_I JP_U JP_E JP_O".split())
VOWELS = set("AA AE AH AO EH ER IH IY UH UW".split()) | JP_VOWELS
DIPHTHONGS = {"EY": ("EH", "IY"), "AY": ("AA", "IY"),
              "OW": ("AO", "UW"), "AW": ("AA", "UW"), "OY": ("AO", "IY")}
PITCH_CLASS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


class ScoreError(ValueError):
    pass


def japanese_mora_table() -> dict[str, tuple[str, ...]]:
    """Explicit spelling-to-phone rules, not a Japanese reading/TTS engine.

    Japanese vowels, moraic nasal, short r and closure have dedicated IDs.
    Other consonants share the existing approximate synthesis models.
    """
    result = {kana: (phone,) for kana, phone in
              zip("あいうえお", ("JP_A", "JP_I", "JP_U", "JP_E", "JP_O"))}
    rows = (
        ("かきくけこ", "K"), ("がぎぐげご", "G"),
        ("さしすせそ", "S"), ("ざじずぜぞ", "Z"),
        ("たちつてと", "T"), ("だぢづでど", "D"),
        ("なにぬねの", "N"), ("はひふへほ", "HH"),
        ("ばびぶべぼ", "B"), ("ぱぴぷぺぽ", "P"),
        ("まみむめも", "M"), ("らりるれろ", "JP_R"),
    )
    for kana_row, consonant in rows:
        for kana, vowel in zip(kana_row, ("JP_A", "JP_I", "JP_U", "JP_E", "JP_O")):
            result[kana] = (consonant, vowel)
    result.update({
        "し": ("SH", "JP_I"), "じ": ("JH", "JP_I"),
        "ち": ("CH", "JP_I"), "つ": ("T", "S", "JP_U"),
        "ぢ": ("JH", "JP_I"), "づ": ("Z", "JP_U"),
        "ひ": ("HH", "Y", "JP_I"), "ふ": ("F", "JP_U"),
        "や": ("Y", "JP_A"), "ゆ": ("Y", "JP_U"), "よ": ("Y", "JP_O"),
        "わ": ("W", "JP_A"), "を": ("JP_O",),
        "ん": ("JP_N",), "っ": ("JP_Q",),
    })
    # One mora per note: a base kana plus small ya/yu/yo stays on one note.
    for base in ("き", "ぎ", "し", "じ", "ち", "ぢ", "に", "ひ", "び", "ぴ", "み", "り"):
        onset = result[base][:-1]
        if base not in ("し", "じ", "ち", "ぢ", "ひ"):
            onset += ("Y",)
        for small, vowel in (("ゃ", "JP_A"), ("ゅ", "JP_U"), ("ょ", "JP_O")):
            result[base + small] = onset + (vowel,)
    return result


JAPANESE_MORAE = japanese_mora_table()


def kana_phones(kana, previous_vowel: str | None) -> tuple[list[str], bool]:
    if not isinstance(kana, str) or not kana:
        raise ScoreError("kana must contain one explicitly assigned Japanese mora")
    normalized = unicodedata.normalize("NFKC", kana)
    normalized = "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c
                         for c in normalized)
    if normalized == "ー":
        if previous_vowel not in JP_VOWELS:
            raise ScoreError("A long mark ー needs a preceding Japanese vowel without a rest")
        return [previous_vowel], True
    if normalized not in JAPANESE_MORAE:
        raise ScoreError(
            f"Unsupported kana {kana!r}; assign one mora per note, e.g. か, きゃ, ん, っ, ー; "
            "use explicit phonemes for other sounds")
    return list(JAPANESE_MORAE[normalized]), False


def integer(value, name: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ScoreError(f"{name} must be an integer in [{low}, {high}]")
    return value


def ticks_for(value, tpq: int, name: str, *, zero=False) -> int:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ScoreError(f"{name} must be an integer or a fraction string such as '3/2'")
    try:
        ticks = Fraction(value) * tpq
    except (ValueError, ZeroDivisionError) as exc:
        raise ScoreError(f"Invalid {name}: {value!r}") from exc
    if ticks.denominator != 1 or ticks < (0 if zero else 1):
        raise ScoreError(f"{name} must represent a positive whole number of ticks")
    if ticks > 0xffffffff:
        raise ScoreError(f"{name} is too large")
    return int(ticks)


def midi_note(value, transpose: int, *, voice: bool) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        midi = value
    elif isinstance(value, str):
        match = re.fullmatch(r"([A-Ga-g])([#b]?)(-?\d+)", value)
        if not match:
            raise ScoreError(f"Invalid note {value!r}; use a name such as D3 or F#3")
        letter, accidental, octave = match.groups()
        midi = (int(octave) + 1) * 12 + PITCH_CLASS[letter.upper()]
        midi += {"": 0, "#": 1, "b": -1}[accidental]
    else:
        raise ScoreError("note must be a note name or MIDI integer")
    midi += transpose
    return integer(midi, "transposed voice note" if voice else "transposed accompaniment note",
                   36 if voice else 24, 84 if voice else 96)


def apportion(total: int, weights: list[int]) -> list[int]:
    """Give every event >=1 tick; distribute the remainder without drift."""
    if total < len(weights) or not weights or min(weights) <= 0:
        raise ScoreError("The note is too short for its phoneme sequence")
    remaining = total - len(weights)
    denominator = sum(weights)
    parts = [1 + remaining * weight // denominator for weight in weights]
    order = sorted(range(len(weights)),
                   key=lambda i: (remaining * weights[i] % denominator, -i), reverse=True)
    for i in order[:total - sum(parts)]:
        parts[i] += 1
    return parts


def phone_segments(phones, duration: int, bpm: int, tpq: int) -> list[tuple[str, int]]:
    if not isinstance(phones, list) or not phones or not all(isinstance(p, str) for p in phones):
        raise ScoreError("Each sung note needs a nonempty phonemes list")
    phones = [p.upper() for p in phones]
    for phone in phones:
        if phone not in PHONE_ID and phone not in DIPHTHONGS:
            raise ScoreError(f"Unknown phoneme {phone!r}; use supported ARPABET or JP_* names")
    japanese = any(p.startswith("JP_") for p in phones)
    vowel_indices = [i for i, p in enumerate(phones) if p in VOWELS or p in DIPHTHONGS]
    if not vowel_indices:
        lengths = apportion(duration, [1] * len(phones))
    else:
        consonants = [i for i in range(len(phones)) if i not in vowel_indices]
        desired = []
        for i in consonants:
            p = phones[i]
            ms = 85 if p in {"S", "Z", "SH", "ZH", "F", "V", "TH", "DH", "CH", "JH"} else 60
            if japanese:
                # Simple sung-onset timing. Preserve the legacy English path.
                ms = {"Y": 25, "W": 30, "JP_R": 25, "M": 50, "N": 50,
                      "B": 40, "D": 40, "G": 40, "P": 40, "T": 40, "K": 40}.get(p, 60)
            desired.append(max(1, (ms * bpm * tpq + 30000) // 60000))
        lengths = [0] * len(phones)
        budget = max(len(consonants), min(sum(desired), duration * 45 // 100))
        if consonants:
            for i, n in zip(consonants, apportion(budget, desired)):
                lengths[i] = n
        vowel_total = duration - sum(lengths)
        # A diphthong needs two events after expansion.
        weights = [2 if phones[i] in DIPHTHONGS else 1 for i in vowel_indices]
        minimum = sum(weights)
        if vowel_total < minimum:
            raise ScoreError("The note is too short for its vowels and consonants")
        vowel_lengths = apportion(vowel_total - minimum + len(vowel_indices),
                                   [1] * len(vowel_indices))
        for i, n, minimum_length in zip(vowel_indices, vowel_lengths, weights):
            lengths[i] = n + minimum_length - 1
    result = []
    for phone, n in zip(phones, lengths):
        if phone in DIPHTHONGS:
            if n < 2:
                raise ScoreError("The note is too short for a diphthong")
            glide = max(1, min(n // 4, (150 * bpm * tpq + 30000) // 60000))
            first, second = DIPHTHONGS[phone]
            result.extend([(first, n - glide), (second, glide)])
        else:
            result.append((phone, n))
    return result


def compile_score(document: dict, *, transpose: int = 0, tempo: int | None = None) -> bytes:
    if not isinstance(document, dict):
        raise ScoreError("The JSON root must be an object")
    integer(transpose, "transpose", -24, 24)
    tpq = integer(document.get("ticks_per_quarter", 480), "ticks_per_quarter", 24, 960)
    bpm = integer(document.get("tempo_bpm", 120) if tempo is None else tempo, "tempo_bpm", 40, 240)
    voice = document.get("voice")
    if not isinstance(voice, list) or not voice:
        raise ScoreError("voice must be a nonempty list")
    voice_events, accompaniment_events = [], []
    position = 0
    previous_japanese_vowel = None
    for index, item in enumerate(voice):
        if not isinstance(item, dict):
            raise ScoreError(f"voice[{index}] must be an object")
        duration = ticks_for(item.get("beats"), tpq, f"voice[{index}].beats")
        explicit_continuation = item.get("continuation", False)
        if not isinstance(explicit_continuation, bool):
            raise ScoreError("continuation must be true or false")
        if "kana" in item and "phonemes" in item:
            raise ScoreError("Use either kana or phonemes on a note, not both")
        if item.get("note") is None:
            if item.get("phonemes") or "kana" in item or explicit_continuation:
                raise ScoreError("A rest must not contain phonemes, kana, or continuation")
            position += duration
            previous_japanese_vowel = None
            continue
        note = midi_note(item["note"], transpose, voice=True)
        velocity = integer(item.get("velocity", 110), "voice velocity", 0, 127)
        if "kana" in item:
            phones, continuation = kana_phones(item["kana"], previous_japanese_vowel)
            if phones == ["JP_Q"]:
                following = voice[index + 1] if index + 1 < len(voice) else None
                if not isinstance(following, dict) or following.get("note") is None:
                    raise ScoreError("Kana っ needs an immediately following stop/affricate mora")
                if "kana" in following:
                    next_phones, _ = kana_phones(following["kana"], None)
                else:
                    next_phones = following.get("phonemes")
                onset = (next_phones[0].upper() if isinstance(next_phones, list)
                         and next_phones and isinstance(next_phones[0], str) else None)
                if onset not in {"K", "G", "T", "D", "P", "B", "CH", "JH"}:
                    raise ScoreError(
                        "Kana っ supports closure before stop/affricate consonants only; "
                        "fricative gemination is not implemented")
        else:
            phones, continuation = item.get("phonemes"), False
        segments = phone_segments(phones, duration, bpm, tpq)
        continuation = continuation or explicit_continuation
        if continuation:
            if len(segments) != 1 or not voice_events:
                raise ScoreError("A continuation needs one phoneme and a preceding voice event")
            last = voice_events[-1]
            if last[0] + last[1] != position or last[3] != PHONE_ID[segments[0][0]]:
                raise ScoreError("A continuation must directly follow the same phoneme without a rest")
        # A same-pitch long mark extends the vowel event without retriggering
        # a consonant or its envelope. A different pitch starts a vowel-only note.
        if continuation and voice_events:
            last = voice_events[-1]
            if (last[0] + last[1] == position and last[2] == note
                    and last[3] == PHONE_ID[segments[0][0]] and last[4] == velocity):
                if last[1] + duration > 65535:
                    raise ScoreError("A continued vowel exceeds the 65535-tick event limit")
                voice_events[-1] = (last[0], last[1] + duration, *last[2:])
                position += duration
                continue
        for phone, length in segments:
            if length > 65535:
                raise ScoreError("A phoneme exceeds the 65535-tick event limit")
            flags = VOICE_CONTINUATION if continuation else 0
            voice_events.append((position, length, note, PHONE_ID[phone], velocity, flags, 0))
            position += length
        previous_japanese_vowel = segments[-1][0] if segments[-1][0] in JP_VOWELS else None
    accompaniment = document.get("accompaniment", {})
    if not isinstance(accompaniment, dict):
        raise ScoreError("accompaniment must be an object")
    bars = accompaniment.get("bars", [])
    if not isinstance(bars, list):
        raise ScoreError("accompaniment.bars must be a list")
    meter = integer(accompaniment.get("beats_per_bar", 3), "beats_per_bar", 3, 3)
    velocity = integer(accompaniment.get("velocity", 50), "accompaniment velocity", 0, 127)
    for bar_index, bar in enumerate(bars):
        if bar is None:
            continue
        if not isinstance(bar, list) or len(bar) != 3:
            raise ScoreError("Each accompaniment bar is [bass, upper1, upper2], or null")
        notes = [midi_note(n, transpose, voice=False) for n in bar]
        begin = bar_index * meter * tpq
        accompaniment_events.append((begin, max(1, tpq * 4 // 5), notes[0], 0, velocity, 0, 0))
        for beat in (1, 2):
            for channel in (1, 2):
                accompaniment_events.append((begin + beat * tpq, max(1, tpq * 3 // 5),
                                              notes[channel], channel, velocity, 0, 0))
    accompaniment_events.sort(key=lambda e: (e[0], e[3]))
    if not 1 <= len(voice_events) <= MAX_VOICE_EVENTS or len(accompaniment_events) > 256:
        raise ScoreError(f"The calculator supports 1..{MAX_VOICE_EVENTS} voice and 0..256 accompaniment events")
    total_ticks = max(position, len(bars) * meter * tpq)
    total_ticks += ticks_for(document.get("tail_beats", "1"), tpq, "tail_beats", zero=True)
    total_samples = total_ticks * SAMPLE_RATE * 60 // (bpm * tpq)
    if total_ticks > 0xffffffff or not 0 < total_samples <= SAMPLE_RATE * 600:
        raise ScoreError("The total score duration must be in (0, 600] seconds")
    payload = b"".join(EVENT.pack(*event) for event in voice_events + accompaniment_events)
    header = HEADER.pack(b"CVSCORE1", SAMPLE_RATE, tpq, bpm, len(voice_events),
                         len(accompaniment_events), 0, total_ticks, len(payload), 0)
    crc = zlib.crc32(header[:28] + payload)
    result = header[:28] + struct.pack("<I", crc) + payload
    if len(result) > 8192:
        raise ScoreError("The score exceeds the calculator's 8192-byte input buffer")
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Editable score JSON")
    parser.add_argument("-o", "--output", type=Path, required=True,
                        help="Output path with a .CV1 filename")
    parser.add_argument("--tempo", type=int, help="Override quarter-note beats/minute, 40..240")
    parser.add_argument("--transpose", type=int, default=0, help="Transpose all notes by semitones")
    args = parser.parse_args(argv)
    name = args.output.name
    if not 5 <= len(name) <= 63 or name[-4:].lower() != ".cv1":
        parser.error("--output must have a .CV1 filename of at most 63 characters")
    if any(not " " <= c <= "~" or c in '<>:"/\\|?*' for c in name):
        parser.error("--output filename must use printable ASCII without <>:\"/\\|?*")
    try:
        document = json.loads(args.source.read_text(encoding="utf-8"))
        data = compile_score(document, transpose=args.transpose, tempo=args.tempo)
        args.output.write_bytes(data)
    except (OSError, ValueError, TypeError, KeyError, struct.error) as exc:
        print(f"Score error: {exc}", file=sys.stderr)
        return 1
    _, rate, tpq, bpm, vc, ac, _, ticks, _, _ = HEADER.unpack_from(data)
    samples = ticks * rate * 60 // (bpm * tpq)
    print(f"{args.output}: {len(data)} bytes; {vc} phoneme events, {ac} accompaniment events; "
          f"{bpm} BPM; {samples / rate:.3f} s. No audio samples are stored.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
