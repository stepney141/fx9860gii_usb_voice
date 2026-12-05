#!/usr/bin/env python3
"""Import a monophonic MusicXML excerpt using an explicit Japanese reading map.

The map supplies mora boundaries. Pitch and rest boundaries come from MusicXML.
No lyric guessing, pitch quantisation, audio synthesis, or audio storage is done.
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

from compile_song import JP_VOWELS, ScoreError, kana_phones, phone_segments


PITCH_CLASS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def read_part(path: Path, part_id: str) -> dict:
    """Read a linear, single-voice part; reject constructs we cannot preserve."""
    tree = ET.parse(path)
    root = tree.getroot()
    if root.tag != "score-partwise":
        raise ScoreError("Expected an uncompressed score-partwise MusicXML document")
    parts = [part for part in root.findall("part") if part.get("id") == part_id]
    if len(parts) != 1:
        raise ScoreError(f"Expected exactly one part with id {part_id!r}")
    ticks = 0
    divisions = None
    notes = []
    tempos = []
    for measure in parts[0].findall("measure"):
        note_index = 0
        for child in measure:
            if child.tag in {"backup", "forward"}:
                raise ScoreError("Polyphony and explicit backup/forward are not supported")
            if child.tag == "attributes":
                value = child.findtext("divisions")
                if value is not None:
                    value = int(value)
                    if not 24 <= value <= 960:
                        raise ScoreError("MusicXML divisions must be in [24, 960]")
                    if divisions is not None and value != divisions:
                        raise ScoreError("Changes of MusicXML divisions are not supported")
                    divisions = value
                if child.find("transpose") is not None:
                    raise ScoreError("Transposing parts need concert-pitch conversion first")
            for sound in ([child] if child.tag == "sound" else child.findall("sound")):
                if sound.get("tempo") is not None:
                    tempo = Fraction(sound.get("tempo"))
                    if tempo.denominator != 1 or not 40 <= tempo <= 240:
                        raise ScoreError("Tempo must be a whole number in [40, 240]")
                    tempos.append((ticks, int(tempo)))
            if child.tag != "note":
                continue
            if divisions is None:
                raise ScoreError("A note appeared before the divisions attribute")
            if child.find("chord") is not None or child.find("grace") is not None:
                raise ScoreError("Chords and grace notes are not supported")
            duration = int(child.findtext("duration", "0"))
            if duration <= 0:
                raise ScoreError("Every note and rest needs a positive duration")
            pitch = None
            pitched = child.find("pitch")
            if child.find("rest") is None:
                if pitched is None:
                    raise ScoreError("Unpitched notes are not supported")
                alter = Fraction(pitched.findtext("alter", "0"))
                if alter.denominator != 1:
                    raise ScoreError("Microtonal alters cannot be represented by this score format")
                pitch = ((int(pitched.findtext("octave")) + 1) * 12
                         + PITCH_CLASS[pitched.findtext("step")] + int(alter))
                if not 36 <= pitch <= 84:
                    raise ScoreError(f"Voice pitch {pitch} is outside MIDI 36..84")
            notes.append({
                "start": ticks, "end": ticks + duration, "pitch": pitch,
                "measure": measure.get("number"), "note_index": note_index,
                "lyric": child.findtext("lyric/text", ""),
                "ties": [tie.get("type") for tie in child.findall("tie")],
            })
            ticks += duration
            note_index += 1
    if not notes or not tempos:
        raise ScoreError("The source needs notes and an explicit playback tempo")
    return {"divisions": divisions, "notes": notes, "tempos": tempos, "end": ticks}


def selected_notes(part: dict, start: int, end: int) -> tuple[list[dict], int]:
    if not 0 <= start < end <= part["end"]:
        raise ScoreError("Invalid excerpt boundaries")
    tempos = part["tempos"]
    previous = [tempo for tick, tempo in tempos if tick <= start]
    if not previous:
        raise ScoreError("The excerpt has no initial tempo")
    bpm = previous[-1]
    if any(tempo != bpm for tick, tempo in tempos if start < tick < end):
        raise ScoreError("Tempo changes inside the excerpt cannot be represented")
    notes = []
    for item in part["notes"]:
        if item["start"] >= end:
            break
        if item["end"] <= start:
            continue
        notes.append(dict(item, start=max(start, item["start"]), end=min(end, item["end"])))
    if not notes or notes[0]["start"] != start or notes[-1]["end"] != end:
        raise ScoreError("The selected source does not cover the complete excerpt")
    return notes, bpm


def reading_spans(notes: list[dict], morae: list[dict], bpm: int, tpq: int,
                  end: int) -> list[dict]:
    """Give each explicitly mapped mora an onset and vowel within its voiced span."""
    if not morae:
        raise ScoreError("The reading map needs a nonempty morae list")
    starts = [item["start_tick"] for item in morae]
    if any(isinstance(tick, bool) or not isinstance(tick, int) for tick in starts):
        raise ScoreError("Mora boundaries must be integer MusicXML ticks")
    if starts != sorted(set(starts)):
        raise ScoreError("Mora boundaries must be strictly increasing")
    if starts[0] != notes[0]["start"] or starts[-1] >= end:
        raise ScoreError("The reading map must begin at the excerpt onset and end inside it")
    rest_intervals = [(note["start"], note["end"]) for note in notes if note["pitch"] is None]
    result = []
    for index, item in enumerate(morae):
        start = starts[index]
        stop = starts[index + 1] if index + 1 < len(starts) else end
        if "end_tick" in item:
            explicit_end = item["end_tick"]
            if not isinstance(explicit_end, int) or not start < explicit_end <= stop:
                raise ScoreError("Invalid explicit mora end_tick")
            stop = explicit_end
        for rest_start, rest_end in rest_intervals:
            if rest_start <= start < rest_end:
                raise ScoreError(f"Mora {index} starts during a rest")
            if start < rest_start < stop:
                stop = rest_start
                break
        previous_vowel = (result[-1]["phoneme"] if result and result[-1]["end"] == start
                          and result[-1]["phoneme"] in JP_VOWELS else None)
        phones, continuation = kana_phones(item["kana"], previous_vowel)
        if phones == ["JP_Q"]:
            raise ScoreError("Sokuon allocation is not supported by this reading-map importer")
        if continuation:
            result[-1]["end"] = stop
            continue
        segments = phone_segments(phones, stop - start, bpm, tpq)
        position = start
        for phone_index, (phone, duration) in enumerate(segments):
            result.append({"start": position, "end": position + duration,
                           "phoneme": phone, "mora_index": index,
                           "phone_index": phone_index, "kana": item["kana"]})
            position += duration
    return result


def import_excerpt(source: Path, mapping: dict) -> tuple[dict, dict]:
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    if mapping.get("source_sha256") not in (None, digest):
        raise ScoreError("The source SHA-256 does not match this reading map")
    part_id = mapping.get("part_id", "P1")
    part = read_part(source, part_id)
    start, end = mapping["start_tick"], mapping["end_tick"]
    notes, bpm = selected_notes(part, start, end)
    morae = mapping["moras"]
    spans = reading_spans(notes, morae, bpm, part["divisions"], end)
    span_starts = [span["start"] for span in spans]
    boundaries = sorted({start, end, *(note["start"] for note in notes),
                         *(note["end"] for note in notes),
                         *(span["start"] for span in spans),
                         *(span["end"] for span in spans)})
    note_starts = [note["start"] for note in notes]
    segments = []
    for left, right in zip(boundaries, boundaries[1:]):
        note = notes[bisect_right(note_starts, left) - 1]
        span_index = bisect_right(span_starts, left) - 1
        span = spans[span_index] if span_index >= 0 else None
        if note["pitch"] is not None and (span is None or not span["start"] <= left < span["end"]):
            raise ScoreError(f"The reading map leaves voiced MusicXML ticks {left}..{right} uncovered")
        phone = None if note["pitch"] is None else span["phoneme"]
        phrase_key = None if phone is None else (span["mora_index"], span["phone_index"])
        item = {"start": left, "end": right, "pitch": note["pitch"],
                "phoneme": phone, "phrase_key": phrase_key}
        if (segments and segments[-1]["end"] == left
                and segments[-1]["pitch"] == item["pitch"]
                and segments[-1]["phoneme"] == phone
                and segments[-1]["phrase_key"] == phrase_key):
            segments[-1]["end"] = right
        else:
            segments.append(item)
    voice = []
    previous_key = None
    for segment in segments:
        duration = Fraction(segment["end"] - segment["start"], part["divisions"])
        entry = {"note": segment["pitch"], "beats": str(duration)}
        if segment["pitch"] is not None:
            entry["phonemes"] = [segment["phoneme"]]
            if previous_key == segment["phrase_key"]:
                entry["continuation"] = True
            entry["mora_index"] = segment["phrase_key"][0]
        voice.append(entry)
        previous_key = segment["phrase_key"]
    result = {
        "title": mapping.get("title", "MusicXML excerpt"),
        "tempo_bpm": bpm, "ticks_per_quarter": part["divisions"],
        "tail_beats": mapping.get("tail_beats", "1"),
        "source": {"file": source.name, "sha256": digest, "part_id": part_id,
                   "start_tick": start, "end_tick": end,
                   "pitch_policy": "Preserve every source pitch change and rest; no transposition."},
        "voice": voice,
    }
    report = {
        "source_notes_including_rests": len(notes),
        "source_rests": sum(n["pitch"] is None for n in notes),
        "mora_count": len(morae),
        "phoneme_count_before_pitch_splits": len(spans),
        "voice_events": sum(item["note"] is not None for item in voice),
        "continuation_events": sum(bool(item.get("continuation")) for item in voice),
        "tempo_bpm": bpm, "ticks_per_quarter": part["divisions"],
        "start_tick": start, "end_tick": end,
        "excerpt_seconds": float(Fraction((end - start) * 60, bpm * part["divisions"])),
        "midi_min": min(n["pitch"] for n in notes if n["pitch"] is not None),
        "midi_max": max(n["pitch"] for n in notes if n["pitch"] is not None),
        "reading": "".join(item["kana"] for item in morae),
    }
    return result, report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--mapping", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    try:
        mapping = json.loads(args.mapping.read_text(encoding="utf-8"))
        document, report = import_excerpt(args.source, mapping)
        args.output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.report:
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError) as exc:
        print(f"MusicXML import error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
