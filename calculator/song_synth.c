#include "song_synth.h"

#include <stddef.h>
#include <string.h>

/*
 * Small, deliberately synthetic singing voice with English and Japanese
 * approximation parameters. Japanese reading and mora timing are explicit
 * score-compiler inputs, not text-to-speech inference.
 *
 * The default voice excites three parallel fixed-point resonators with a
 * periodic closure pulse. The additive voice is retained for A/B previews.
 * Both use the same heuristic phone targets, consonant noise, vibrato and
 * score timing. All audio is generated without allocation or floating point.
 */

#define HARMONICS 32u
#define SPECTRAL_RAMP 80u
#define SPECTRAL_TICK 8u
#define CONTROL_SAMPLES 32u
#define VOICE_RELEASE 96u
#define ACCOMP_ATTACK 64u
#define ACCOMP_RELEASE 240u
#define GAIN_TOGGLE_STEP 205u /* 32768 / 160, rounded up: about 20 ms. */
#define Q15_ONE 32768u
#define VOICE_PEAK 10000u
#define NOISE_PEAK 6500u

/* sin(2*pi*i/256), signed Q15, with the repeated endpoint. */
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

enum NoiseKind { NOISE_NONE, NOISE_WIDE, NOISE_HIGH, NOISE_MID, NOISE_LOW };
enum PhoneKind { PHONE_NORMAL, PHONE_STOP, PHONE_AFFRICATE };

typedef struct {
    uint16_t formant[3];
    uint8_t voiced_level;
    uint8_t noise_level;
    uint8_t noise_kind;
    uint8_t phone_kind;
} Phone;

static const Phone phones[PH_COUNT] = {
    [PH_SIL] = {{0, 0, 0}, 0, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_AA] = {{700, 1100, 2500}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_AE] = {{660, 1720, 2410}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_AH] = {{600, 1170, 2600}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_AO] = {{450, 800, 2400}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_EH] = {{530, 1840, 2480}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_ER] = {{490, 1350, 1690}, 230, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_IH] = {{400, 1990, 2550}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_IY] = {{280, 2250, 2900}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_UH] = {{440, 1020, 2240}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_UW] = {{330, 750, 2300}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_B] = {{250, 1000, 2200}, 35, 155, NOISE_LOW, PHONE_STOP},
    [PH_D] = {{250, 1700, 2500}, 35, 210, NOISE_HIGH, PHONE_STOP},
    [PH_G] = {{250, 1300, 2200}, 35, 210, NOISE_MID, PHONE_STOP},
    [PH_P] = {{0, 0, 0}, 0, 200, NOISE_WIDE, PHONE_STOP},
    [PH_T] = {{0, 0, 0}, 0, 255, NOISE_HIGH, PHONE_STOP},
    [PH_K] = {{0, 0, 0}, 0, 255, NOISE_MID, PHONE_STOP},
    [PH_M] = {{250, 1000, 2200}, 145, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_N] = {{250, 1600, 2500}, 145, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_NG] = {{250, 2000, 2500}, 130, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_L] = {{400, 1200, 2600}, 195, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_R] = {{350, 1300, 1650}, 190, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_W] = {{280, 650, 2300}, 175, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_Y] = {{280, 2200, 2900}, 185, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_F] = {{0, 0, 0}, 0, 115, NOISE_WIDE, PHONE_NORMAL},
    [PH_V] = {{500, 1300, 2500}, 105, 95, NOISE_WIDE, PHONE_NORMAL},
    [PH_TH] = {{0, 0, 0}, 0, 105, NOISE_WIDE, PHONE_NORMAL},
    [PH_DH] = {{500, 1300, 2500}, 110, 80, NOISE_WIDE, PHONE_NORMAL},
    [PH_S] = {{0, 0, 0}, 0, 245, NOISE_HIGH, PHONE_NORMAL},
    [PH_Z] = {{400, 1600, 2500}, 105, 185, NOISE_HIGH, PHONE_NORMAL},
    [PH_SH] = {{0, 0, 0}, 0, 245, NOISE_MID, PHONE_NORMAL},
    [PH_ZH] = {{400, 1500, 2400}, 105, 200, NOISE_MID, PHONE_NORMAL},
    [PH_HH] = {{0, 0, 0}, 0, 125, NOISE_LOW, PHONE_NORMAL},
    [PH_CH] = {{0, 0, 0}, 0, 255, NOISE_MID, PHONE_AFFRICATE},
    [PH_JH] = {{350, 1700, 2500}, 65, 220, NOISE_MID, PHONE_AFFRICATE},
    /* Heuristic Japanese spectra; not measured speaker data. JP_U has its
     * own spectrum instead of reusing the English rounded /u/ approximation.
     * The moraic nasal has one fixed spectrum without contextual assimilation.
     * JP_R is a short voiced approximation, not a physical tongue-tap model. */
    [PH_JP_A] = {{750, 1200, 2600}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_JP_I] = {{280, 2300, 3000}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_JP_U] = {{350, 1350, 2600}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_JP_E] = {{500, 1900, 2600}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_JP_O] = {{500, 850, 2500}, 255, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_JP_N] = {{250, 1200, 2400}, 145, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_JP_R] = {{400, 1600, 2500}, 160, 0, NOISE_NONE, PHONE_NORMAL},
    [PH_JP_Q] = {{0, 0, 0}, 0, 0, NOISE_NONE, PHONE_NORMAL}
};

