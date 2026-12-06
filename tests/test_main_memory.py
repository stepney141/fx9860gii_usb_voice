"""Check actual main.c with host-only gint, USB and synthesis stubs.

The object-size guard detects large writable globals returning to main.c.
Allocation lifetimes are checked at each mocked loader/synth/USB boundary.
This does not execute gint, BFile or SH4 code and does not replace linking
with the actual SH4 linker script or measuring the calculator's heap.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]

GINT_HEADER = r"""
#ifndef TEST_MAIN_GINT_STUB_H
#define TEST_MAIN_GINT_STUB_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
enum { C_WHITE = 0, C_BLACK = 1 };
enum { KEYEV_NONE = 0, KEYEV_DOWN = 1 };
enum { KEY_EXIT = 1, KEY_EXE, KEY_F1, KEY_F2, KEY_F3, KEY_F4, KEY_F5, KEY_F6,
    KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT };
#define DWIDTH 128
typedef struct { int type, key; } key_event_t;
typedef struct { volatile int *target; } gint_call_t;
typedef struct { int unused; } usb_interface_t;
typedef struct {
    uint32_t version, size, transfer_size;
    char application[16], type[16];
} usb_fxlink_header_t;
#define GINT_CALL_NULL ((gint_call_t){NULL})
#define GINT_CALL_SET(pointer) ((gint_call_t){(pointer)})
extern usb_interface_t const usb_ff_bulk;
int isSH4(void);
void test_sleep(void);
#define sleep test_sleep
void dclear(int);
void dtext(int, int, int, char const *);
void dsize(char const *, void const *, int *, int *);
void dprint(int, int, int, char const *, ...);
void dupdate(void);
key_event_t getkey(void);
key_event_t pollevent(void);
int usb_open(usb_interface_t const **, gint_call_t);
bool usb_is_open(void);
void usb_close(void);
int usb_ff_bulk_output(void);
bool usb_fxlink_fill_header(usb_fxlink_header_t *, char const *, char const *, unsigned);
int usb_write_sync(int, void const *, size_t, bool);
int usb_commit_async(int, gint_call_t);
#endif
"""

HARNESS_SOURCE = r"""
#include <gint/stub.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "score.h"
#include "song_io.h"
#include "song_synth.h"
#include "synth.h"
int calcvoice_main(void);
usb_interface_t const usb_ff_bulk = {0};
typedef struct { void *pointer; size_t size; bool live; } Allocation;
static Allocation allocations[4];
static char const *scenario;
static unsigned allocation_calls, allocated, released, open_calls, close_calls;
static unsigned render_calls, tone_render_calls, commits, decode_calls, menu_keys;
static unsigned load_calls, scripted_keys, scrolled_names;
static bool picker_entered, stream_f5_delivered;
static bool ready, menu_started, usb_active, exit_delivered;
static bool voice_enabled = true, backing_enabled, initial_backing, f4_delivered;
static unsigned voice_enable_calls, voice_disable_calls, backing_enable_calls;
static unsigned voice_renders, backing_only_renders, diagnostic_displays, diagnostic_peak;
static unsigned receiver_prompt_displays;
static Score const *borrowed;
static volatile int *pending_commit;
static char const long_song[] = "Second song with a considerably longer name.CV1";

