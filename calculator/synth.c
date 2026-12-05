#include "synth.h"

#include <stddef.h>

/*
 * Small additive formant synthesizer, not recorded speech.
 *
 * The only waveform table is one mathematical sine period. Each note builds
 * harmonics of its fundamental; three Lorentz-shaped spectral peaks select
 * the vowel. A 1/h source tilt, envelopes and vibrato produce a simple,
 * deliberately synthetic singing voice. There is no IIR feedback to become
 * unstable, and the integer harmonic amplitudes sum to <= SYNTH_PEAK_BOUND.
 *
 * Formant centers start from the Csound tenor vowel examples:
 * https://csound.com/docs/manual/MiscFormants.html
 * Widths and gains below are demonstration choices, not measured Japanese
 * vowel data. This is a vowel demo, not a text-to-speech or lyrics engine.
 */

#define MAX_HARMONICS 32u
#define ATTACK_SAMPLES 160u
#define RELEASE_SAMPLES 240u
#define SWITCH_SAMPLES 160u
#define NOTE_SAMPLES 3600u
#define CONTROL_SAMPLES 32u
#define Q15_ONE 32768u

/* sin(2*pi*i/256), rounded to signed Q15, including the repeated endpoint. */
static const int16_t sine_table[257] = {
    0, 804, 1608, 2410, 3212, 4011, 4808, 5602, 6393, 7179, 7962, 8739, 9512, 10278, 11039, 11793,
    12539, 13279, 14010, 14732, 15446, 16151, 16846, 17530, 18204, 18868, 19519, 20159, 20787, 21403, 22005, 22594,
    23170, 23731, 24279, 24811, 25329, 25832, 26319, 26790, 27245, 27683, 28105, 28510, 28898, 29268, 29621, 29956,
    30273, 30571, 30852, 31113, 31356, 31580, 31785, 31971, 32137, 32285, 32412, 32521, 32609, 32678, 32728, 32757,
    32767, 32757, 32728, 32678, 32609, 32521, 32412, 32285, 32137, 31971, 31785, 31580, 31356, 31113, 30852, 30571,
    30273, 29956, 29621, 29268, 28898, 28510, 28105, 27683, 27245, 26790, 26319, 25832, 25329, 24811, 24279, 23731,
    23170, 22594, 22005, 21403, 20787, 20159, 19519, 18868, 18204, 17530, 16846, 16151, 15446, 14732, 14010, 13279,
    12539, 11793, 11039, 10278, 9512, 8739, 7962, 7179, 6393, 5602, 4808, 4011, 3212, 2410, 1608, 804,
    0, -804, -1608, -2410, -3212, -4011, -4808, -5602, -6393, -7179, -7962, -8739, -9512, -10278, -11039, -11793,
    -12539, -13279, -14010, -14732, -15446, -16151, -16846, -17530, -18204, -18868, -19519, -20159, -20787, -21403, -22005, -22594,
    -23170, -23731, -24279, -24811, -25329, -25832, -26319, -26790, -27245, -27683, -28105, -28510, -28898, -29268, -29621, -29956,
    -30273, -30571, -30852, -31113, -31356, -31580, -31785, -31971, -32137, -32285, -32412, -32521, -32609, -32678, -32728, -32757,
    -32767, -32757, -32728, -32678, -32609, -32521, -32412, -32285, -32137, -31971, -31785, -31580, -31356, -31113, -30852, -30571,
    -30273, -29956, -29621, -29268, -28898, -28510, -28105, -27683, -27245, -26790, -26319, -25832, -25329, -24811, -24279, -23731,
    -23170, -22594, -22005, -21403, -20787, -20159, -19519, -18868, -18204, -17530, -16846, -16151, -15446, -14732, -14010, -13279,
    -12539, -11793, -11039, -10278, -9512, -8739, -7962, -7179, -6393, -5602, -4808, -4011, -3212, -2410, -1608, -804,
    0
};

typedef struct {
    uint16_t center[3];
} Vowel;