typedef struct {
    ScoreAccompEvent const *event;
    uint32_t phase;
    uint32_t step;
    uint32_t decay_q16;
    uint32_t decay_step;
    uint16_t amplitude;
    uint8_t partials;
    uint8_t weight;
} AccompVoice;

/* For each formant, H(z) = (1-z^-2)/(1-a*z^-1+r^2*z^-2).
 * 'a' is 2*r*cos(2*pi*F/Fs) in Q14. Interpolate only a, keeping
 * the pole radius fixed through adjacent voiced phones. */
typedef struct {
    int32_t a, start_a, target_a;
    int32_t y1, y2;
} Resonator;

typedef struct {
    Resonator band[3];
    int32_t pulse_tail, x1, x2;
    int32_t gain, start_gain, target_gain;
    int32_t upper_gain, start_upper_gain, target_upper_gain;
    bool active;
} FormantVoice;

/* round(16384 * exp(-pi * bandwidth / 8000)), for 90, 120, 160 Hz. */
static const int32_t radius[3] = {15815, 15630, 15386};

typedef struct {
    Score const *score;
    SongVoiceEngine engine;
    FormantVoice tract;
    ScoreVoiceEvent const *event;
    unsigned next_voice;
    unsigned next_accompaniment;
    uint32_t position;
    uint32_t phoneme_start;
    uint32_t phoneme_end;
    uint32_t phase;
    uint32_t base_step;
    uint32_t step;
    uint32_t vibrato_phase;
    int32_t vibrato_value;
    uint32_t random;
    int32_t noise_fast;
    int32_t noise_slow;
    uint16_t amplitude[HARMONICS];
    uint16_t start_amplitude[HARMONICS];
    uint16_t target_amplitude[HARMONICS];
    uint16_t noise_amplitude;
    uint16_t voice_velocity;
    uint16_t voice_gain;
    uint16_t voice_target;
    uint16_t accompaniment_gain;
    uint16_t accompaniment_target;
    uint16_t accompaniment_peak;
    unsigned harmonic_count;
    unsigned ramp_age;
    unsigned control_left;
    bool release_voice;
    AccompVoice accompaniment[SCORE_ACCOMP_CHANNELS];
} SongSynth;

static SongSynth state;

static int32_t sine_q15(uint32_t phase)
{
    unsigned index = phase >> 24;
    int32_t fraction = (int32_t)((phase >> 16) & 255u);
    int32_t a = sine_table[index];
    return a + ((int32_t)sine_table[index + 1u] - a) * fraction / 256;
}

static uint32_t phase_step(uint32_t pitch_millihz)
{
    return (uint32_t)(((uint64_t)pitch_millihz * UINT64_C(4294967296)
                    + SCORE_SAMPLE_RATE * 500u)
                    / (SCORE_SAMPLE_RATE * 1000u));
}

