#ifndef CALCVOICE_SCORE_H
#define CALCVOICE_SCORE_H

#include <stddef.h>
#include <stdint.h>

#define SCORE_SAMPLE_RATE 8000u
#define SCORE_MAX_VOICE_EVENTS 320u
#define SCORE_MAX_ACCOMP_EVENTS 256u
#define SCORE_MAX_BYTES 8192u
#define SCORE_MAX_SECONDS 600u
#define SCORE_HEADER_BYTES 32u
#define SCORE_EVENT_BYTES 12u
#define SCORE_ACCOMP_CHANNELS 3u
#define SCORE_VOICE_CONTINUATION 1u

/* Stable file-format IDs. Diphthongs are expanded by the score compiler. */
enum ScorePhoneme {
    PH_SIL = 0,
    PH_AA, PH_AE, PH_AH, PH_AO, PH_EH, PH_ER, PH_IH, PH_IY, PH_UH, PH_UW,
    PH_B, PH_D, PH_G, PH_P, PH_T, PH_K,
    PH_M, PH_N, PH_NG, PH_L, PH_R, PH_W, PH_Y,
    PH_F, PH_V, PH_TH, PH_DH, PH_S, PH_Z, PH_SH, PH_ZH, PH_HH, PH_CH, PH_JH,
    /* Append-only Japanese approximation. Existing English IDs stay stable. */
    PH_JP_A, PH_JP_I, PH_JP_U, PH_JP_E, PH_JP_O, PH_JP_N, PH_JP_R, PH_JP_Q,
    PH_COUNT
};

typedef struct {
    uint32_t start_sample;
    uint32_t duration_samples;
    uint32_t pitch_millihz;
    uint8_t phoneme;
    uint8_t velocity; /* 0..127 */
    uint16_t flags; /* SCORE_VOICE_CONTINUATION keeps the previous phoneme active. */
} ScoreVoiceEvent;

typedef struct {
    uint32_t start_sample;
    uint32_t duration_samples;
    uint32_t pitch_millihz;
    uint8_t channel; /* 0: bass, 1/2: the two upper accompaniment voices */
    uint8_t velocity; /* 0..127 */
    uint16_t reserved;
} ScoreAccompEvent;

typedef struct {
    uint32_t total_samples;
    uint16_t voice_count;
    uint16_t accompaniment_count;
    ScoreVoiceEvent voices[SCORE_MAX_VOICE_EVENTS];
    ScoreAccompEvent accompaniment[SCORE_MAX_ACCOMP_EVENTS];
} Score;

typedef enum {
    SCORE_OK = 0,
    SCORE_BAD_ARGUMENT,
    SCORE_BAD_HEADER,
    SCORE_BAD_LENGTH,
    SCORE_BAD_CHECKSUM,
    SCORE_BAD_EVENT
} ScoreResult;

/* Decode and validate an entire CVSCORE1 file before opening USB. No heap or
 * OS I/O is used. On failure the caller must not use the output Score. */
ScoreResult score_decode(uint8_t const *data, size_t size, Score *out);

/* Decode a file read into the first size bytes of score, reusing its storage. */
ScoreResult score_decode_in_place(Score *score, size_t size);
char const *score_error_string(ScoreResult result);

#endif