static void fail(char const *message)
{
    fprintf(stderr, "memory/lifetime invariant failed (%s): %s\n", scenario, message);
    exit(90);
}
static bool is(char const *name) { return strcmp(scenario, name) == 0; }
static Allocation *allocation_for(void const *pointer)
{
    for(unsigned i = 0; i < allocated; ++i)
        if(allocations[i].pointer == pointer) return &allocations[i];
    return NULL;
}
static void require_live(void const *pointer, size_t minimum)
{
    Allocation *a = allocation_for(pointer);
    if(a == NULL || !a->live || a->size < minimum)
        fail("consumer received freed, missing, or undersized memory");
}
void *tracked_malloc(size_t size)
{
    ++allocation_calls;
    if(allocation_calls != 1u || size != sizeof(Score))
        fail("song picker and decoder must share one score-sized allocation");
    if(is("alloc_score")) return NULL;
    void *pointer = malloc(size);
    if(pointer == NULL) fail("host malloc failed");
    allocations[allocated++] = (Allocation){pointer, size, true};
    memset(pointer, 0xa5, size);
    return pointer;
}
void tracked_free(void *pointer)
{
    if(pointer == NULL) return;
    Allocation *a = allocation_for(pointer);
    if(a == NULL || !a->live) fail("invalid or double free");
    if(pointer == borrowed && usb_active) fail("Score freed before USB close");
    a->live = false;
    ++released;
    /* Quarantine until the scenario ends: address reuse cannot hide a UAF.
     * Production main.c calls its normal free() at this same boundary. */
    memset(pointer, 0xdd, a->size);
}
int isSH4(void) { return 1; }
void dclear(int c) { (void)c; }
void dtext(int x, int y, int c, char const *s)
{
    (void)x; (void)c;
    if(y == 35 && strcmp(s, "Start PC receiver") == 0) ++receiver_prompt_displays;
    if(strcmp(s, long_song + 1) == 0) ++scrolled_names;
}
void dsize(char const *s, void const *font, int *w, int *h)
{
    (void)font;
    if(w) *w = (int)strlen(s) * 6;
    if(h) *h = 7;
}
void dprint(int x, int y, int c, char const *s, ...)
{
    (void)x; (void)y; (void)c;
    if(strcmp(s, "Notes %u Max %u") == 0) {
        va_list args;
        va_start(args, s);
        unsigned notes = va_arg(args, unsigned);
        unsigned peak = va_arg(args, unsigned);
        va_end(args);
        if(notes != 2u) fail("diagnostic lost the decoded accompaniment count");
        ++diagnostic_displays;
        if(peak > diagnostic_peak) diagnostic_peak = peak;
    }
}
void dupdate(void) {}
key_event_t getkey(void)
{
    if(usb_active) fail("getkey called while USB active");
    if(is("reselect")) {
        static int const keys[] = {KEY_EXE, KEY_F6, KEY_DOWN, KEY_RIGHT, KEY_EXE,
            KEY_RIGHT, KEY_EXE};
        if(scripted_keys < sizeof keys / sizeof *keys)
            return (key_event_t){KEYEV_DOWN, keys[scripted_keys++]};
        return (key_event_t){KEYEV_DOWN, KEY_EXIT};
    }
    if(is("retry_open")) {
        static int const keys[] = {KEY_EXE, KEY_EXIT, KEY_DOWN, KEY_EXE, KEY_EXE};
        if(scripted_keys < sizeof keys / sizeof *keys)
            return (key_event_t){KEYEV_DOWN, keys[scripted_keys++]};
        return (key_event_t){KEYEV_DOWN, KEY_EXIT};
    }
    if(is("empty_list") || is("scan_fail")) {
        static int const keys[] = {KEY_DOWN, KEY_EXE, KEY_EXIT};
        if(scripted_keys < sizeof keys / sizeof *keys)
            return (key_event_t){KEYEV_DOWN, keys[scripted_keys++]};
        return (key_event_t){KEYEV_DOWN, KEY_EXIT};
    }
    if(is("empty_tone")) {
        static int const keys[] = {KEY_EXE, KEY_F3, KEY_F1, KEY_EXE};
        if(scripted_keys < sizeof keys / sizeof *keys)
            return (key_event_t){KEYEV_DOWN, keys[scripted_keys++]};
        return (key_event_t){KEYEV_DOWN, KEY_EXIT};
    }
    if(!picker_entered && !is("alloc_score") && !is("picker_cancel")) {
        picker_entered = true;
        return (key_event_t){KEYEV_DOWN, KEY_EXE};
    }
    if(!ready || menu_started || is("menu_cancel"))
        return (key_event_t){KEYEV_DOWN, KEY_EXIT};
    if(is("loop_off") && menu_keys++ == 0u)
        return (key_event_t){KEYEV_DOWN, KEY_F5};
    if(is("tone") && menu_keys++ == 0u)
        return (key_event_t){KEYEV_DOWN, KEY_F3};
    if(is("backing_menu") || is("backing_menu_song")) {
        static int const keys[] = {KEY_F2, KEY_F4, KEY_F1};
        unsigned length = is("backing_menu_song") ? 3u : 2u;
        if(menu_keys < length) return (key_event_t){KEYEV_DOWN, keys[menu_keys++]};
    }
    if((is("backing_wait") || is("backing_stream")) && menu_keys++ == 0u)
        return (key_event_t){KEYEV_DOWN, KEY_F2};
    menu_started = true;
    return (key_event_t){KEYEV_DOWN, KEY_EXE};
}
key_event_t pollevent(void)
{
    if(usb_active && !f4_delivered && (is("backing_wait")
            || (is("backing_stream") && commits > 0u))) {
        f4_delivered = true;
        return (key_event_t){KEYEV_DOWN, KEY_F4};
    }
    if(!stream_f5_delivered && ((is("loop_exit") && commits == 1u)
            || (is("loop_off") && commits == 3u))) {
        stream_f5_delivered = true;
        return (key_event_t){KEYEV_DOWN, KEY_F5};
    }
    bool cancel = (is("loop_exit") && commits == 3u) || is("wait_cancel") || (is("stream_cancel") && commits > 0u);
    if(usb_active && cancel && !exit_delivered) {
        exit_delivered = true;
        return (key_event_t){KEYEV_DOWN, KEY_EXIT};
    }
    return (key_event_t){KEYEV_NONE, 0};
}
void test_sleep(void)
{
    if(borrowed != NULL) require_live(borrowed, sizeof *borrowed);
    if(pending_commit != NULL) { *pending_commit = 1; pending_commit = NULL; }
}
int song_io_list(SongFileName *files, size_t capacity, size_t *count)
{
    require_live(files, SONG_FILE_LIMIT * sizeof *files);
    if(usb_active || capacity != SONG_FILE_LIMIT) fail("unexpected directory scan");
    *count = 0;
    if(is("empty_list") || is("empty_tone")) return 0;
    if(is("scan_fail")) return -31;
    strcpy(files[(*count)++], "FIRST.CV1");
    if(is("reselect") || is("retry_open")) strcpy(files[(*count)++], long_song);
    return 0;
}