static void set_additive_target(ScoreVoiceEvent const *event, Phone const *phone, uint32_t peak)
{
    static const uint16_t widths[3] = {90, 120, 160};
    static const uint16_t gains[3] = {32768, 24576, 16384};
    uint32_t weights[HARMONICS];
    uint32_t total = 0u;
    unsigned h;
    state.harmonic_count = event->pitch_millihz == 0u ? 0u : (unsigned)(
        UINT64_C(360000000) / ((uint64_t)event->pitch_millihz * 101u));
    /* The numerator is 3.6 kHz in mHz, with a 1% vibrato allowance. */
    if(state.harmonic_count > HARMONICS) state.harmonic_count = HARMONICS;

    memcpy(state.start_amplitude, state.amplitude, sizeof state.amplitude);
    memset(state.target_amplitude, 0, sizeof state.target_amplitude);
    if(event->phoneme == PH_SIL || event->phoneme == PH_JP_Q) {
        memset(state.amplitude, 0, sizeof state.amplitude);
        memset(state.start_amplitude, 0, sizeof state.start_amplitude);
        state.harmonic_count = 0u;
    }
    for(h = state.harmonic_count; h < HARMONICS; ++h) {
        /* Do not carry above-Nyquist harmonics into an upward pitch change. */
        state.start_amplitude[h] = 0u;
        state.amplitude[h] = 0u;
    }
    if(peak == 0u) return;

    for(h = 1u; h <= state.harmonic_count; ++h) {
        int32_t frequency = (int32_t)((event->pitch_millihz * h + 500u) / 1000u);
        uint32_t shape = 512u;
        unsigned f;
        for(f = 0u; f < 3u; ++f) {
            int32_t difference = frequency - phone->formant[f];
            uint32_t width2 = (uint32_t)widths[f] * widths[f];
            uint32_t strength = gains[f];
            if(event->phoneme == PH_M || event->phoneme == PH_N || event->phoneme == PH_NG
                    || event->phoneme == PH_JP_N)
                if(f != 0u) strength /= 4u;
            shape += (uint32_t)((uint64_t)strength * width2
                    / ((uint32_t)(difference * difference) + width2));
        }
        weights[h - 1u] = shape / h;
        total += weights[h - 1u];
    }
    if(total == 0u) return;
    for(h = 0u; h < state.harmonic_count; ++h)
        state.target_amplitude[h] = (uint16_t)((uint64_t)weights[h] * peak / total);
}

static void set_formant_target(Phone const *phone, uint32_t peak, bool nasal)
{
    FormantVoice *tract = &state.tract;
    if(phone->voiced_level == 0u) {
        *tract = (FormantVoice){0};
        return;
    }
    for(unsigned f = 0; f < 3; ++f) {
        Resonator *band = &tract->band[f];
        uint32_t angle = phase_step(1000u * phone->formant[f]);
        int32_t cosine = sine_q15(angle + UINT32_C(0x40000000));
        band->target_a = radius[f] * cosine / 16384;
        band->start_a = tract->active ? band->a : band->target_a;
    }
    tract->start_gain = tract->gain;
    tract->target_gain = (int32_t)peak;
    /* F2 and F3 carry 1/2 and 1/4 of F1's weight, reduced for nasals. */
    tract->target_upper_gain = nasal ? 256 : 1024;
    tract->start_upper_gain = tract->active ? tract->upper_gain : tract->target_upper_gain;
    if(!tract->active) {
        state.phase = 0u;
        tract->pulse_tail = 4096;
    }
    tract->active = true;
}

static void start_voice(ScoreVoiceEvent const *event)
{
    Phone const *phone = &phones[event->phoneme];
    uint32_t peak = VOICE_PEAK * event->velocity * phone->voiced_level / (127u * 255u);
    uint32_t end = event->start_sample + event->duration_samples;

    bool continuation = (event->flags & SCORE_VOICE_CONTINUATION) != 0u;
    /* A pitch segment must not restart a stop burst or a fricative envelope.
     * The decoder validates the continuation chain before rendering begins. */
    if(!continuation) {
        unsigned next = state.next_voice;
        state.phoneme_start = event->start_sample;
        while(next < state.score->voice_count &&
                (state.score->voices[next].flags & SCORE_VOICE_CONTINUATION)) {
            ScoreVoiceEvent const *following = &state.score->voices[next++];
            end = following->start_sample + following->duration_samples;
        }
        state.phoneme_end = end;
        state.release_voice = next == state.score->voice_count
            || state.score->voices[next].start_sample != end
            || state.score->voices[next].phoneme == PH_SIL
            || state.score->voices[next].phoneme == PH_JP_Q
            || (state.engine == SONG_VOICE_FORMANT
                && phones[state.score->voices[next].phoneme].voiced_level == 0u);
    }
    if(continuation && state.base_step == phase_step(event->pitch_millihz)
            && state.voice_velocity == event->velocity) {
        state.event = event;
        return;
    }
    bool same_velocity = state.voice_velocity == event->velocity;
    state.event = event;
    state.voice_velocity = event->velocity;
    state.noise_amplitude = (uint16_t)(
        NOISE_PEAK * event->velocity * phone->noise_level / (127u * 255u));
    state.base_step = phase_step(event->pitch_millihz);
    if(continuation) {
        int32_t delta = (int32_t)((int64_t)state.base_step * state.vibrato_value
                / (INT64_C(32768) * 160));
        state.step = (uint32_t)((int64_t)state.base_step + delta);
    } else {
        state.step = state.base_step;
        state.control_left = 0u;
    }
    /* A pitch-only segment keeps the vocal tract and its transition intact. */
    if(state.engine == SONG_VOICE_FORMANT && continuation && same_velocity) return;
    state.ramp_age = 0u;
    if(state.engine == SONG_VOICE_FORMANT) {
        bool nasal = event->phoneme == PH_M || event->phoneme == PH_N
            || event->phoneme == PH_NG || event->phoneme == PH_JP_N;
        set_formant_target(phone, peak, nasal);
    } else {
        set_additive_target(event, phone, peak);
    }
}

