#include "m5_exchange.h"
#include "m5_playback.h"

#include <stddef.h>
#include <stdlib.h>
#include <string.h>

_Static_assert(offsetof(struct m5_exchange, bytes) == M5_EXCHANGE_DATA, "Bad payload offset");
_Static_assert(offsetof(struct m5_exchange, trim_src) == 60, "Bad descriptor offset");
_Static_assert(sizeof(struct m5_exchange) == M5_EXCHANGE_BYTES, "Bad exchange size");

struct exchange_job {
    struct m5_exchange *slot;
    uint32_t id, sequence;
    int (*wait)(void *);
    void *context;
    unsigned done_before_band;
    struct m5_exchange_timing *timing;
};

static uint32_t load(const uint32_t *p) { return __atomic_load_n(p, __ATOMIC_ACQUIRE); }
static void publish(uint32_t *p, uint32_t value) { __atomic_store_n(p, value, __ATOMIC_RELEASE); }

static int live(struct exchange_job *job)
{
    return load(&job->slot->request) == job->id && load(&job->slot->cancel) != job->id;
}

static int step(struct exchange_job *job, unsigned action, unsigned offset, unsigned size)
{
    struct m5_exchange *slot = job->slot;
    if (!live(job))
        return 0;
    slot->offset = offset;
    slot->count = size;
    slot->action = action;
    publish(&slot->sequence, ++job->sequence);
    while (live(job)) {
        if (load(&slot->ack) == job->sequence)
            return 1;
        if (!job->wait(job->context))
            return 0;
    }
    return 0;
}

static int transfer(struct exchange_job *job, uint8_t *frame, unsigned frame_offset,
                    unsigned size, unsigned action)
{
    for (unsigned offset = 0; offset < size;) {
        unsigned count = size - offset;
        if (count > M5_EXCHANGE_CHUNK)
            count = M5_EXCHANGE_CHUNK;
        if (action == M5_OUTPUT)
            memcpy(job->slot->bytes, frame + offset, count);
        if (!step(job, action, frame_offset+offset, count))
            return 0;
        if (job->timing) {
            if (action == M5_INPUT)
                ++job->timing->input_chunks;
            else
                ++job->timing->output_chunks;
        }
        if (action == M5_INPUT)
            memcpy(frame + offset, job->slot->bytes, count);
        offset += count;
    }
    return 1;
}

static int progress(void *context, unsigned done, unsigned total)
{
    struct exchange_job *job = context;
    (void)total;
    publish(&job->slot->done, job->done_before_band+done);
    return live(job);
}

static uint64_t now_us(struct m5_exchange_timing *timing)
{
    return timing ? timing->now_us() : 0;
}

static void add_time(uint64_t *total, uint64_t start, uint64_t end)
{
    if (start && end >= start)
        *total += end - start;
}

static int render(struct exchange_job *job, const float *weights, unsigned weight_count,
                  const struct m5_tile_backend *backend)
{
    struct m5_exchange *slot = job->slot;
    struct m5_trim_plan plan;
    if (!m5_plan_trim(slot->trim_src, slot->trim_dst, &plan))
        return 0;
    unsigned input_pitch = 2 * ((plan.source_width + 63) & ~63u);
    unsigned input_bytes = input_pitch * plan.source_height;
    unsigned output_bytes = plan.minimum_pitch * plan.height;
    if (slot->input_pitch != input_pitch || slot->input_bytes != input_bytes ||
        slot->output_pitch != plan.minimum_pitch || slot->output_bytes != output_bytes)
        return 0;

    unsigned band_in = input_pitch*M5_TILE_SIDE;
    unsigned output_pitch = plan.minimum_pitch;
    unsigned band_out = output_pitch*2*M5_TILE_INTERIOR;
    unsigned tile_columns = (plan.crop.width+M5_TILE_INTERIOR-1)/M5_TILE_INTERIOR;
    unsigned tile_rows = (plan.crop.height+M5_TILE_INTERIOR-1)/M5_TILE_INTERIOR;
    publish(&slot->total, tile_columns*tile_rows);
    uint8_t *source = malloc(band_in);
    uint8_t *output = calloc(1, band_out);
    struct m5_frame src = {source, band_in, input_pitch, plan.source_width, M5_TILE_SIDE};
    int ok = source && output;
    unsigned previous_top = 0;
    struct m5_exchange_timing *timing = job->timing;
    for (unsigned y = 0; ok && y < plan.crop.height; y += M5_TILE_INTERIOR) {
        unsigned position = plan.crop.top+y;
        unsigned top = position > M5_TILE_HALO ? position-M5_TILE_HALO : 0;
        if (top > plan.source_height-M5_TILE_SIDE)
            top = plan.source_height-M5_TILE_SIDE;
        unsigned rows = plan.crop.height-y;
        if (rows > M5_TILE_INTERIOR)
            rows = M5_TILE_INTERIOR;
        struct m5_crop crop = {plan.crop.left, position-top, plan.crop.width, rows};
        struct m5_frame dst = {output, band_out, output_pitch, plan.width, 2*rows};
        uint64_t start = now_us(timing);
        /* Consecutive bands overlap by the model halo. Keep the rows already
         * received, including the last band when it hits the image edge. */
        unsigned retained = y ? (M5_TILE_SIDE - (top-previous_top)) * input_pitch : 0;
        if (retained)
            memmove(source, source + band_in - retained, retained);
        ok = transfer(job, source+retained, input_pitch*top+retained, band_in-retained, M5_INPUT);
        uint64_t after_input = now_us(timing);
        if (ok)
            ok = m5_render_crop_with_backend(&src, crop, &dst, weights, weight_count,
                                             progress, job, backend)
                == M5_COMPLETE;
        uint64_t after_render = now_us(timing);
        if (ok)
            ok = transfer(job, output, 2*y*output_pitch, 2*rows*output_pitch, M5_OUTPUT);
        if (timing) {
            add_time(&timing->input_us, start, after_input);
            add_time(&timing->render_us, after_input, after_render);
            add_time(&timing->output_us, after_render, now_us(timing));
        }
        previous_top = top;
        job->done_before_band += tile_columns;
    }
    free(output);
    free(source);
    return ok;
}

int m5_run_exchange_with_backend(struct m5_exchange *slot, const float *weights,
                                 unsigned weight_count, int (*wait)(void *), void *context,
                                 struct m5_exchange_timing *timing,
                                 const struct m5_tile_backend *backend)
{
    uint32_t id = load(&slot->request);
    if (!id || load(&slot->closed) == id || load(&slot->active))
        return 0;
    if (load(&slot->cancel) == id) {
        publish(&slot->closed, id);
        return 0;
    }
    struct exchange_job job = {.slot = slot, .id = id, .wait = wait, .context = context, .timing = timing};
    slot->done = 0;
    slot->total = 0;
    publish(&slot->active, id);
    int ok = render(&job, weights, weight_count, backend);
    int committed = step(&job, ok ? M5_SAVED_PIXELS : M5_REJECTED, 0, 0) && ok;
    publish(&slot->active, 0);
    publish(&slot->closed, id);
    return committed;
}

int m5_run_exchange_timed(struct m5_exchange *slot, const float *weights, unsigned weight_count,
                          int (*wait)(void *), void *context, struct m5_exchange_timing *timing)
{
    return m5_run_exchange_with_backend(slot, weights, weight_count, wait, context, timing, NULL);
}

int m5_run_exchange(struct m5_exchange *slot, const float *weights, unsigned weight_count,
                    int (*wait)(void *), void *context)
{
    return m5_run_exchange_timed(slot, weights, weight_count, wait, context, NULL);
}
