"""Exercise whole-file BFile loading with independent return/copy behavior.

The real score decoder checks the bundled file and stale-buffer cases.
These tests do not execute gint, a calculator filesystem, or the SH4 ABI;
accepting zero is a compatibility policy, not proof that data was copied.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]

BFILE_HEADER = r"""
#include <stdint.h>
#define BFile_ReadOnly 0x01
#define BFile_EntryNotFound -1
#define BFile_IllegalParam -2
#define BFile_EnumerateEnd -16
#define BFile_Type_Directory 0
#define BFile_Type_File 1
#define BFile_Type_Archived 0x41
struct BFile_FileInfo { uint16_t type; };
int BFile_FindFirst(uint16_t const *, int *, uint16_t *, struct BFile_FileInfo *);
int BFile_FindNext(int, uint16_t *, struct BFile_FileInfo *);
int BFile_FindClose(int);
int BFile_Open(uint16_t const *, int);
int BFile_Size(int);
int BFile_Read(int, void *, int, int);
int BFile_Close(int);
"""

GINT_HEADER = r"""
typedef struct {
    int (*function)(void *);
    void *argument;
} gint_call_t;
#define GINT_CALL(fn, arg) ((gint_call_t){(fn), (arg)})
int gint_world_switch(gint_call_t);
"""

STUB_SOURCE = r"""
#include <gint/bfile.h>
#include <gint/gint.h>
#include <stddef.h>
#include <string.h>
#include "score.h"

int test_open_result, test_size_result, test_read_result, test_close_result;
int test_copy_count;
uint8_t test_file_data[SCORE_MAX_BYTES];
int test_calls[5]; /* open, size, read, close, world switch */
int test_bad_context, test_bad_arguments;
int test_find_error, test_next_error, test_find_close_error, test_find_closes;
static size_t position;
static int in_os;

void test_reset(void)
{
    test_open_result = 0; /* descriptor zero is valid */
    test_size_result = 6;
    test_read_result = 6; /* SDK contract: bytes actually read. */
    test_copy_count = 6;  /* Deliberately independent of the return value. */
    test_close_result = 0;
    for(size_t i = 0; i < sizeof test_file_data; ++i)
        test_file_data[i] = (uint8_t)(17u * i + 3u);
    memset(test_calls, 0, sizeof test_calls);
    test_bad_context = test_bad_arguments = in_os = 0;
    test_find_error = test_find_close_error = test_find_closes = 0;
    test_next_error = BFile_EnumerateEnd;
}

static void check(int slot)
{
    ++test_calls[slot];
    if(!in_os) ++test_bad_context;
}

int gint_world_switch(gint_call_t call)
{
    ++test_calls[4];
    if(in_os) ++test_bad_context;
    in_os = 1;
    int rc = call.function(call.argument);
    in_os = 0;
    return rc;
}

static int copy_entry(uint16_t *found, struct BFile_FileInfo *info)
{
    static uint16_t const *names[] = {
        u"Folder.CV1", u"notes.txt", u"SECOND.cv1", u"bad\\path.CV1",
        u"\u4e00.CV1", u"\\\\fls0\\A song.Cv1",
    };
    if(position == sizeof names / sizeof *names) return test_next_error;
    info->type = position == 0 ? BFile_Type_Directory : BFile_Type_File;
    uint16_t const *name = names[position++];
    while((*found++ = *name++) != 0) {}
    return 0;
}

int BFile_FindFirst(uint16_t const *pattern, int *handle, uint16_t *found,
    struct BFile_FileInfo *info)
{
    static uint16_t const expected[] = u"\\\\fls0\\*";
    if(!in_os) ++test_bad_context;
    if(memcmp(pattern, expected, sizeof expected) != 0) ++test_bad_arguments;
    if(test_find_error) return test_find_error;
    *handle = 0;
    position = 0;
    return copy_entry(found, info);
}

int BFile_FindNext(int handle, uint16_t *found, struct BFile_FileInfo *info)
{
    if(!in_os) ++test_bad_context;
    if(handle != 0) ++test_bad_arguments;
    return copy_entry(found, info);
}

int BFile_FindClose(int handle)
{
    if(!in_os) ++test_bad_context;
    if(handle != 0) ++test_bad_arguments;
    ++test_find_closes;
    return test_find_close_error;
}