static void start_accompaniment(ScoreAccompEvent const *event)
{
    static const uint16_t peaks[SCORE_ACCOMP_CHANNELS] = {6000, 4200, 4200};
    AccompVoice *voice = &state.accompaniment[event->channel];
    voice->event = event;
    voice->phase = 0u;
    voice->step = phase_step(event->pitch_millihz);
    voice->amplitude = (uint16_t)(peaks[event->channel] * event->velocity / 127u);
    /* Add octave harmonics to make the low-register score distinguishable
     * from the voice. Normalize their sum to preserve the amplitude budget.
     * Only include partials below 3.6 kHz at the 8 kHz sample rate. */
    voice->partials = 1u;
    voice->weight = 2u;
    if(event->pitch_millihz <= 1800000u) {
        voice->partials = 2u;
        voice->weight = 5u;
    }
    if(event->pitch_millihz <= 900000u) {
        voice->partials = 3u;
        voice->weight = 8u;
    }
    voice->decay_q16 = UINT32_C(32768) << 16;
    voice->decay_step = (uint32_t)((UINT64_C(16384) << 16) / event->duration_samples);
}

static void advance_events(void)
{
    unsigned channel;
    if(state.event != NULL && state.position >=
            state.event->start_sample + state.event->duration_samples) {
        bool contiguous = state.next_voice < state.score->voice_count
            && state.score->voices[state.next_voice].start_sample == state.position;
        state.event = NULL;
        if(!contiguous) {
            if(state.engine == SONG_VOICE_FORMANT) state.tract = (FormantVoice){0};
            else memset(state.amplitude, 0, sizeof state.amplitude);
        }
    }
    while(state.next_voice < state.score->voice_count &&
            state.score->voices[state.next_voice].start_sample <= state.position) {
        ScoreVoiceEvent const *event = &state.score->voices[state.next_voice++];
        start_voice(event);
    }
    for(channel = 0u; channel < SCORE_ACCOMP_CHANNELS; ++channel) {
        AccompVoice *voice = &state.accompaniment[channel];
        if(voice->event != NULL && state.position >=
                voice->event->start_sample + voice->event->duration_samples)
            voice->event = NULL;
    }
    while(state.next_accompaniment < state.score->accompaniment_count &&
            state.score->accompaniment[state.next_accompaniment].start_sample <= state.position) {
        start_accompaniment(&state.score->accompaniment[state.next_accompaniment++]);
    }
}

static int32_t interpolate(int32_t start, int32_t target)
{
    return start + (target - start) * (int32_t)state.ramp_age / (int32_t)SPECTRAL_RAMP;
}

