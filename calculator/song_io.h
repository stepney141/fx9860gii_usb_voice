#ifndef CALCVOICE_SONG_IO_H
#define CALCVOICE_SONG_IO_H

#include <stddef.h>
#include <stdint.h>

enum { SONG_NAME_MAX = 63, SONG_FILE_LIMIT = 64 };
typedef char SongFileName[SONG_NAME_MAX + 1];

/* Read up to capacity selectable .CV1 basenames from the fls0 root.
 * Call before usb_open(). Returns 0 (including an empty list) or a BFile
 * error. The count is zero on error. The search handle is always closed. */
int song_io_list(SongFileName *files, size_t capacity, size_t *count);

typedef enum {
    SONG_IO_OK = 0,
    SONG_IO_ARGUMENT,
    SONG_IO_OPEN,
    SONG_IO_SIZE,
    SONG_IO_TOO_LARGE,
    SONG_IO_READ,
    SONG_IO_CLOSE
} SongIoResult;

/* Load a .CV1 file from the fls0 root into caller-owned RAM.
 *
 * Call before usb_open(). All BFile operations run in one OS world switch,
 * and the file is closed before this function returns. No allocation or
 * filesystem writes are performed. The caller validates the song format.
 *
 * name is an ASCII basename, as returned by song_io_list(). buffer and
 * loaded_size are required; capacity must be nonzero. After an
 * accepted read and successful close, *loaded_size is the BFile_Size result.
 * On failure it is zero and buffer contents must be ignored. An empty file
 * is rejected as SONG_IO_SIZE.
 *
 * os_error is optional. It receives the relevant BFile return value when an
 * operation fails: usually negative, but a positive value can indicate an
 * unexpected read result or an oversized file. It is zero for an invalid
 * argument, an empty file, or success. The first failure takes precedence if
 * closing the file also fails.
 *
 * A whole-file read accepts either the full requested byte count (the SDK
 * convention and the observed fx-9860GII result) or zero (the documented
 * gint CASIOWIN convention). Other returns are rejected. The requested
 * buffer range is cleared before reading so stale data cannot be reused.
 * SONG_IO_OK alone does not certify complete or valid contents: the caller
 * must validate the score's header, exact length, checksum, and events.
 */
SongIoResult song_io_load(char const *name, uint8_t *buffer, size_t capacity,
    size_t *loaded_size, int *os_error);

#endif
