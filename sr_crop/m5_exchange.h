#ifndef OM3_M5_EXCHANGE_H
#define OM3_M5_EXCHANGE_H

#include <stdint.h>

#define M5_EXCHANGE_READY UINT32_C(0x4d355032)
#define M5_EXCHANGE_BYTES 8192
#define M5_EXCHANGE_DATA 128
/* The staging window stops short of the trace block, which the A53 reads
 * while it polls and the MN side writes from its own hooks. Both sides take
 * the window size from here so the block layout has one owner. */
#define M5_EXCHANGE_CHUNK 4064u
#define M5_TRACE_OFFSET 4192u
#define M5_TRACE_MAGIC UINT32_C(0x4d355452)
#define M5_TRACE_RECORDS 128u
#define M5_SIGNATURE "OM3M5PLAY-V1\xa9\x53\x14\x70"
enum m5_exchange_action { M5_INPUT = 1, M5_OUTPUT, M5_SAVED_PIXELS, M5_REJECTED };

/* Dedicated shared memory. Both sides access it uncached. All frame storage
 * belongs to its own CPU, and no pointer to a camera frame crosses this ABI.
 * Publish command/sequence last. Acknowledge only after copying the data.
 * Word offsets are part of the MN10300 assembly ABI. */
struct m5_exchange {
    uint32_t ready, request, active, cancel;
    uint32_t sequence, ack, action, offset, count;
    uint32_t done, total, input_pitch, output_pitch;
    uint32_t input_bytes, output_bytes;
    uint8_t trim_src[24], trim_dst[24];
    uint32_t closed;
    uint8_t signature[16];
    uint8_t bytes[M5_EXCHANGE_BYTES - M5_EXCHANGE_DATA];
};

/* Runs one offered job. A caller polls for a new request after return.
 * wait returns 0 at the caller's deadline. */
int m5_run_exchange(struct m5_exchange *slot, const float *weights, unsigned weight_count,
                    int (*wait)(void *), void *context);

struct m5_exchange_timing {
    uint64_t (*now_us)(void);
    uint64_t input_us, render_us, output_us;
    uint32_t input_chunks, output_chunks;
};

int m5_run_exchange_timed(struct m5_exchange *slot, const float *weights, unsigned weight_count,
                          int (*wait)(void *), void *context, struct m5_exchange_timing *timing);

struct m5_tile_backend;

/* Backend is selected before accepting the edit and retained for the whole
 * transaction. A failed or cancelled tile prevents M5_SAVED_PIXELS. */
int m5_run_exchange_with_backend(struct m5_exchange *slot, const float *weights,
                                 unsigned weight_count, int (*wait)(void *), void *context,
                                 struct m5_exchange_timing *timing,
                                 const struct m5_tile_backend *backend);

#endif
