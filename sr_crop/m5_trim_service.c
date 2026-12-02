/* Linux/A53 entry point for the playback exchange. Only the 8 KiB reserved
 * mailbox is mapped. Frame pointers stay local to the CPU that owns them. */
#define _POSIX_C_SOURCE 200809L
#define _FILE_OFFSET_BITS 64
#include "m5_exchange.h"
#ifdef M5_PLAYBACK_DML
#include "m5_dml_device.h"
#endif

#include <fcntl.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

unsigned weight_values(void);

#ifndef M5_RELEASE_LAYOUT
struct trace_reader {
    volatile uint32_t *words;
    FILE *file;
    uint32_t last;
};

static void drain_trace(struct trace_reader *reader)
{
    if (!reader->file || __atomic_load_n(&reader->words[0], __ATOMIC_ACQUIRE) != M5_TRACE_MAGIC)
        return;
    uint32_t newest = __atomic_load_n(&reader->words[2], __ATOMIC_ACQUIRE);
    uint32_t count = __atomic_load_n(&reader->words[1], __ATOMIC_ACQUIRE);
    /* MN publishes count last, after all four record words are complete. */
    if (newest > count)
        newest = count;
    int dirty = 0;
    if (newest < reader->last) {
        fprintf(reader->file, "RESET %u %u\n", reader->last, newest);
        reader->last = 0;
        dirty = 1;
    }
    uint32_t first = newest > M5_TRACE_RECORDS ? newest - M5_TRACE_RECORDS + 1 : 1;
    if (count < M5_TRACE_RECORDS && count < newest)
        first = newest - count + 1;
    if (reader->last + 1 < first) {
        fprintf(reader->file, "GAP %u %u\n", reader->last + 1, first - 1);
        reader->last = first - 1;
        dirty = 1;
    }
    for (uint32_t seq = reader->last + 1; seq && seq <= newest; ++seq) {
        volatile uint32_t *record = reader->words + 4 + ((seq - 1) & (M5_TRACE_RECORDS - 1)) * 4;
        uint32_t before = __atomic_load_n(&record[0], __ATOMIC_ACQUIRE);
        uint32_t code = record[1], arg = record[2], value = record[3];
        uint32_t after = __atomic_load_n(&record[0], __ATOMIC_ACQUIRE);
        if (before != seq || after != seq)
            break; /* A writer is changing this record; retry at the next poll. */
        fprintf(reader->file, "%u %u %u %u\n", seq, code, arg, value);
        reader->last = seq;
        dirty = 1;
    }
    if (dirty)
        fflush(reader->file);
}
#endif

struct wait_context {
    uint64_t limit_us;
#ifndef M5_RELEASE_LAYOUT
    uint64_t next_trace_us;
    struct trace_reader *trace;
#endif
};

static uint64_t monotonic_us(void)
{
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now))
        return 0;
    return (uint64_t)now.tv_sec * UINT64_C(1000000) + now.tv_nsec / 1000;
}

static int wait_read(void *context)
{
    struct wait_context *wait = context;
    uint64_t now = monotonic_us();
#ifndef M5_RELEASE_LAYOUT
    if (wait->trace && now >= wait->next_trace_us) {
        drain_trace(wait->trace);
        wait->next_trace_us = now + 50000;
    }
#endif
    if (!now || now >= wait->limit_us)
        return 0;
    const struct timespec pause = {0, 75000};
    nanosleep(&pause, NULL);
    return 1;
}