SongIoResult song_io_load(char const *name, uint8_t *buffer, size_t capacity,
    size_t *loaded_size, int *os_error)
{
    require_live(buffer, SCORE_MAX_BYTES);
    if(capacity != SCORE_MAX_BYTES) fail("raw capacity became sizeof(pointer)");
    if(usb_active) fail("file load overlapped USB");
    ++load_calls;
    if(strcmp(name, load_calls == 1 ? "FIRST.CV1" : long_song) != 0)
        fail("loaded the wrong selection");
    *os_error = 0; *loaded_size = 0;
    if(is("read_fail")) { *os_error = -31; return SONG_IO_READ; }
    if(is("retry_open") && load_calls == 1) { *os_error = -1; return SONG_IO_OPEN; }
    buffer[0] = 0x42; *loaded_size = 1u;
    return SONG_IO_OK;
}
ScoreResult score_decode_in_place(Score *out, size_t size)
{
    ++decode_calls;
    require_live(out, sizeof *out);
    if(size != 1u || ((uint8_t const *)out)[0] != 0x42) fail("wrong raw decode input");
    if(is("decode_fail")) return SCORE_BAD_CHECKSUM;
    memset(out, 0, sizeof *out);
    out->total_samples = 512u; out->voice_count = 1u;
    out->voices[0] = (ScoreVoiceEvent){0u, 512u, 220000u, PH_AA, 100u, 0u};
    out->accompaniment_count = 2u;
    out->accompaniment[0] = (ScoreAccompEvent){0u, 512u, 110000u, 0u, 50u, 0u};
    out->accompaniment[1] = (ScoreAccompEvent){0u, 512u, 220000u, 1u, 50u, 0u};
    ready = true;
    return SCORE_OK;
}
char const *score_error_string(ScoreResult r)
{ (void)r; return "test decode failure"; }
int song_synth_init(Score const *score, bool accompaniment)
{
    initial_backing = backing_enabled = accompaniment;
    voice_enabled = true;
    require_live(score, sizeof *score); borrowed = score;
    return is("synth_fail") ? -1 : 0;
}
unsigned song_synth_render(int16_t *out, unsigned capacity)
{
    require_live(borrowed, sizeof *borrowed); ++render_calls;
    if(voice_enabled) ++voice_renders;
    else if(backing_enabled) ++backing_only_renders;
    memset(out, 0, capacity * sizeof *out);
    return capacity;
}
void song_synth_set_accompaniment(bool enabled)
{
    require_live(borrowed, sizeof *borrowed);
    backing_enabled = enabled;
    if(enabled) ++backing_enable_calls;
}
void song_synth_set_voice(bool enabled)
{
    require_live(borrowed, sizeof *borrowed);
    voice_enabled = enabled;
    if(enabled) ++voice_enable_calls;
    else ++voice_disable_calls;
}
uint16_t song_synth_accompaniment_peak(void)
{
    require_live(borrowed, sizeof *borrowed);
    return render_calls > 0u ? 321u : 0u;
}
void synth_init(unsigned mode) { (void)mode; }
void synth_render(int16_t *out, unsigned count)
{ ++tone_render_calls; memset(out, 0, count * sizeof *out); }
int usb_open(usb_interface_t const **interfaces, gint_call_t call)
{
    (void)interfaces; (void)call; ++open_calls;
    unsigned live = 0;
    for(unsigned i = 0; i < allocated; ++i) if(allocations[i].live) ++live;
    if(live != 1u) fail("only one score allocation should be live at USB open");
    if(borrowed != NULL) require_live(borrowed, sizeof *borrowed);
    if(is("open_fail")) return -1;
    usb_active = true;
    return 0;
}
bool usb_is_open(void)
{
    return usb_active && !is("wait_cancel") && (!is("backing_wait") || f4_delivered);
}
void usb_close(void)
{
    if(!usb_active) fail("USB close without successful open");
    if(pending_commit != NULL) fail("USB close before commit completion");
    if(borrowed != NULL) require_live(borrowed, sizeof *borrowed);
    usb_active = false; ++close_calls;
}
int usb_ff_bulk_output(void) { return 1; }
bool usb_fxlink_fill_header(usb_fxlink_header_t *header,
    char const *app, char const *type, unsigned size)
{
    (void)app; (void)type;
    memset(header, 0, sizeof *header); header->size = size;
    return true;
}
int usb_write_sync(int pipe, void const *buffer, size_t size, bool option)
{
    (void)pipe; (void)buffer; (void)size; (void)option;
    if(!usb_active) fail("write without USB");
    if(borrowed != NULL) require_live(borrowed, sizeof *borrowed);
    return is("send_fail") ? -7 : 0;
}
int usb_commit_async(int pipe, gint_call_t call)
{
    (void)pipe;
    if(pending_commit != NULL || call.target == NULL) fail("invalid asynchronous commit");
    if(borrowed != NULL) require_live(borrowed, sizeof *borrowed);
    ++commits; pending_commit = call.target;
    return 0;
}
int main(int argc, char **argv)
{
    if(argc != 2) return 2;
    scenario = argv[1];
    int result = calcvoice_main();
    if(is("reselect") && (load_calls != 2 || decode_calls != 2 || scrolled_names != 2))
        fail("reselection did not update the file and scroll both menus");
    if(is("retry_open") && (load_calls != 2 || decode_calls != 1 || open_calls != 1))
        fail("open failure did not return to the picker");
    if(usb_active || pending_commit != NULL) fail("main returned with USB work active");
    for(unsigned i = 0; i < allocated; ++i)
        if(allocations[i].live) fail("main leaked an allocation");
    printf("{\"result\":%d,\"allocation_calls\":%u,\"allocated\":%u,"
        "\"released\":%u,\"usb_open\":%u,\"usb_close\":%u,"
        "\"renders\":%u,\"tone_renders\":%u,\"commits\":%u,\"decodes\":%u,"
        "\"initial_backing\":%u,\"voice_enables\":%u,\"voice_disables\":%u,"
        "\"backing_enables\":%u,\"voice_renders\":%u,\"backing_only_renders\":%u,"
        "\"diagnostic_displays\":%u,\"diagnostic_peak\":%u,\"receiver_prompts\":%u}\n",
        result, allocation_calls, allocated, released, open_calls, close_calls,
        render_calls, tone_render_calls, commits, decode_calls,
        (unsigned)initial_backing, voice_enable_calls, voice_disable_calls,
        backing_enable_calls, voice_renders, backing_only_renders,
        diagnostic_displays, diagnostic_peak, receiver_prompt_displays);
    for(unsigned i = 0; i < allocated; ++i) free(allocations[i].pointer);
    return 0;
}
"""


class MainMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shlex.split(os.environ.get("CC", "cc"))
        if not compiler or shutil.which(compiler[0]) is None:
            raise unittest.SkipTest("A host C compiler is required for main.c stubs")
        cls.directory = tempfile.TemporaryDirectory(prefix="calcvoice-main-memory-")
        cls.addClassCleanup(cls.directory.cleanup)
        temporary = Path(cls.directory.name)
        headers = temporary / "gint"
        headers.mkdir()
        (headers / "stub.h").write_text(GINT_HEADER)
        for name in ("cpu.h", "display.h", "hardware.h", "keyboard.h", "usb.h", "usb-ff-bulk.h"):
            (headers / name).write_text('#include "stub.h"\n')
        harness = temporary / "harness.c"
        harness.write_text(HARNESS_SOURCE)
        cls.object = temporary / "main.o"
        cls.runner = temporary / "main_lifetime"
        flags = [
            "-std=c11", "-O0", "-Wall", "-Wextra", "-Werror",
            "-I", str(temporary), "-I", str(ROOT / "calculator"),
        ]
        # Keep main.c separate from the test harness. At O0, optimization
        # cannot hide a newly introduced unused static buffer from the guard.
        subprocess.run(compiler + flags + [
            "-Dmain=calcvoice_main", "-Dmalloc=tracked_malloc", "-Dfree=tracked_free",
            "-c", str(ROOT / "calculator/main.c"), "-o", str(cls.object),
        ], check=True)
        subprocess.run(compiler + flags + [
            str(harness), str(cls.object), "-o", str(cls.runner),
        ], check=True)

    def scenario(self, name):
        # Fresh process per scenario resets main.c's file-static UI/USB state.
        result = subprocess.run(
            [str(self.runner), name], capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["allocated"], report["released"], report)
        return report

    def test_main_writable_static_data_stays_below_two_kib(self):
        size_tool = shutil.which("size")
        if size_tool is None:
            self.skipTest("binutils size is required for the main.o section-size guard")
        output = subprocess.run(
            [size_tool, "-A", str(self.object)], capture_output=True, text=True,
            check=True, env={**os.environ, "LC_ALL": "C"},
        ).stdout
        sections = {}
        for line in output.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[0].startswith((".bss", ".data", ".sbss", ".sdata")):
                sections[fields[0]] = int(fields[1], 10)
        self.assertTrue(sections, "No writable sections found in size output")
        self.assertLessEqual(
            sum(sections.values()), 2048,
            f"main.c writable static sections exceed 2 KiB: {sections}. "
            "Keep Score and the file-read buffer on the heap.",
        )

    def test_allocation_failure_exits_before_usb(self):
        report = self.scenario("alloc_score")
        self.assertEqual(report["result"], 1)
        self.assertEqual(report["allocation_calls"], 1)
        self.assertEqual(report["allocated"], 0)
        self.assertEqual(report["usb_open"], 0)

    def test_loading_errors_and_menu_cancel_clean_up_before_usb(self):
        for name, code in (
            ("read_fail", 0), ("decode_fail", 0), ("picker_cancel", 0),
            ("menu_cancel", 0), ("synth_fail", 1), ("empty_list", 0),
            ("scan_fail", 0),
        ):
            with self.subTest(scenario=name):
                report = self.scenario(name)
                self.assertEqual(report["result"], code)
                self.assertEqual(report["allocated"], 1)
                self.assertEqual(report["usb_open"], 0)
                if name in ("empty_list", "scan_fail"):
                    self.assertEqual(report["decodes"], 0)

    def test_usb_exit_paths_keep_score_until_close_and_free_it_once(self):
        cases = (
            ("open_fail", 1, 0), ("wait_cancel", 0, 1),
            ("send_fail", 1, 1), ("stream_cancel", 0, 1),
            ("normal", 0, 1), ("tone", 0, 1), ("empty_tone", 0, 1),
            ("reselect", 0, 1), ("retry_open", 0, 1),
        )
        for name, expected, closes in cases:
            with self.subTest(scenario=name):
                report = self.scenario(name)
                self.assertEqual(report["result"], expected)
                self.assertEqual(report["usb_open"], 1)
                self.assertEqual(report["usb_close"], closes)
                if name in ("normal", "reselect", "retry_open"):
                    self.assertEqual(report["renders"], 2)
                    self.assertEqual(report["commits"], 3)
                elif name == "stream_cancel":
                    self.assertEqual(report["renders"], 1)
                    self.assertEqual(report["commits"], 2)
                elif name in ("tone", "empty_tone"):
                    self.assertGreater(report["tone_renders"], 0)
                    self.assertEqual(report["renders"], 0)
                    self.assertEqual(report["decodes"], int(name == "tone"))

    def test_f5_repeats_in_one_stream_until_disabled_or_stopped(self):
        for name, blocks in (("loop_off", 4), ("loop_exit", 3)):
            with self.subTest(scenario=name):
                report = self.scenario(name)
                self.assertEqual(report["result"], 0)
                self.assertEqual(report["renders"], blocks)
                self.assertEqual(report["voice_enables"], 2)
                self.assertEqual(report["commits"], blocks + 1)
                self.assertEqual(report["usb_open"], 1)
                self.assertEqual(report["decodes"], 1)

    def test_f4_reaches_backing_only_before_start_while_waiting_and_during_stream(self):
        for name, voice_blocks in (("backing_menu", 0), ("backing_wait", 0),
                                   ("backing_stream", 1), ("backing_menu_song", 2)):
            with self.subTest(scenario=name):
                report = self.scenario(name)
                self.assertEqual(report["result"], 0)
                self.assertEqual(report["renders"], 2)
                self.assertEqual(report["commits"], 3)
                self.assertEqual(report["usb_close"], 1)
                self.assertEqual(report["voice_renders"], voice_blocks)
                self.assertEqual(report["backing_only_renders"], 2 - voice_blocks)
                # Every scenario starts by turning F2 OFF. Entering backing
                # only must enable it, either before init or through the setter.
                menu_selection = name.startswith("backing_menu")
                self.assertEqual(report["initial_backing"], int(menu_selection))
                self.assertEqual(report["backing_enables"], int(not menu_selection))
                if name == "backing_menu_song":
                    self.assertEqual(report["voice_disables"], 0)
                    self.assertEqual(report["voice_enables"], 1)
                    self.assertEqual(report["diagnostic_displays"], 0)
                else:
                    self.assertEqual(report["voice_disables"], 1)
                    self.assertGreaterEqual(report["diagnostic_displays"], 2)
                    self.assertEqual(report["diagnostic_peak"], 321)
                if name == "backing_wait":
                    self.assertGreaterEqual(report["receiver_prompts"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