static void update_voice_control(void)
{
    unsigned h;
    if(state.ramp_age <= SPECTRAL_RAMP) {
        if(state.ramp_age % SPECTRAL_TICK == 0u) {
            if(state.engine == SONG_VOICE_FORMANT) {
                FormantVoice *tract = &state.tract;
                for(unsigned f = 0; f < 3; ++f) {
                    Resonator *band = &tract->band[f];
                    band->a = interpolate(band->start_a, band->target_a);
                }
                tract->gain = interpolate(tract->start_gain, tract->target_gain);
                tract->upper_gain = interpolate(tract->start_upper_gain, tract->target_upper_gain);
            } else {
                for(h = 0u; h < state.harmonic_count; ++h)
                    state.amplitude[h] = (uint16_t)(
                        ((uint32_t)state.start_amplitude[h] * (SPECTRAL_RAMP - state.ramp_age)
                        + (uint32_t)state.target_amplitude[h] * state.ramp_age) / SPECTRAL_RAMP);
            }
        }
        ++state.ramp_age;
    }
    if(state.control_left == 0u) {
        int32_t vibrato = sine_q15(state.vibrato_phase);
        state.vibrato_value = vibrato;
        int32_t delta = (int32_t)((int64_t)state.base_step * vibrato
                / (INT64_C(32768) * 160));
        state.step = (uint32_t)((int64_t)state.base_step + delta);
        state.vibrato_phase += (uint32_t)(
            UINT64_C(4294967296) * 5u * CONTROL_SAMPLES / SCORE_SAMPLE_RATE);
        state.control_left = CONTROL_SAMPLES;
    }
    --state.control_left;
}

static int32_t noise_sample(unsigned kind)
{
    int32_t sample;
    state.random ^= state.random << 13;
    state.random ^= state.random >> 17;
    state.random ^= state.random << 5;
    sample = (int32_t)(state.random >> 16) - 32768;
    state.noise_fast += (sample - state.noise_fast) / 2;
    state.noise_slow += (sample - state.noise_slow) / 8;
    switch(kind) {
        case NOISE_HIGH: return (sample - state.noise_slow) / 2;
        case NOISE_MID: return (state.noise_fast - state.noise_slow) / 2;
        case NOISE_LOW: return state.noise_fast;
        case NOISE_WIDE: return sample;
        default: return 0;
    }
}

static uint32_t noise_envelope(Phone const *phone, uint32_t age, uint32_t duration)
{
    uint32_t gain = Q15_ONE;
    uint32_t remaining;
    if(phone->phone_kind == PHONE_STOP) {
        uint32_t burst = duration / 4u;
        if(burst > 80u) burst = 80u;
        if(burst < 1u) burst = 1u;
        if(age < duration - burst) return 0u;
        age -= duration - burst;
        remaining = burst - 1u - age;
        /* A short release burst at the end of the consonant's closure. */
        gain = remaining * Q15_ONE / burst;
        if(age < 4u && age * Q15_ONE / 4u < gain)
            gain = age * Q15_ONE / 4u;
        return gain;
    }
    if(phone->phone_kind == PHONE_AFFRICATE) {
        uint32_t closure = duration / 3u;
        if(age < closure) return 0u;
        age -= closure;
        duration -= closure;
    }
    remaining = duration - 1u - age;
    if(age < 16u) gain = age * Q15_ONE / 16u;
    if(remaining < 32u && remaining * Q15_ONE / 32u < gain)
        gain = remaining * Q15_ONE / 32u;
    return gain;
}

static int32_t render_formants(void)
{
    FormantVoice *tract = &state.tract;
    if(!tract->active) return 0;

    /* Split a glottal closure pulse between adjacent samples according to
     * the fractional wrap time. The phase increment carries the score's F0. */
    int32_t excitation = tract->pulse_tail;
    tract->pulse_tail = 0;
    uint32_t next = state.phase + state.step;
    if(next < state.phase) {
        /* Approximate 4096 * next / step without a wide multiply. */
        uint32_t scale = (state.step >> 12) + 1u;
        int32_t early = (int32_t)(next / scale);
        excitation += early;
        tract->pulse_tail = 4096 - early;
    }
    int32_t drive = excitation - tract->x2;
    tract->x2 = tract->x1;
    tract->x1 = excitation;

    int32_t y[3];
    for(unsigned f = 0; f < 3; ++f) {
        Resonator *band = &tract->band[f];
        int32_t r2 = radius[f] * radius[f] / 16384;
        int32_t feedback = band->a * band->y1 - r2 * band->y2;
        int32_t value = feedback / 16384 + drive;
        /* Bound the delay line even during abrupt retuning. With |y| <=
         * 30000, both feedback products and their difference fit int32_t. */
        if(value > 30000) value = 30000;
        if(value < -30000) value = -30000;
        band->y2 = band->y1;
        band->y1 = value;
        y[f] = value;
    }
    int32_t signal = y[0] + (2 * y[1] + y[2]) * tract->upper_gain / 4096;
    /* Compress large resonant peaks before applying the mixer's ceiling. */
    if(signal > 6000) signal = 6000 + (signal - 6000) / 4;
    if(signal < -6000) signal = -6000 + (signal + 6000) / 4;
    if(signal > (int32_t)VOICE_PEAK) signal = (int32_t)VOICE_PEAK;
    if(signal < -(int32_t)VOICE_PEAK) signal = -(int32_t)VOICE_PEAK;
    return signal * tract->gain / (int32_t)VOICE_PEAK;
}

