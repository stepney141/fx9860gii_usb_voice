/* CalcVoice: SH4 fx-9860GII -> USB bulk -> host PCM player.
 *
 * No samples are read from a recording. A small score is loaded before USB
 * starts; song_synth.c computes the voice and accompaniment sample by sample.
 * The USB packet buffer and completion flag have static lifetime because the
 * final USB commit is asynchronous. The host must drain through the END frame.
 * Do not use getkey() (which can switch to the CASIO OS) while USB is open.
 */
#include <gint/cpu.h>
#include <gint/display.h>
#include <gint/hardware.h>
#include <gint/keyboard.h>
#include <gint/usb.h>
#include <gint/usb-ff-bulk.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#include "synth.h"
#include "score.h"
#include "song_io.h"
#include "song_synth.h"

enum { BLOCK_SAMPLES = 256, TONE_SECONDS = 12, FLAG_END = 1 };
static int16_t samples[BLOCK_SAMPLES];
static uint8_t payload[12 + 2 * BLOCK_SAMPLES] __attribute__((aligned(4)));
static usb_fxlink_header_t header;
static volatile int commit_done;
static bool stop_requested;
static bool tone_mode;
static bool loop_enabled;
static bool accompaniment = true;
static bool backing_only;
static SongFileName selected_song;
static uint16_t accompaniment_notes;
static uint32_t generated_samples;
static uint32_t total_samples;
static char const *screen_status = "Start PC receiver";
static usb_interface_t const *interfaces[] = { &usb_ff_bulk, NULL };

_Static_assert(sizeof(usb_fxlink_header_t) == 44,
    "This program requires the 44-byte fxlink v1 header");

