#ifndef CALCVOICE_SONG_SYNTH_H
#define CALCVOICE_SONG_SYNTH_H

#include <stdbool.h>
#include <stdint.h>
#include "score.h"

#define SONG_SYNTH_PEAK_BOUND 31000

typedef enum { SONG_VOICE_FORMANT, SONG_VOICE_ADDITIVE } SongVoiceEngine;

/* One portable, allocation-free synthesizer instance. The validated score is
 * borrowed and must remain alive and unchanged until rendering has finished.
 * All sound is calculated from score events; no recorded audio is used.
 */
int song_synth_init(Score const *score, bool accompaniment);

/* Select the voice explicitly for comparisons. init() uses formant synthesis. */
int song_synth_init_engine(Score const *score, bool accompaniment, SongVoiceEngine engine);

/* Return the number of samples written, at most capacity. After total_samples
 * this returns zero. The unused part of out is not written. Samples are native
 * signed int16_t; the caller serializes them to little-endian for USB/WAV.
 */
unsigned song_synth_render(int16_t *out, unsigned capacity);
void song_synth_set_accompaniment(bool enabled);
/* Muting the voice preserves event/oscillator timing. Changes during playback
 * fade over about 20 ms; before the first sample they apply immediately. */
void song_synth_set_voice(bool enabled);
/* Maximum absolute accompaniment sample after its gain, since init(). This
 * excludes the singing voice, including during the voice's mute fade. */
uint16_t song_synth_accompaniment_peak(void);
uint32_t song_synth_position(void);

#endif