static int32_t render_voice(void)
{
    ScoreVoiceEvent const *event = state.event;
    Phone const *phone;
    uint32_t harmonic_phase;
    uint32_t age;
    int32_t periodic = 0;
    int32_t noise = 0;
    unsigned h;
    if(event == NULL || event->phoneme == PH_SIL || event->phoneme == PH_JP_Q) return 0;
    phone = &phones[event->phoneme];
    age = state.position - state.phoneme_start;
    update_voice_control();
    if(state.engine == SONG_VOICE_FORMANT) {
        periodic = render_formants();
    } else {
        harmonic_phase = state.phase;
        for(h = 0u; h < state.harmonic_count; ++h) {
            periodic += sine_q15(harmonic_phase) * state.amplitude[h];
            harmonic_phase += state.phase;
        }
        periodic /= (int32_t)Q15_ONE;
    }
    if(state.release_voice) {
        uint32_t remaining = state.phoneme_end - 1u - state.position;
        if(remaining < VOICE_RELEASE)
            periodic = periodic * (int32_t)remaining / (int32_t)VOICE_RELEASE;
    }
    if(state.noise_amplitude != 0u) {
        noise = noise_sample(phone->noise_kind) * state.noise_amplitude / (int32_t)Q15_ONE;
        noise = noise * (int32_t)noise_envelope(phone, age,
            state.phoneme_end - state.phoneme_start) / (int32_t)Q15_ONE;
    }
    state.phase += state.step;
    return periodic + noise;
}

static uint16_t advance_gain(uint16_t gain, uint16_t target)
{
    if(gain < target) {
        uint32_t next = gain + GAIN_TOGGLE_STEP;
        return (uint16_t)(next > target ? target : next);
    }
    if(gain > target)
        return (uint16_t)((uint32_t)(gain - target) <= GAIN_TOGGLE_STEP
            ? target : gain - GAIN_TOGGLE_STEP);
    return gain;
}

static int32_t accompaniment_wave(AccompVoice const *voice)
{
    int32_t wave = 2 * sine_q15(voice->phase);
    if(voice->partials >= 2u)
        wave += 3 * sine_q15(voice->phase * 2u);
    if(voice->partials >= 3u)
        wave += 3 * sine_q15(voice->phase * 4u);
    return wave / voice->weight;
}

static int32_t render_accompaniment(void)
{
    int32_t result = 0;
    unsigned channel;
    for(channel = 0u; channel < SCORE_ACCOMP_CHANNELS; ++channel) {
        AccompVoice *voice = &state.accompaniment[channel];
        uint32_t age;
        uint32_t remaining;
        uint32_t envelope;
        int32_t sample;
        if(voice->event == NULL) continue;
        age = state.position - voice->event->start_sample;
        remaining = voice->event->duration_samples - 1u - age;
        envelope = voice->decay_q16 >> 16;
        if(age < ACCOMP_ATTACK && age * Q15_ONE / ACCOMP_ATTACK < envelope)
            envelope = age * Q15_ONE / ACCOMP_ATTACK;
        if(remaining < ACCOMP_RELEASE && remaining * Q15_ONE / ACCOMP_RELEASE < envelope)
            envelope = remaining * Q15_ONE / ACCOMP_RELEASE;
        sample = accompaniment_wave(voice) * voice->amplitude / (int32_t)Q15_ONE;
        result += sample * (int32_t)envelope / (int32_t)Q15_ONE;
        voice->phase += voice->step;
        if(voice->decay_q16 > (UINT32_C(16384) << 16) + voice->decay_step)
            voice->decay_q16 -= voice->decay_step;
    }
    state.accompaniment_gain = advance_gain(state.accompaniment_gain,
        state.accompaniment_target);
    result = result * state.accompaniment_gain / (int32_t)Q15_ONE;
    unsigned magnitude = (unsigned)(result < 0 ? -result : result);
    if(magnitude > state.accompaniment_peak)
        state.accompaniment_peak = (uint16_t)magnitude;
    return result;
}