static void put16le(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static void put32le(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static void show_loop(void)
{
    dtext(1, 56, C_BLACK, loop_enabled ? "F5 loop ON" : "F5 loop OFF");
}

static void screen(char const *status)
{
    screen_status = status;
    dclear(C_WHITE);
    dtext(1, 1, C_BLACK, tone_mode ? "CVoice / 440 Hz"
        : backing_only ? "CVoice / back only" : "CVoice / song");
    if(!tone_mode && backing_only)
        dprint(1, 13, C_BLACK, "Notes %u Max %u", (unsigned)accompaniment_notes,
            (unsigned)song_synth_accompaniment_peak());
    else if(!tone_mode)
        dprint(1, 13, C_BLACK, "File: %s", selected_song);
    if(tone_mode)
        dtext(1, 23, C_BLACK, "440 Hz test tone");
    else
        dprint(1, 23, C_BLACK, "F2 back %s F4 %s", accompaniment ? "ON" : "OFF",
            backing_only ? "mix" : "only");
    dtext(1, 35, C_BLACK, status);
    dprint(1, 47, C_BLACK, "%u.%u/%u.%us EXIT",
        (unsigned)(generated_samples / SYNTH_SAMPLE_RATE),
        (unsigned)(generated_samples / (SYNTH_SAMPLE_RATE / 10) % 10),
        (unsigned)(total_samples / SYNTH_SAMPLE_RATE),
        (unsigned)(total_samples / (SYNTH_SAMPLE_RATE / 10) % 10));
    show_loop();
    dupdate();
}

static void poll_keys(void)
{
    key_event_t ev;
    while((ev = pollevent()).type != KEYEV_NONE) {
        if(ev.type != KEYEV_DOWN) continue;
        if(ev.key == KEY_EXIT) stop_requested = true;
        if(ev.key == KEY_F5) {
            loop_enabled = !loop_enabled;
            screen(screen_status);
        }
        if(ev.key == KEY_F2) {
            accompaniment = !accompaniment;
            if(!tone_mode) song_synth_set_accompaniment(accompaniment);
            screen(screen_status);
        }
        if(!tone_mode && (ev.key == KEY_F4 || ev.key == KEY_F1)) {
            backing_only = ev.key == KEY_F4 && !backing_only;
            if(backing_only) {
                accompaniment = true;
                song_synth_set_accompaniment(true);
            }
            song_synth_set_voice(!backing_only);
            screen(screen_status);
        }
    }
}

/* A 568-byte regular frame fits the ff-bulk interface's 2048-byte FIFO.
 * Writes fill the FIFO; the asynchronous commit waits for the host to read.
 * Normal stop is cooperative: finish this commit, then send an END frame.
 * There is no claimed recovery from physical USB removal in this prototype.
 */
static int send_frame(int pipe, uint32_t seq, unsigned count, unsigned flags)
{
    put32le(payload, SYNTH_SAMPLE_RATE);
    put32le(payload + 4, seq);
    put16le(payload + 8, (uint16_t)count);
    put16le(payload + 10, (uint16_t)flags);
    for(unsigned i = 0; i < count; ++i)
        put16le(payload + 12 + 2 * i, (uint16_t)samples[i]);

    unsigned size = 12 + 2 * count;
    if(!usb_fxlink_fill_header(&header, "calcvoice", "pcm_s16le", size))
        return -100;
    int rc = usb_write_sync(pipe, &header, sizeof header, false);
    if(rc != 0) return rc;
    rc = usb_write_sync(pipe, payload, size, false);
    if(rc != 0) return rc;

    commit_done = 0;
    rc = usb_commit_async(pipe, GINT_CALL_SET(&commit_done));
    if(rc != 0) return rc;
    while(!commit_done) {
        poll_keys();
        if(!commit_done) sleep();
    }
    return 0;
}

static void wait_exit(void)
{
    while(getkey().key != KEY_EXIT) {}
}

/* Scroll by one character only if the rest of the name extends off screen. */
static size_t scroll_name(char const *name, size_t offset, int width, int key)
{
    if(key == KEY_LEFT && offset > 0) return offset - 1;
    if(key == KEY_RIGHT) {
        int remaining_width;
        dsize(name + offset, NULL, &remaining_width, NULL);
        if(remaining_width > width) return offset + 1;
    }
    return offset;
}

/* All menu input and CASIO storage operations finish before USB opens. */
static int start_menu(void)
{
    size_t offset = 0;
    bool has_song = selected_song[0] != '\0';
    for(;;) {
        dclear(C_WHITE);
        dtext(1, 1, C_BLACK, tone_mode ? "CVoice / 440 Hz"
            : backing_only ? "CVoice / back only" : "CVoice / song");
        if(has_song) {
            dtext(1, 12, C_BLACK, "File:");
            dtext(30, 12, C_BLACK, selected_song + offset);
            dtext(1, 24, C_BLACK, "F1 song  F3 tone");
            dprint(1, 36, C_BLACK, "F2 back %s F4 %s", accompaniment ? "ON" : "OFF",
                backing_only ? "mix" : "only");
        }
        dtext(1, 46, C_BLACK, "EXE start  F6 files");
        show_loop();
        dupdate();
        int key = getkey().key;
        if(key == KEY_EXIT || key == KEY_EXE || key == KEY_F6) return key;
        if(key == KEY_F5) loop_enabled = !loop_enabled;
        if(!has_song) continue;
        offset = scroll_name(selected_song, offset, DWIDTH - 30, key);
        if(key == KEY_F1) { tone_mode = false; backing_only = false; }
        if(key == KEY_F3) { tone_mode = true; backing_only = false; }
        if(key == KEY_F2) accompaniment = !accompaniment;
        if(key == KEY_F4) {
            tone_mode = false;
            backing_only = !backing_only;
            if(backing_only) accompaniment = true;
        }
    }
}

static void memory_error(char const *purpose)
{
    dclear(C_WHITE);
    dtext(1, 1, C_BLACK, "Not enough memory");
    dtext(1, 17, C_BLACK, purpose);
    dtext(1, 35, C_BLACK, "EXIT: return");
    dupdate();
    wait_exit();
}

static int pick_song(SongFileName const *files, size_t count, int scan_error,
    size_t *selected)
{
    if(count == 0) {
        dclear(C_WHITE);
        if(scan_error)
            dprint(1, 1, C_BLACK, "File list error %d", scan_error);
        else {
            dtext(1, 1, C_BLACK, "No .CV1 files");
            dtext(1, 17, C_BLACK, "Transfer a .CV1 file");
        }
        dtext(1, 54, C_BLACK, "F3 tone  EXIT quit");
        dupdate();
        int key;
        do {
            key = getkey().key;
        } while(key != KEY_EXIT && key != KEY_F3);
        return key;
    }

    enum { ROWS = 4 };
    size_t offset = 0;
    for(;;) {
        dclear(C_WHITE);
        dprint(1, 1, C_BLACK, "Choose song %u/%u", (unsigned)*selected + 1,
            (unsigned)count);
        size_t first = *selected / ROWS * ROWS;
        for(size_t i = first; i < first + ROWS && i < count; ++i) {
            int y = 12 + (int)(i - first) * 10;
            if(i == *selected) dtext(1, y, C_BLACK, ">");
            dtext(10, y, C_BLACK, files[i] + (i == *selected ? offset : 0));
        }
        dtext(1, 54, C_BLACK, "EXE select EXIT quit");
        dupdate();
        int key = getkey().key;
        if(key == KEY_EXIT || key == KEY_EXE) return key;
        if(key == KEY_UP && *selected > 0) {
            --*selected;
            offset = 0;
        } else if(key == KEY_DOWN && *selected + 1 < count) {
            ++*selected;
            offset = 0;
        } else {
            offset = scroll_name(files[*selected], offset, DWIDTH - 10, key);
        }
    }
}

static bool load_score(Score *score)
{
    size_t loaded = 0;
    int file_error;
    SongIoResult io = song_io_load(selected_song, (uint8_t *)score, SCORE_MAX_BYTES,
        &loaded, &file_error);
    if(io != SONG_IO_OK) {
        dclear(C_WHITE);
        dtext(1, 1, C_BLACK, "Could not load file");
        dtext(1, 12, C_BLACK, selected_song);
        dprint(1, 23, C_BLACK, "stage %d OS %d", (int)io, file_error);
        dtext(1, 42, C_BLACK, "EXIT: choose again");
        dupdate();
        wait_exit();
        return false;
    }
    ScoreResult parsed = score_decode_in_place(score, loaded);
    if(parsed != SCORE_OK) {
        dclear(C_WHITE);
        dtext(1, 1, C_BLACK, "Invalid score");
        dtext(1, 17, C_BLACK, score_error_string(parsed));
        dtext(1, 35, C_BLACK, "EXIT: choose again");
        dupdate();
        wait_exit();
        return false;
    }
    return true;
}

/* A single heap block covers the directory snapshot, file bytes, and decoded
 * events. The fx-9860GII heap has to fit gint's allocations as well. */
typedef union {
    SongFileName files[SONG_FILE_LIMIT];
    Score score;
} SongStorage;

_Static_assert(sizeof(Score) >= SCORE_MAX_BYTES, "Score must fit the file read buffer");

static bool prepare_song(SongStorage *storage)
{
    size_t selected = 0;
    for(;;) {
        size_t count = 0;
        int scan_error = song_io_list(storage->files, SONG_FILE_LIMIT, &count);
        if(selected >= count) selected = count ? count - 1 : 0;
        int key = pick_song(storage->files, count, scan_error, &selected);
        if(key == KEY_EXIT) return false;
        if(key == KEY_F3) {
            selected_song[0] = '\0';
            tone_mode = true;
            backing_only = false;
        } else {
            strcpy(selected_song, storage->files[selected]);
            if(!load_score(&storage->score)) continue;
            accompaniment_notes = storage->score.accompaniment_count;
        }
        key = start_menu();
        if(key != KEY_F6) return key == KEY_EXE;
    }
}

static bool start_pass(Score const *score)
{
    if(tone_mode) {
        synth_init(SYNTH_MODE_TONE);
        total_samples = SYNTH_SAMPLE_RATE * TONE_SECONDS;
    } else {
        if(song_synth_init(score, accompaniment) != 0) return false;
        song_synth_set_voice(!backing_only);
        total_samples = score->total_samples;
    }
    generated_samples = 0;
    return true;
}

int main(void)
{
    if(!isSH4()) {
        dclear(C_WHITE);
        dtext(1, 1, C_BLACK, "SH4 model required");
        dtext(1, 15, C_BLACK, "USB POWER GRAPHIC 2");
        dtext(1, 35, C_BLACK, "EXIT: return");
        dupdate();
        wait_exit();
        return 0;
    }

    int exit_code = 0;
    SongStorage *storage = malloc(sizeof *storage);
    if(storage == NULL) {
        memory_error("Song data");
        return 1;
    }
    if(!prepare_song(storage)) goto cleanup;
    Score *score = &storage->score;
    if(!start_pass(score)) {
        exit_code = 1;
        goto cleanup;
    }
    screen("Start PC receiver");
    int rc = usb_open(interfaces, GINT_CALL_NULL);
    if(rc != 0) {
        screen("USB open failed");
        wait_exit();
        exit_code = 1;
        goto cleanup;
    }
    while(!usb_is_open() && !stop_requested) {
        poll_keys();
        if(!usb_is_open() && !stop_requested) sleep();
    }
    if(stop_requested) {
        usb_close();
        goto cleanup;
    }

    int pipe = usb_ff_bulk_output();
    screen("Streaming to PC");
    uint32_t sequence = 0;
    unsigned remaining = total_samples;
    unsigned last_second = 0;
    while(remaining && !stop_requested) {
        poll_keys();
        if(stop_requested) break;
        unsigned n = remaining < BLOCK_SAMPLES ? remaining : BLOCK_SAMPLES;
        if(tone_mode) synth_render(samples, n);
        else {
            unsigned rendered = song_synth_render(samples, n);
            if(rendered != n) { rc = -101; break; }
        }
        /* Fade the last normal block to zero to avoid an abrupt end. */
        if(remaining == n && n > 1) {
            for(unsigned i = 0; i < n; ++i)
                samples[i] = (int16_t)((int32_t)samples[i]
                    * (int32_t)(n - 1 - i) / (int32_t)(n - 1));
        }
        rc = send_frame(pipe, sequence, n, 0);
        if(rc != 0) break;
        ++sequence;
        remaining -= n;
        generated_samples += n;
        if(!remaining && loop_enabled && !stop_requested) {
            if(!start_pass(score)) { rc = -101; break; }
            remaining = total_samples;
        }
        unsigned second = generated_samples / SYNTH_SAMPLE_RATE;
        if(second != last_second) {
            last_second = second;
            screen("Streaming to PC");
        }
    }
    if(rc == 0) rc = send_frame(pipe, sequence, 0, FLAG_END);
    usb_close();
    screen(rc == 0 ? "Done. EXIT: return" : "USB error. EXIT");
    wait_exit();
    exit_code = rc == 0 ? 0 : 1;
cleanup:
    /* The song synthesizer borrows Score. It is no longer called here;
     * all successful USB opens have been closed before reaching cleanup. */
    free(storage);
    return exit_code;
}