static const Vowel vowels[5] = {
    {{650, 1080, 2650}}, /* a */
    {{290, 1870, 2800}}, /* i */
    {{350, 600, 2700}},  /* u */
    {{400, 1700, 2600}}, /* e */
    {{400, 800, 2600}}   /* o */
};

typedef struct {
    uint32_t pitch_millihz;
    unsigned vowel;
} Note;

static const Note melody[] = {
    {164814u, 0u}, {195998u, 0u}, {220000u, 1u}, {195998u, 2u},
    {174614u, 3u}, {146832u, 4u}, {130813u, 0u}, {164814u, 0u}
};

#define NOTE_COUNT ((unsigned)(sizeof(melody) / sizeof(melody[0])))

typedef struct {
    unsigned initialized;
    unsigned mode;
    unsigned pending_mode;
    unsigned fade_left;
    unsigned note;
    unsigned harmonic_count;
    unsigned control_left;
    uint32_t note_age;
    uint32_t phase;
    uint32_t base_step;
    uint32_t step;
    uint32_t vibrato_phase;
    uint16_t amplitude[MAX_HARMONICS];
} Synth;

static Synth voice;

static unsigned valid_mode(unsigned mode)
{
    return mode <= SYNTH_MODE_VOWEL ? mode : SYNTH_MODE_TONE;
}

static int32_t sine_q15(uint32_t phase)
{
    unsigned index = phase >> 24;
    int32_t fraction = (int32_t)((phase >> 16) & 255u);
    int32_t a = sine_table[index];
    int32_t difference = (int32_t)sine_table[index + 1u] - a;
    return a + difference * fraction / 256;
}

static uint32_t phase_step(uint32_t pitch_millihz)
{
    return (uint32_t)(((uint64_t)pitch_millihz * UINT64_C(4294967296)
                    + SYNTH_SAMPLE_RATE * 500u)
                    / (SYNTH_SAMPLE_RATE * 1000u));
}

static void set_note(uint32_t pitch_millihz, unsigned vowel)
{
    static const uint16_t widths[3] = {90, 110, 140};
    static const uint16_t gains[3] = {32768, 24576, 16384};
    uint32_t weights[MAX_HARMONICS];
    uint32_t total = 0u;
    unsigned h;
    unsigned f;

    voice.base_step = phase_step(pitch_millihz);
    voice.step = voice.base_step;
    voice.note_age = 0u;
    voice.control_left = 0u;

    /* All harmonics stay below 0.45*Fs, including the +1% vibrato extreme. */
    voice.harmonic_count =
        (unsigned)(((uint64_t)SYNTH_SAMPLE_RATE * 450u * 100u)
                 / ((uint64_t)pitch_millihz * 101u));
    if (voice.harmonic_count > MAX_HARMONICS)
        voice.harmonic_count = MAX_HARMONICS;
    if (voice.harmonic_count == 0u)
        voice.harmonic_count = 1u;

    for (h = 1u; h <= voice.harmonic_count; ++h) {
        int32_t frequency = (int32_t)((pitch_millihz * h + 500u) / 1000u);
        uint32_t shape = 512u; /* A quiet broadband voiced source component. */
        for (f = 0u; f < 3u; ++f) {
            int32_t difference = frequency - vowels[vowel].center[f];
            uint32_t width2 = (uint32_t)widths[f] * widths[f];
            uint32_t denominator = (uint32_t)(difference * difference) + width2;
            shape += (uint32_t)((uint64_t)gains[f] * width2 / denominator);
        }
        weights[h - 1u] = shape / h;
        total += weights[h - 1u];
    }
    for (h = 0u; h < voice.harmonic_count; ++h) {
        voice.amplitude[h] = (uint16_t)(
            (uint64_t)weights[h] * SYNTH_PEAK_BOUND / total);
    }
}