static bool valid_score(Score const *score)
{
    uint32_t voice_end = 0u;
    uint32_t channel_end[SCORE_ACCOMP_CHANNELS] = {0u};
    uint32_t previous_start = 0u;
    unsigned i;
    if(score == NULL || score->total_samples == 0u
            || score->voice_count > SCORE_MAX_VOICE_EVENTS
            || score->accompaniment_count > SCORE_MAX_ACCOMP_EVENTS) return false;
    for(i = 0u; i < score->voice_count; ++i) {
        ScoreVoiceEvent const *e = &score->voices[i];
        if(e->phoneme >= PH_COUNT || e->velocity > 127u
                || (e->flags & ~SCORE_VOICE_CONTINUATION)
                || e->duration_samples == 0u || e->start_sample < voice_end
                || e->start_sample >= score->total_samples
                || e->duration_samples > score->total_samples - e->start_sample
                || (e->phoneme != PH_SIL && e->pitch_millihz == 0u)
                || e->pitch_millihz > 3500000u) return false;
        if((e->flags & SCORE_VOICE_CONTINUATION) && (i == 0u
                || e->start_sample != voice_end || e->phoneme != score->voices[i - 1u].phoneme))
            return false;
        voice_end = e->start_sample + e->duration_samples;
    }
    for(i = 0u; i < score->accompaniment_count; ++i) {
        ScoreAccompEvent const *e = &score->accompaniment[i];
        if(e->channel >= SCORE_ACCOMP_CHANNELS || e->velocity > 127u || e->reserved != 0u
                || e->duration_samples == 0u || e->start_sample < previous_start
                || e->start_sample < channel_end[e->channel]
                || e->start_sample >= score->total_samples
                || e->duration_samples > score->total_samples - e->start_sample
                || e->pitch_millihz == 0u || e->pitch_millihz > 3500000u) return false;
        previous_start = e->start_sample;
        channel_end[e->channel] = e->start_sample + e->duration_samples;
    }
    return true;
}

int song_synth_init(Score const *score, bool accompaniment)
{
    return song_synth_init_engine(score, accompaniment, SONG_VOICE_FORMANT);
}

int song_synth_init_engine(Score const *score, bool accompaniment, SongVoiceEngine engine)
{
    memset(&state, 0, sizeof state);
    if(!valid_score(score) || (engine != SONG_VOICE_FORMANT && engine != SONG_VOICE_ADDITIVE)) return -1;
    state.engine = engine;
    state.score = score;
    state.random = UINT32_C(0x6d2b79f5);
    state.ramp_age = SPECTRAL_RAMP + 1u;
    state.voice_gain = Q15_ONE;
    state.voice_target = Q15_ONE;
    state.accompaniment_gain = accompaniment ? Q15_ONE : 0u;
    state.accompaniment_target = state.accompaniment_gain;
    return 0;
}

void song_synth_set_accompaniment(bool enabled)
{
    state.accompaniment_target = enabled ? Q15_ONE : 0u;
}

void song_synth_set_voice(bool enabled)
{
    state.voice_target = enabled ? Q15_ONE : 0u;
    /* Selecting backing-only before playback must start without a voice. */
    if(state.position == 0u) state.voice_gain = state.voice_target;
}

uint16_t song_synth_accompaniment_peak(void)
{
    return state.accompaniment_peak;
}

uint32_t song_synth_position(void)
{
    return state.position;
}

unsigned song_synth_render(int16_t *out, unsigned capacity)
{
    unsigned count;
    unsigned i;
    if(out == NULL || state.score == NULL || state.position >= state.score->total_samples)
        return 0u;
    count = state.score->total_samples - state.position;
    if(count > capacity) count = capacity;
    for(i = 0u; i < count; ++i) {
        int32_t sample;
        advance_events();
        state.voice_gain = advance_gain(state.voice_gain, state.voice_target);
        sample = render_voice() * (int32_t)state.voice_gain / (int32_t)Q15_ONE;
        sample += render_accompaniment();
        /* Periodic voice <= 10000, noise <= 6500, accompaniment <= 14400.
         * Interpolation and envelopes cannot increase those bounds. All
         * signed arithmetic stays inside int32_t; the sum <= 30900 fits int16_t.
         */
        out[i] = (int16_t)sample;
        ++state.position;
    }
    return count;
}
