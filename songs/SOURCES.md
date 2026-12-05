# Song sources and transcription decisions

## Senbonzakura

The melody was transcribed from the MusicXML score originally named
`Senbonzakura VSQx_1_Main.musicxml`. The reading map identifies the passage
in that score and records the source file's SHA-256. [Source score](senbonzakura_source.musicxml) · [Reading map](senbonzakura_first_chorus_map.json)

Some notes in the source carry a repeated あ or an empty lyric at the end of a
tie. A change of pitch can occur while the singer sustains the same vowel.
The transcription therefore specifies mora onsets separately from pitch
changes. Where the notation left a nasal or long-vowel boundary ambiguous,
the editor recorded the chosen reading and its basis alongside the onset.
The map is also available as a [tab-separated table](senbonzakura_first_chorus_map.tsv).

To check the range, timing and event counts for a particular edit, regenerate
the import report from the MusicXML and its reading map.
[MusicXML import instructions](../SCORE_FORMAT.md#musicxmlと読みの対応表から変換する)

The project's MIT license covers its code. The underlying music, the MusicXML
score and song data derived from it are outside that license.

## Daisy Bell

Harry Dacre wrote the words and music. The melody and syllable alignment
were taken from the chorus of the T. B. Harms & Co. edition. The score bears
an 1892 copyright notice, and the digitized copy is catalogued as an 1893
printing. The chorus starts on printed page 5. [Score scan and publication metadata](https://commons.wikimedia.org/wiki/File:Daisy_Bell_(IA_daisybell00harr).pdf) · [Internet Archive copy](https://archive.org/details/daisybell00harr) · [Levy Sheet Music Collection](https://levysheetmusic.mse.jhu.edu/collection/140/090)

The transcription used the vocal staff named `Singer1` in the Wikisource
edition to align notes with syllables. The printed chorus is in G major and
3/4 time. Its tempo marking is “A little faster.”
[Wikisource transcription](https://en.wikisource.org/wiki/Page:Daisy_Bell_(IA_daisybell00harr).pdf/3) · [Printed chorus](https://en.wikisource.org/wiki/Page:Daisy_Bell_(IA_daisybell00harr).pdf/5)

The original CalcVoice arrangement lowered the vocal line by an octave and
used the main note for “mar-” in bar 19, where the score offers an optional
triplet. Tied notes on one syllable were entered as one duration so that the
final consonant would sound at the end of the tie. The editor supplied the
English phonemes and wrote a simplified waltz accompaniment. The playable
arrangement's tempo, notes, syllables and chords are in the [song JSON](daisy_bell.json).

The score scan's catalog entry identifies the historical work as public domain.
The linked editions carry their own notices. [Score metadata and licensing](https://commons.wikimedia.org/wiki/File:Daisy_Bell_(IA_daisybell00harr).pdf)
