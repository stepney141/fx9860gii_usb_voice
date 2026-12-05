#include "score.h"

#include <string.h>

static uint16_t get16(uint8_t const *p)
{
    return (uint16_t)((uint16_t)p[0] | (uint16_t)p[1] << 8);
}

static uint32_t get32(uint8_t const *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 |
        (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

/* CRC-32/ISO-HDLC over bytes 0..27 and 32..end; the CRC field is excluded. */
static uint32_t checksum(uint8_t const *data, size_t size)
{
    uint32_t crc = UINT32_C(0xffffffff);
    for(size_t i = 0; i < size; ++i) {
        if(i >= 28 && i < 32) continue;
        crc ^= data[i];
        for(unsigned b = 0; b < 8; ++b)
            crc = (crc >> 1) ^ ((crc & 1u) ? UINT32_C(0xedb88320) : 0u);
    }
    return ~crc;
}

/* Equal-tempered MIDI notes 24..96, rounded to millihertz. This is a pitch
 * parameter table, not a waveform or a recording. */
static uint32_t const pitch_table[73] = {
    32703u, 34648u, 36708u, 38891u, 41203u, 43654u, 46249u, 48999u,
    51913u, 55000u, 58270u, 61735u, 65406u, 69296u, 73416u, 77782u,
    82407u, 87307u, 92499u, 97999u, 103826u, 110000u, 116541u, 123471u,
    130813u, 138591u, 146832u, 155563u, 164814u, 174614u, 184997u, 195998u,
    207652u, 220000u, 233082u, 246942u, 261626u, 277183u, 293665u, 311127u,
    329628u, 349228u, 369994u, 391995u, 415305u, 440000u, 466164u, 493883u,
    523251u, 554365u, 587330u, 622254u, 659255u, 698456u, 739989u, 783991u,
    830609u, 880000u, 932328u, 987767u, 1046502u, 1108731u, 1174659u, 1244508u,
    1318510u, 1396913u, 1479978u, 1567982u, 1661219u, 1760000u, 1864655u, 1975533u,
    2093005u,
};

static uint32_t samples_at(uint32_t tick, unsigned bpm, unsigned tpq)
{
    return (uint32_t)((uint64_t)tick * SCORE_SAMPLE_RATE * 60u / (bpm * tpq));
}

ScoreResult score_decode(uint8_t const *data, size_t size, Score *out)
{
    if(!data || !out) return SCORE_BAD_ARGUMENT;
    out->voice_count = 0;
    out->accompaniment_count = 0;
    out->total_samples = 0;
    if(size < SCORE_HEADER_BYTES || size > SCORE_MAX_BYTES)
        return SCORE_BAD_LENGTH;
    if(memcmp(data, "CVSCORE1", 8) != 0 || get16(data + 8) != SCORE_SAMPLE_RATE)
        return SCORE_BAD_HEADER;
    unsigned tpq = get16(data + 10), bpm = get16(data + 12);
    unsigned vc = get16(data + 14), ac = get16(data + 16);
    uint32_t ticks = get32(data + 20), payload_size = get32(data + 24);
    if(tpq < 24 || tpq > 960 || bpm < 40 || bpm > 240 ||
        get16(data + 18) != 0 || vc == 0 || vc > SCORE_MAX_VOICE_EVENTS ||
        ac > SCORE_MAX_ACCOMP_EVENTS || ticks == 0)
        return SCORE_BAD_HEADER;
    uint64_t total64 = (uint64_t)ticks * SCORE_SAMPLE_RATE * 60u / (bpm * tpq);
    if(total64 == 0 || total64 > SCORE_SAMPLE_RATE * SCORE_MAX_SECONDS)
        return SCORE_BAD_HEADER;
    if(payload_size != SCORE_EVENT_BYTES * (vc + ac) ||
        size != SCORE_HEADER_BYTES + payload_size)
        return SCORE_BAD_LENGTH;
    if(checksum(data, size) != get32(data + 28)) return SCORE_BAD_CHECKSUM;

    uint32_t previous_voice_end = 0;
    uint32_t channel_end[SCORE_ACCOMP_CHANNELS] = {0};
    uint32_t previous_accomp_start = 0;
    for(unsigned i = 0; i < vc + ac; ++i) {
        uint8_t const *p = data + SCORE_HEADER_BYTES + i * SCORE_EVENT_BYTES;
        uint32_t start = get32(p), duration = get16(p + 4);
        unsigned note = p[6], kind = p[7], velocity = p[8];
        if(!duration || start >= ticks || duration > ticks - start ||
            note < 24 || note > 96 || velocity > 127 || get16(p + 10))
            return SCORE_BAD_EVENT;
        uint32_t begin = samples_at(start, bpm, tpq);
        uint32_t length = samples_at(start + duration, bpm, tpq) - begin;
        if(!length) return SCORE_BAD_EVENT;
        uint32_t pitch = pitch_table[note - 24];
        if(i < vc) {
            unsigned flags = p[9];
            if(note < 36 || note > 84 || kind >= PH_COUNT ||
                start < previous_voice_end || (flags & ~SCORE_VOICE_CONTINUATION))
                return SCORE_BAD_EVENT;
            if((flags & SCORE_VOICE_CONTINUATION) && (i == 0u
                    || start != previous_voice_end || kind != out->voices[i - 1u].phoneme))
                return SCORE_BAD_EVENT;
            previous_voice_end = start + duration;
            out->voices[i] = (ScoreVoiceEvent){
                begin, length, pitch, (uint8_t)kind, (uint8_t)velocity, (uint16_t)flags};
        } else {
            if(p[9] || kind >= SCORE_ACCOMP_CHANNELS || start < previous_accomp_start ||
                start < channel_end[kind])
                return SCORE_BAD_EVENT;
            previous_accomp_start = start;
            channel_end[kind] = start + duration;
            out->accompaniment[i - vc] = (ScoreAccompEvent){
                begin, length, pitch, (uint8_t)kind, (uint8_t)velocity, 0};
        }
    }
    out->total_samples = (uint32_t)total64;
    out->voice_count = (uint16_t)vc;
    out->accompaniment_count = (uint16_t)ac;
    return SCORE_OK;
}

ScoreResult score_decode_in_place(Score *score, size_t size)
{
    enum { MAX_WIRE_SIZE = SCORE_HEADER_BYTES +
        SCORE_EVENT_BYTES * (SCORE_MAX_VOICE_EVENTS + SCORE_MAX_ACCOMP_EVENTS) };
    _Static_assert(sizeof(Score) >= MAX_WIRE_SIZE + offsetof(Score, voices),
        "The score header must not overlap the input file");
    _Static_assert(sizeof(ScoreVoiceEvent) >= SCORE_EVENT_BYTES &&
        sizeof(ScoreAccompEvent) >= SCORE_EVENT_BYTES,
        "Output events must be at least as wide as file events");
    _Static_assert(offsetof(Score, accompaniment) +
        SCORE_EVENT_BYTES * SCORE_MAX_ACCOMP_EVENTS <= sizeof(Score),
        "Voice output must not overwrite unread accompaniment");
    if(score == NULL) return SCORE_BAD_ARGUMENT;
    if(size < SCORE_HEADER_BYTES || size > MAX_WIRE_SIZE) return SCORE_BAD_LENGTH;
    /* Pack the input against the end. Each output event is larger than its
     * input so the gap shrinks during each track, but the output for the
     * last event of a track stops before the next track's input. */
    uint8_t *storage = (uint8_t *)score;
    uint8_t *data = storage + sizeof *score - size;
    memmove(data, storage, size);
    return score_decode(data, size, score);
}

char const *score_error_string(ScoreResult result)
{
    switch(result) {
    case SCORE_OK: return "OK";
    case SCORE_BAD_ARGUMENT: return "Bad argument";
    case SCORE_BAD_HEADER: return "Bad header";
    case SCORE_BAD_LENGTH: return "Bad file length";
    case SCORE_BAD_CHECKSUM: return "Bad checksum";
    case SCORE_BAD_EVENT: return "Bad score event";
    default: return "Unknown error";
    }
}