int main(int argc, char **argv)
{
    if (argc != 2) {
        fputs("Usage: M5PLAY.BIN WEIGHTS\n", stderr);
        return 2;
    }
    const unsigned count = weight_values();
    float *weights = malloc(count * sizeof(float));
    if (!weights)
        return 1;
    FILE *file = fopen(argv[1], "rb");
    if (!file)
        return 1;
    int ok = fread(weights, sizeof(float), count, file) == count && fgetc(file) == EOF && !ferror(file);
    fclose(file);
    if (!ok)
        return 1;
    int fd = open("/dev/mem", O_RDWR | O_SYNC);
    if (fd < 0) {
        perror("Open playback mailbox");
        return 1;
    }
    struct m5_exchange *slot = mmap(NULL, M5_EXCHANGE_BYTES, PROT_READ | PROT_WRITE,
                                   MAP_SHARED, fd, (off_t)UINT64_C(0x2a0355000));
#ifdef M5_PLAYBACK_DML
    struct m5_dml_device dml = {0};
    int mapped = m5_dml_map(&dml,fd);
#endif
    close(fd);
    if (slot == MAP_FAILED) {
        perror("Map playback mailbox");
        return 1;
    }
#ifndef M5_RELEASE_LAYOUT
    struct trace_reader trace = {0};
    const char *log_path = getenv("M5_EVENT_LOG");
    if (log_path && *log_path) {
        trace.file = fopen(log_path, "a");
        if (!trace.file)
            perror("Open M5 event log");
    }
    if (trace.file) {
        trace.words = (volatile uint32_t *)((uint8_t *)slot + M5_TRACE_OFFSET);
        fputs("WORKER waiting-mailbox\n", trace.file);
        fflush(trace.file);
    }
#endif
    /* The A53 can start during a stock camera operation before the MN side
     * has claimed the mailbox. Only a started edit needs a deadline. */
    const struct timespec idle = {0, 20000000};
#ifdef M5_PLAYBACK_DML
#ifdef M5_DML_SPATIAL
    dml.model = weights;
#ifndef M5_RELEASE_LAYOUT
    dml.capture_path = getenv("M5_DML_CAPTURE");
#endif
    struct m5_tile_backend backend = {.run = m5_dml_spatial_tile,.context = &dml};
    if (!mapped) {
#else
    struct m5_matrix_workspace *workspace = mapped ? m5_matrix_open(
        (struct m5_matrix_device){.project = m5_dml_project,.context = &dml}) : NULL;
    struct m5_tile_backend backend = {.run = m5_matrix_tile,.context = workspace};
    if (!workspace) {
#endif
#ifndef M5_RELEASE_LAYOUT
        if (trace.file) {
            fputs("STOP DML workspace or firmware signature\n",trace.file);
            fclose(trace.file);
        }
#endif
        return 1;
    }
#endif
    while (__atomic_load_n(&slot->signature[0], __ATOMIC_ACQUIRE) != 'O' ||
           memcmp(slot->signature, M5_SIGNATURE, sizeof(slot->signature)) != 0) {
#ifndef M5_RELEASE_LAYOUT
        drain_trace(&trace);
#endif
        nanosleep(&idle, NULL);
    }
#ifndef M5_RELEASE_LAYOUT
    if (trace.file) {
        fputs("WORKER mailbox-valid\n", trace.file);
        fflush(trace.file);
        fsync(fileno(trace.file));
        drain_trace(&trace);
    }
#endif
    __atomic_store_n(&slot->ready, M5_EXCHANGE_READY, __ATOMIC_RELEASE);
    uint32_t last = 0;
    for (;;) {
#ifndef M5_RELEASE_LAYOUT
        if (trace.file)
            drain_trace(&trace);
#endif
        uint32_t id = __atomic_load_n(&slot->request, __ATOMIC_ACQUIRE);
        if (id && id != last) {
            last = id;
            uint64_t start = monotonic_us();
            if (!start)
                break;
            struct wait_context wait = {.limit_us = start + UINT64_C(900000000)};
#ifdef M5_RELEASE_LAYOUT
            m5_dml_begin(&dml,slot,id);
            m5_run_exchange_with_backend(slot,weights,count,wait_read,&wait,NULL,&backend);
#else
            wait.trace = trace.file ? &trace : NULL;
            struct m5_exchange_timing timing = {.now_us = monotonic_us};
#ifdef M5_PLAYBACK_DML
            m5_dml_begin(&dml,slot,id);
            int committed = m5_run_exchange_with_backend(slot,weights,count,wait_read,&wait,&timing,&backend);
#else
            int committed = m5_run_exchange_timed(slot, weights, count, wait_read, &wait, &timing);
#endif
            if (trace.file) {
                fprintf(trace.file, "PERF job=%u committed=%d tiles=%u/%u "
                        "input_us=%" PRIu64 " render_us=%" PRIu64 " output_us=%" PRIu64 " "
                        "input_chunks=%u output_chunks=%u\n",
                        id, committed, slot->done, slot->total, timing.input_us, timing.render_us,
                        timing.output_us, timing.input_chunks, timing.output_chunks);
#ifdef M5_DML_SPATIAL
#ifdef M5_DML_CHAIN
                fprintf(trace.file,"CHAIN job=%u bias_shift=%d pack_us=%" PRIu64
                        " wait_us=%" PRIu64 " unpack_us=%" PRIu64 "\n",
                        id,dml.bias_shift,dml.pack_us,dml.wait_us,dml.unpack_us);
#endif
                fprintf(trace.file,"DML job=%u submissions=%u tiles=%u fallback_reason=%d "
                        "shifts=%d,%d,%d,%d,%d first_tile_us=%u a53_tile_us=%u max_rgb_error=%.6f\n",
                        id,dml.submissions,dml.tiles,dml.fallback,dml.shifts[2],dml.shifts[3],
                        dml.shifts[4],dml.shifts[5],dml.shifts[6],dml.first_tile_us,dml.reference_us,
                        dml.first_tile_error);
#endif
                fflush(trace.file);
            }
#endif
        } else {
            nanosleep(&idle, NULL);
        }
    }
    __atomic_store_n(&slot->ready, 0, __ATOMIC_RELEASE);
#ifndef M5_RELEASE_LAYOUT
    if (trace.file) {
        drain_trace(&trace);
        fclose(trace.file);
    }
#endif
    munmap(slot, M5_EXCHANGE_BYTES);
#ifdef M5_PLAYBACK_DML
#ifdef M5_DML_SPATIAL
    free(dml.workspace);
#else
    m5_matrix_close(workspace);
#endif
#endif
    free(weights);
    return 1;
}