int BFile_Open(uint16_t const *path, int mode)
{
    static uint16_t const expected[] = u"\\\\fls0\\A song.Cv1";
    check(0);
    if(mode != BFile_ReadOnly) ++test_bad_arguments;
    for(size_t i = 0; i < sizeof expected / sizeof expected[0]; ++i)
        if(path[i] != expected[i]) ++test_bad_arguments;
    return test_open_result;
}

int BFile_Size(int fd)
{
    check(1);
    if(fd != test_open_result) ++test_bad_arguments;
    return test_size_result;
}

int BFile_Read(int fd, void *data, int size, int whence)
{
    check(2);
    if(fd != test_open_result || size != test_size_result || whence != 0)
        ++test_bad_arguments;
    if(test_copy_count < 0 || test_copy_count > size
            || (size_t)test_copy_count > sizeof test_file_data)
        ++test_bad_arguments;
    else
        memcpy(data, test_file_data, (size_t)test_copy_count);
    return test_read_result;
}

int BFile_Close(int fd)
{
    check(3);
    if(fd != test_open_result) ++test_bad_arguments;
    return test_close_result;
}

/* Host-only bridge, linking the actual decoder rather than a parser stub. */
int test_decode_buffer(uint8_t const *data, size_t size)
{
    Score score;
    return (int)score_decode(data, size, &score);
}
"""


class SongIoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shlex.split(os.environ.get("CC", "cc"))
        if not compiler or shutil.which(compiler[0]) is None:
            raise unittest.SkipTest("A host C compiler is required for BFile stubs")
        cls.directory = tempfile.TemporaryDirectory(prefix="calcvoice-song-io-")
        cls.addClassCleanup(cls.directory.cleanup)
        temporary = Path(cls.directory.name)
        headers = temporary / "gint"
        headers.mkdir()
        (headers / "bfile.h").write_text(BFILE_HEADER)
        (headers / "gint.h").write_text(GINT_HEADER)
        stub = temporary / "stub.c"
        stub.write_text(STUB_SOURCE)
        output = temporary / "song_io.so"
        subprocess.run(compiler + [
            "-std=c11", "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
            "-I", str(temporary), "-I", str(ROOT / "calculator"),
            str(ROOT / "calculator/song_io.c"), str(ROOT / "calculator/score.c"),
            str(stub), "-o", str(output),
        ], check=True)
        cls.library = ctypes.CDLL(str(output))
        cls.library.test_reset.argtypes = []
        cls.library.test_reset.restype = None
        cls.library.song_io_load.argtypes = [
            ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_int),
        ]
        cls.library.song_io_load.restype = ctypes.c_int
        cls.filename_type = ctypes.c_char * 64
        cls.library.song_io_list.argtypes = [
            ctypes.POINTER(cls.filename_type), ctypes.c_size_t,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        cls.library.song_io_list.restype = ctypes.c_int
        cls.library.test_decode_buffer.argtypes = [
            ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t,
        ]
        cls.library.test_decode_buffer.restype = ctypes.c_int

    def setUp(self):
        self.library.test_reset()
        self.buffer = (ctypes.c_uint8 * 64)(*[0xA5] * 64)
        self.loaded = ctypes.c_size_t(999)
        self.error = ctypes.c_int(999)

    def set_stub(self, name, value):
        ctypes.c_int.in_dll(self.library, "test_" + name).value = value

    def load(self, capacity=64):
        return self.library.song_io_load(
            b"A song.Cv1", self.buffer, capacity, ctypes.byref(self.loaded),
            ctypes.byref(self.error))

    def assert_calls(self, counts):
        self.assertEqual(list((ctypes.c_int * 5).in_dll(self.library, "test_calls")), counts)
        self.assertEqual(ctypes.c_int.in_dll(self.library, "test_bad_context").value, 0)
        self.assertEqual(ctypes.c_int.in_dll(self.library, "test_bad_arguments").value, 0)

    def configure_daisy(self, read_result, copied):
        data = (ROOT / "demos/DAISY.CV1").read_bytes()
        self.assertEqual(len(data), 3500, "This regression uses the shipped 3500-byte score")
        self.library.test_reset()
        self.set_stub("size_result", len(data))
        self.set_stub("read_result", read_result)
        self.set_stub("copy_count", copied)
        source = (ctypes.c_uint8 * 8192).in_dll(self.library, "test_file_data")
        source[:len(data)] = data
        self.buffer = (ctypes.c_uint8 * (len(data) + 16))(*([0xA5] * (len(data) + 16)))
        return data

    def test_complete_file_accepts_bytes_read_and_descriptor_zero(self):
        self.assertEqual(self.load(capacity=6), 0)  # SONG_IO_OK
        self.assertEqual(self.loaded.value, 6)
        self.assertEqual(self.error.value, 0)
        self.assertEqual(bytes(self.buffer[:6]), bytes(17 * i + 3 for i in range(6)))
        self.assertEqual(bytes(self.buffer[6:]), bytes([0xA5] * 58))
        self.assert_calls([1, 1, 1, 1, 1])

    def test_zero_status_after_full_copy_is_accepted_for_compatibility(self):
        self.set_stub("read_result", 0)
        self.set_stub("copy_count", 6)
        self.assertEqual(self.load(capacity=6), 0)
        self.assertEqual((self.loaded.value, self.error.value), (6, 0))
        self.assertEqual(bytes(self.buffer[:6]), bytes(17 * i + 3 for i in range(6)))
        self.assertEqual(bytes(self.buffer[6:]), bytes([0xA5] * 58))
        self.assert_calls([1, 1, 1, 1, 1])

    def test_positive_short_and_oversized_returns_are_rejected(self):
        for returned, copied in ((2, 2), (2, 6), (7, 6)):
            with self.subTest(returned=returned, copied=copied):
                self.library.test_reset()
                self.set_stub("read_result", returned)
                self.set_stub("copy_count", copied)
                self.assertEqual(self.load(), 5)  # SONG_IO_READ
                self.assertEqual((self.loaded.value, self.error.value), (0, returned))
                self.assert_calls([1, 1, 1, 1, 1])

    def test_invalid_sizes_are_closed_without_reading(self):
        for size, expected in [(-31, 3), (0, 3), (65, 4)]:
            with self.subTest(size=size):
                self.library.test_reset()
                self.set_stub("size_result", size)
                self.assertEqual(self.load(), expected)
                self.assertEqual((self.loaded.value, self.error.value), (0, size))
                self.assertEqual(bytes(self.buffer), bytes([0xA5] * 64))
                self.assert_calls([1, 1, 0, 1, 1])

    def test_read_error_still_closes_and_preserves_first_error(self):
        self.set_stub("read_result", -31)
        self.set_stub("copy_count", 0)
        self.set_stub("close_result", -9)
        self.assertEqual(self.load(), 5)
        self.assertEqual((self.loaded.value, self.error.value), (0, -31))
        self.assert_calls([1, 1, 1, 1, 1])

    def test_close_failure_rejects_otherwise_successful_load(self):
        self.set_stub("close_result", -9)
        self.assertEqual(self.load(), 6)  # SONG_IO_CLOSE
        self.assertEqual((self.loaded.value, self.error.value), (0, -9))
        self.assert_calls([1, 1, 1, 1, 1])

    def test_open_failure_does_not_close_invalid_descriptor(self):
        self.set_stub("open_result", -1)
        self.assertEqual(self.load(), 2)  # SONG_IO_OPEN
        self.assertEqual((self.loaded.value, self.error.value), (0, -1))
        self.assert_calls([1, 0, 0, 0, 1])

    def test_invalid_arguments_do_not_enter_os(self):
        cases = [(None, 64, ctypes.byref(self.loaded)),
                 (self.buffer, 0, ctypes.byref(self.loaded)),
                 (self.buffer, 64, None)]
        for buffer, capacity, loaded in cases:
            with self.subTest(capacity=capacity, has_buffer=buffer is not None):
                self.assertEqual(self.library.song_io_load(
                    b"A song.Cv1", buffer, capacity, loaded, ctypes.byref(self.error)), 1)
                self.assertEqual(self.loaded.value, 0)
                self.assertEqual(self.error.value, 0)
                self.assert_calls([0, 0, 0, 0, 0])

    def test_invalid_names_do_not_enter_os(self):
        for name in (None, b"", b".CV1", b"FILE.wav", b"x" * 60 + b".CV1",
                     b"dir\\SONG.CV1", b"?.CV1", b"\x80.CV1"):
            with self.subTest(name=name):
                self.assertEqual(self.library.song_io_load(
                    name, self.buffer, 64, ctypes.byref(self.loaded), ctypes.byref(self.error)), 1)
                self.assert_calls([0, 0, 0, 0, 0])

    def test_list_only_accepts_selectable_root_files_and_closes_at_capacity(self):
        for capacity in (1, 4):
            with self.subTest(capacity=capacity):
                self.library.test_reset()
                files = (self.filename_type * capacity)()
                count = ctypes.c_size_t()
                self.assertEqual(self.library.song_io_list(files, capacity, ctypes.byref(count)), 0)
                self.assertEqual([files[i].value for i in range(count.value)],
                                 [b"SECOND.cv1", b"A song.Cv1"][:capacity])
                self.assertEqual(ctypes.c_int.in_dll(self.library, "test_find_closes").value, 1)
                self.assert_calls([0, 0, 0, 0, 1])

    def test_list_empty_and_search_errors_do_not_publish_entries(self):
        for variable, code, result, closes in [
            ("find_error", -1, 0, 0), ("find_error", -31, -31, 0),
            ("next_error", -31, -31, 1), ("find_close_error", -31, -31, 1),
        ]:
            with self.subTest(variable=variable, code=code):
                self.library.test_reset()
                self.set_stub(variable, code)
                files = (self.filename_type * 4)()
                count = ctypes.c_size_t(9)
                self.assertEqual(self.library.song_io_list(files, 4, ctypes.byref(count)), result)
                self.assertEqual(count.value, 0)
                self.assertEqual(ctypes.c_int.in_dll(self.library, "test_find_closes").value, closes)
                self.assert_calls([0, 0, 0, 0, 1])

    def test_casiowin_end_status_keeps_the_matches(self):
        for next_result, close_result in [(-1, 0), (-1, -1), (-16, -1)]:
            with self.subTest(next_result=next_result, close_result=close_result):
                self.library.test_reset()
                self.set_stub("next_error", next_result)
                self.set_stub("find_close_error", close_result)
                files = (self.filename_type * 4)()
                count = ctypes.c_size_t()
                self.assertEqual(self.library.song_io_list(files, 4, ctypes.byref(count)), 0)
                self.assertEqual([files[i].value for i in range(count.value)],
                                 [b"SECOND.cv1", b"A song.Cv1"])
                self.assertEqual(ctypes.c_int.in_dll(self.library, "test_find_closes").value, 1)
                self.assert_calls([0, 0, 0, 0, 1])

    def test_daisy_3500_and_zero_returns_both_pass_real_decoder_after_full_copy(self):
        for returned in (3500, 0):
            with self.subTest(returned=returned):
                data = self.configure_daisy(returned, copied=3500)
                self.assertEqual(self.load(capacity=len(data)), 0)
                self.assertEqual((self.loaded.value, self.error.value), (3500, 0))
                self.assertEqual(bytes(self.buffer[:3500]), data)
                self.assertEqual(self.library.test_decode_buffer(self.buffer, self.loaded.value), 0)
                self.assertEqual(bytes(self.buffer[3500:]), bytes([0xA5] * 16))
                self.assert_calls([1, 1, 1, 1, 1])

    def test_zero_return_with_missing_data_cannot_reuse_a_stale_valid_score(self):
        for copied in (0, 32):
            with self.subTest(copied=copied):
                data = self.configure_daisy(read_result=0, copied=copied)
                self.buffer[:3500] = data  # A valid file left by an earlier allocation.
                self.assertEqual(self.library.test_decode_buffer(self.buffer, 3500), 0)
                self.assertEqual(self.load(capacity=3500), 0)  # transport candidate only
                self.assertEqual((self.loaded.value, self.error.value), (3500, 0))
                self.assertEqual(bytes(self.buffer[:copied]), data[:copied])
                self.assertEqual(bytes(self.buffer[copied:3500]), bytes(3500 - copied))
                self.assertNotEqual(self.library.test_decode_buffer(self.buffer, self.loaded.value), 0)
                self.assertEqual(bytes(self.buffer[3500:]), bytes([0xA5] * 16))
                self.assert_calls([1, 1, 1, 1, 1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
