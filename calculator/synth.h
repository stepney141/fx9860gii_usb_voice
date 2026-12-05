#ifndef FX9860GII_USB_VOICE_SYNTH_H
#define FX9860GII_USB_VOICE_SYNTH_H

#include <stdint.h>

#define SYNTH_SAMPLE_RATE 8000u
#define SYNTH_PEAK_BOUND 12000

enum {
    SYNTH_MODE_TONE = 0,
    SYNTH_MODE_MELODY = 1,
    SYNTH_MODE_VOWEL = 2
};

/* Portable, allocation-free generator. No gint or host audio dependency.
 * Samples are native int16_t values; serialize as little-endian for USB/WAV.
 * init starts from silence. set_mode fades out for 20 ms before changing.
 * Calls share one voice and must not run concurrently.
 */
void synth_init(unsigned mode);
void synth_render(int16_t *out, unsigned count);
void synth_set_mode(unsigned mode);

#endif
