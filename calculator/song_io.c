#include "song_io.h"

#include <gint/bfile.h>
#include <gint/gint.h>
#include <string.h>

/* BFile runs inside a world switch on the fx-9860GII's CASIOWIN filesystem.
 *
 * Return-value documentation differs: the CASIO SDK Libraries manual,
 * Bfile_ReadFile (printed page 31), specifies bytes actually read. gint 2.10
 * bfile.h instead describes CASIOWIN's result as bytes remaining to EOF:
 * https://github.com/Insoft-UK/gint/blob/bc423da4b70d08ed4799bf19d3aff183811209e2/include/gint/bfile.h
 *
 * A whole-file read on an SH4 fx-9860GII returned the number of bytes read.
 * A whole-file read from offset zero accepts either the full byte count or
 * zero, covering both documented conventions. Other results are rejected.
 * The caller MUST still validate the complete score's length and checksum;
 * an accepted BFile return value alone does not establish valid contents.
 *
 * Host stub tests exercise error handling, not the calculator's filesystem
 * or the actual world-switch ABI.
 */

static uint16_t const storage_root[] = u"\\\\fls0\\";
enum { ROOT_LENGTH = sizeof storage_root / sizeof *storage_root - 1 };

static int valid_song_name(char const *name)
{
    if(name == NULL) return 0;
    size_t length = strlen(name);
    if(length <= 4 || length > SONG_NAME_MAX) return 0;
    char const *extension = name + length - 4;
    if(extension[0] != '.' || (extension[1] != 'C' && extension[1] != 'c')
        || (extension[2] != 'V' && extension[2] != 'v') || extension[3] != '1')
        return 0;
    for(size_t i = 0; i < length; ++i) {
        unsigned char c = (unsigned char)name[i];
        if(c < ' ' || c > '~' || strchr("<>:\"/\\|?*", c)) return 0;
    }
    return 1;
}

/* CASIOWIN normally returns a basename. Also accept a full root path. */
static int copy_song_name(uint16_t const *found, SongFileName name)
{
    if(memcmp(found, storage_root, ROOT_LENGTH * sizeof *found) == 0)
        found += ROOT_LENGTH;
    for(size_t i = 0; i <= SONG_NAME_MAX; ++i) {
        if(found[i] > '~') return 0;
        name[i] = (char)found[i];
        if(found[i] == 0) return valid_song_name(name);
    }
    return 0;
}

typedef struct {
    SongFileName *files;
    size_t capacity;
    size_t count;
} ListRequest;

static int list_in_os(void *opaque)
{
    ListRequest *request = opaque;
    uint16_t found[512] = {0};
    struct BFile_FileInfo info;
    int handle;
    int rc = BFile_FindFirst(u"\\\\fls0\\*", &handle, found, &info);
    if(rc < 0) return rc == BFile_EntryNotFound ? 0 : rc;

    do {
        if((info.type == BFile_Type_File || info.type == BFile_Type_Archived)
            && copy_song_name(found, request->files[request->count]))
            ++request->count;
        if(request->count == request->capacity) break;
        rc = BFile_FindNext(handle, found, &info);
    } while(rc >= 0);

    int close_rc = BFile_FindClose(handle);
    /* The fx-9860GII can report -1 after a successful FindFirst. Accept it
     * as exhaustion from FindNext, or as a missing handle after exhaustion. */
    if(rc == BFile_EnumerateEnd || rc == BFile_EntryNotFound)
        return close_rc == BFile_EntryNotFound ? 0 : close_rc;
    return rc < 0 ? rc : close_rc;
}

int song_io_list(SongFileName *files, size_t capacity, size_t *count)
{
    if(count != NULL) *count = 0;
    if(files == NULL || capacity == 0 || count == NULL) return BFile_IllegalParam;
    ListRequest request = {files, capacity, 0};
    int rc = gint_world_switch(GINT_CALL(list_in_os, (void *)&request));
    if(rc == 0) *count = request.count;
    return rc;
}

typedef struct {
    uint16_t const *path;
    uint8_t *buffer;
    size_t capacity;
    size_t loaded_size;
    int os_error;
} LoadRequest;

/* No gint display, keyboard, timer or USB operations are allowed here:
 * this callback executes with the CASIO OS hardware state restored. */
static int load_in_os(void *opaque)
{
    LoadRequest *request = opaque;
    int fd = BFile_Open(request->path, BFile_ReadOnly);
    if(fd < 0) {
        request->os_error = fd;
        return SONG_IO_OPEN;
    }

    SongIoResult result = SONG_IO_OK;
    int size = BFile_Size(fd);
    if(size <= 0) {
        request->os_error = size;
        result = SONG_IO_SIZE;
    }
    else if((size_t)size > request->capacity) {
        request->os_error = size;
        result = SONG_IO_TOO_LARGE;
    }
    else {
        /* Clear stale heap contents before the read. In particular, a zero
         * result without a complete copy must not reuse an old valid score.
         * The caller's length/CRC checks remain mandatory after this call. */
        memset(request->buffer, 0, (size_t)size);
        int rc = BFile_Read(fd, request->buffer, size, 0);
        if(rc != 0 && rc != size) {
            request->os_error = rc;
            result = SONG_IO_READ;
        }
    }

    /* Once open succeeds, close on every path. A close failure invalidates
     * an otherwise successful load, so USB never starts with an accepted
     * song whose file handle was not successfully closed. */
    int close_rc = BFile_Close(fd);
    if(result == SONG_IO_OK && close_rc != 0) {
        request->os_error = close_rc;
        result = SONG_IO_CLOSE;
    }
    if(result == SONG_IO_OK)
        request->loaded_size = (size_t)size;
    return result;
}

SongIoResult song_io_load(char const *name, uint8_t *buffer, size_t capacity,
    size_t *loaded_size, int *os_error)
{
    if(loaded_size != NULL) *loaded_size = 0;
    if(os_error != NULL) *os_error = 0;
    if(!valid_song_name(name) || buffer == NULL || capacity == 0 || loaded_size == NULL)
        return SONG_IO_ARGUMENT;

    uint16_t path[ROOT_LENGTH + sizeof(SongFileName)];
    memcpy(path, storage_root, ROOT_LENGTH * sizeof *path);
    size_t i = 0;
    for(; name[i] != '\0'; ++i)
        path[ROOT_LENGTH + i] = (unsigned char)name[i];
    path[ROOT_LENGTH + i] = 0;
    LoadRequest request = {path, buffer, capacity, 0, 0};
    SongIoResult result = (SongIoResult)gint_world_switch(
        GINT_CALL(load_in_os, (void *)&request));

    if(result == SONG_IO_OK)
        *loaded_size = request.loaded_size;
    if(os_error != NULL)
        *os_error = request.os_error;
    return result;
}
