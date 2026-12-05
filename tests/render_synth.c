/* Host-only verification renderer. Generated WAVs are not recordings from
 * a calculator and are never used as the calculator's synthesis source.
 */
#include "synth.h"

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

static void put_u16le(FILE *file, uint16_t value)
{
    (void)fputc((int)(value & 255u), file);
    (void)fputc((int)(value >> 8), file);
}

static void put_u32le(FILE *file, uint32_t value)
{
    put_u16le(file, (uint16_t)value);
    put_u16le(file, (uint16_t)(value >> 16));
}

int main(int argc, char **argv)
{
    char *end;
    unsigned long mode;
    double seconds = 4.0;
    uint32_t samples;
    uint32_t remaining;
    int16_t buffer[512];
    FILE *file;

    if (argc < 3 || argc > 4) {
        fprintf(stderr, "Usage: %s OUTPUT.wav MODE[0..2] [SECONDS<=120]\n", argv[0]);
        return 2;
    }
    errno = 0;
    mode = strtoul(argv[2], &end, 10);
    if (errno != 0 || *end != '\0' || end == argv[2] || mode > 2u) {
        fprintf(stderr, "MODE must be 0, 1 or 2.\n");
        return 2;
    }
    if (argc == 4) {
        errno = 0;
        seconds = strtod(argv[3], &end);
        if (errno != 0 || *end != '\0' || end == argv[3] ||
            !(seconds >= 0.001 && seconds <= 120.0)) {
            fprintf(stderr, "SECONDS must be in [0.001, 120].\n");
            return 2;
        }
    }
    samples = (uint32_t)(seconds * SYNTH_SAMPLE_RATE + 0.5);
    file = fopen(argv[1], "wb");
    if (file == NULL) {
        perror(argv[1]);
        return 1;
    }

    (void)fwrite("RIFF", 1u, 4u, file);
    put_u32le(file, 36u + samples * 2u);
    (void)fwrite("WAVEfmt ", 1u, 8u, file);
    put_u32le(file, 16u);
    put_u16le(file, 1u); /* PCM */
    put_u16le(file, 1u); /* Mono */
    put_u32le(file, SYNTH_SAMPLE_RATE);
    put_u32le(file, SYNTH_SAMPLE_RATE * 2u);
    put_u16le(file, 2u);
    put_u16le(file, 16u);
    (void)fwrite("data", 1u, 4u, file);
    put_u32le(file, samples * 2u);

    synth_init((unsigned)mode);
    remaining = samples;
    while (remaining != 0u) {
        unsigned count = remaining > 512u ? 512u : (unsigned)remaining;
        unsigned i;
        synth_render(buffer, count);
        for (i = 0u; i < count; ++i)
            put_u16le(file, (uint16_t)buffer[i]);
        remaining -= count;
    }
    if (ferror(file)) {
        fprintf(stderr, "Error writing %s\n", argv[1]);
        (void)fclose(file);
        return 1;
    }
    if (fclose(file) != 0) {
        perror(argv[1]);
        return 1;
    }
    return 0;
}