static void start_mode(unsigned mode)
{
    voice.mode = valid_mode(mode);
    voice.pending_mode = voice.mode;
    voice.fade_left = 0u;
    voice.note = 0u;
    voice.phase = 0u;
    voice.vibrato_phase = 0u;
    voice.note_age = 0u;
    voice.control_left = 0u;

    if (voice.mode == SYNTH_MODE_TONE) {
        voice.base_step = phase_step(440000u);
        voice.step = voice.base_step;
        voice.harmonic_count = 1u;
        voice.amplitude[0] = 8000u;
    } else if (voice.mode == SYNTH_MODE_MELODY) {
        set_note(melody[0].pitch_millihz, melody[0].vowel);
    } else {
        set_note(164814u, 0u); /* Sustained /a/, E3. */
    }
}

void synth_init(unsigned mode)
{
    voice = (Synth){0};
    voice.initialized = 1u;
    start_mode(mode);
}

void synth_set_mode(unsigned mode)
{
    mode = valid_mode(mode);
    if (!voice.initialized) {
        synth_init(mode);
        return;
    }
    if (mode == voice.mode && voice.fade_left == 0u)
        return;
    voice.pending_mode = mode;
    if (voice.fade_left == 0u)
        voice.fade_left = SWITCH_SAMPLES;
}

static void update_pitch(void)
{
    if (voice.mode == SYNTH_MODE_TONE)
        return;
    if (voice.control_left == 0u) {
        int32_t vibrato = sine_q15(voice.vibrato_phase);
        int32_t delta = (int32_t)(
            (int64_t)voice.base_step * vibrato / (INT64_C(32768) * 100));
        voice.step = (uint32_t)((int64_t)voice.base_step + delta);
        /* 5 Hz vibrato, updated at 250 Hz. Phase stays continuous. */
        voice.vibrato_phase += (uint32_t)(
            UINT64_C(4294967296) * 5u * CONTROL_SAMPLES / SYNTH_SAMPLE_RATE);
        voice.control_left = CONTROL_SAMPLES;
    }
    --voice.control_left;
}

static uint32_t envelope_q15(void)
{
    uint32_t gain = Q15_ONE;
    if (voice.note_age < ATTACK_SAMPLES)
        gain = voice.note_age * Q15_ONE / ATTACK_SAMPLES;
    if (voice.mode == SYNTH_MODE_MELODY) {
        uint32_t remaining = NOTE_SAMPLES - 1u - voice.note_age;
        if (remaining < RELEASE_SAMPLES) {
            uint32_t release_gain = remaining * Q15_ONE / RELEASE_SAMPLES;
            if (release_gain < gain)
                gain = release_gain;
        }
    }
    return gain;
}

void synth_render(int16_t *out, unsigned count)
{
    unsigned i;
    if (!voice.initialized)
        synth_init(SYNTH_MODE_TONE);
    if (out == NULL)
        return;

    for (i = 0u; i < count; ++i) {
        uint32_t harmonic_phase = voice.phase;
        int32_t sum = 0;
        int32_t sample;
        unsigned h;

        update_pitch();
        for (h = 0u; h < voice.harmonic_count; ++h) {
            sum += sine_q15(harmonic_phase) * (int32_t)voice.amplitude[h];
            harmonic_phase += voice.phase; /* Deliberate uint32_t wrap. */
        }
        sample = sum / (int32_t)Q15_ONE;
        sample = sample * (int32_t)envelope_q15() / (int32_t)Q15_ONE;
        if (voice.fade_left != 0u)
            sample = sample * (int32_t)voice.fade_left / (int32_t)SWITCH_SAMPLES;

        /* No clipper is needed: sum(amplitude)<=12000 and |sine|<=32767.
         * This also bounds every signed intermediate well inside int32_t.
         */
        out[i] = (int16_t)sample;
        voice.phase += voice.step;

        if (voice.fade_left != 0u && --voice.fade_left == 0u) {
            start_mode(voice.pending_mode);
            continue;
        }
        if (voice.mode == SYNTH_MODE_MELODY) {
            if (++voice.note_age == NOTE_SAMPLES) {
                voice.note = (voice.note + 1u) % NOTE_COUNT;
                set_note(melody[voice.note].pitch_millihz, melody[voice.note].vowel);
            }
        } else if (voice.note_age != UINT32_MAX) {
            ++voice.note_age;
        }
    }
}
