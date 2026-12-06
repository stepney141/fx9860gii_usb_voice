/* Host-only development preview. The calculator uses the same synthesizer;
 * the normal USB receiver never synthesizes a waveform on the PC.
 * Usage: render_song input.CV1 output.wav [0|1 accompaniment] [formant|additive]
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "score.h"
#include "song_synth.h"

static Score score;
static uint8_t file_data[SCORE_MAX_BYTES + 1u];

static void put16le(uint8_t *p, uint16_t value)
{
    p[0] = (uint8_t)value;
    p[1] = (uint8_t)(value >> 8);
}

static void put32le(uint8_t *p, uint32_t value)
{
    p[0] = (uint8_t)value;
    p[1] = (uint8_t)(value >> 8);
    p[2] = (uint8_t)(value >> 16);
    p[3] = (uint8_t)(value >> 24);
}

int main(int argc, char **argv)
{
    FILE *input;
    FILE *output;
    size_t bytes;
    ScoreResult decoded;
    bool accompaniment = true;
    SongVoiceEngine engine = SONG_VOICE_FORMANT;
    uint8_t header[44] = {0};
    uint8_t encoded[512];
    int16_t samples[256];
    unsigned count;
    unsigned i;
    int failed = 0;

    if(argc < 3 || argc > 5
            || (argc >= 4 && strcmp(argv[3], "0") != 0 && strcmp(argv[3], "1") != 0)
            || (argc == 5 && strcmp(argv[4], "formant") != 0 && strcmp(argv[4], "additive") != 0)) {
        fprintf(stderr, "Usage: %s input.CV1 output.wav [0|1 accompaniment] [formant|additive]\n", argv[0]);
        return 2;
    }
    if(argc == 5 && strcmp(argv[4], "additive") == 0) engine = SONG_VOICE_ADDITIVE;
    if(argc >= 4) accompaniment = argv[3][0] == '1';
    input = fopen(argv[1], "rb");
    if(input == NULL) { perror(argv[1]); return 1; }
    bytes = fread(file_data, 1u, sizeof file_data, input);
    failed = ferror(input);
    if(fclose(input) != 0) failed = 1;
    if(failed) { fprintf(stderr, "Could not read score\n"); return 1; }
    decoded = score_decode(file_data, bytes, &score);
    if(decoded != SCORE_OK) {
        fprintf(stderr, "Invalid score: %s\n", score_error_string(decoded));
        return 1;
    }
    if(song_synth_init_engine(&score, accompaniment, engine) != 0) {
        fprintf(stderr, "The synthesizer rejected the decoded score\n");
        return 1;
    }
    memcpy(header, "RIFF", 4u);
    put32le(header + 4u, 36u + score.total_samples * 2u);
    memcpy(header + 8u, "WAVEfmt ", 8u);
    put32le(header + 16u, 16u);
    put16le(header + 20u, 1u);
    put16le(header + 22u, 1u);
    put32le(header + 24u, SCORE_SAMPLE_RATE);
    put32le(header + 28u, SCORE_SAMPLE_RATE * 2u);
    put16le(header + 32u, 2u);
    put16le(header + 34u, 16u);
    memcpy(header + 36u, "data", 4u);
    put32le(header + 40u, score.total_samples * 2u);
    output = fopen(argv[2], "wb");
    if(output == NULL) { perror(argv[2]); return 1; }
    if(fwrite(header, 1u, sizeof header, output) != sizeof header) failed = 1;
    while(!failed && (count = song_synth_render(samples, 256u)) != 0u) {
        for(i = 0u; i < count; ++i) put16le(encoded + 2u * i, (uint16_t)samples[i]);
        if(fwrite(encoded, 2u, count, output) != count) failed = 1;
    }
    if(fclose(output) != 0) failed = 1;
    if(failed || song_synth_position() != score.total_samples) {
        fprintf(stderr, "Could not write complete WAV\n");
        return 1;
    }
    fprintf(stderr, "Rendered %u.%03u s, accompaniment %s\n",
        (unsigned)(score.total_samples / SCORE_SAMPLE_RATE),
        (unsigned)(score.total_samples % SCORE_SAMPLE_RATE * 1000u / SCORE_SAMPLE_RATE),
        accompaniment ? "on" : "off");
    return 0;
}
