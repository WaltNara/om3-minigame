/* SESR-M5 stage between the camera's decoded frame and JPEG recorder. */
#include "m5_frame.h"
#include <math.h>
#include <stdlib.h>

unsigned image_values(void), enhanced_values(void), weight_values(void), workspace_values(void);
void sr_graph(const float *, const float *, float *, float *);

enum { tile = M5_TILE_SIDE, halo = M5_TILE_HALO, interior = M5_TILE_INTERIOR, side = 2 * tile };

static int valid_frame(const struct m5_frame *frame)
{
    if (!frame || !frame->data || !frame->width || frame->width % 2 || !frame->height ||
        frame->width > 12000 || frame->height > 12000)
        return 0;
    size_t row = (size_t)frame->width * 2;
    return frame->pitch >= row && frame->capacity >= row &&
           frame->height - 1 <= (frame->capacity - row) / frame->pitch &&
           frame->capacity <= UINTPTR_MAX - (uintptr_t)frame->data;
}

static int overlaps(const struct m5_frame *frame, uintptr_t start, size_t length)
{
    uintptr_t base = (uintptr_t)frame->data;
    return start >= base ? start - base < frame->capacity : base - start < length;
}

static unsigned min_u(unsigned a, unsigned b) { return a < b ? a : b; }

/* Shift the tile against real photo boundaries, so layer padding takes
 * effect at the same pixels as in a whole-frame inference. */
static unsigned tile_start(unsigned position, unsigned extent)
{
    return min_u(position > halo ? position - halo : 0, extent - tile);
}

static float clip255(float v) { return v < 0 ? 0 : v > 255 ? 255 : v; }
static uint8_t byte(float v) { return (uint8_t)(clip255(v) + 0.5f); }

static void unpack(const struct m5_frame *src, unsigned left, unsigned top, float *input)
{
    const unsigned plane = tile * tile;
    for (unsigned y = 0; y < tile; ++y) {
        const uint8_t *row = src->data + (top + y) * src->pitch;
        for (unsigned x = 0; x < tile; ++x) {
            unsigned sx = left + x;
            const uint8_t *pair = row + (sx / 2) * 4;
            float luma = pair[2 * (sx % 2)], cb = pair[1] - 128, cr = pair[3] - 128;
            unsigned i = y * tile + x;
            input[i] = clip255(luma + 1.402f * cr) / 255;
            input[plane + i] = clip255(luma - .344136f * cb - .714136f * cr) / 255;
            input[2 * plane + i] = clip255(luma + 1.772f * cb) / 255;
        }
    }
}

static int pack(const float *output, uint8_t *row, unsigned width, unsigned index)
{
    const unsigned plane = side * side;
    for (unsigned x = 0; x < width; x += 2) {
        float cb = 0, cr = 0;
        for (unsigned k = 0; k < 2; ++k) {
            unsigned i = index + x + k;
            float r = output[i], g = output[plane + i], b = output[2 * plane + i];
            if (!isfinite(r) || !isfinite(g) || !isfinite(b))
                return 0;
            r = clip255(r * 255);
            g = clip255(g * 255);
            b = clip255(b * 255);
            float luma = .299f * r + .587f * g + .114f * b;
            row[2 * (x + k)] = byte(luma);
            cb += (b - luma) / 1.772f;
            cr += (r - luma) / 1.402f;
        }
        row[2 * x + 1] = byte(128 + .5f * cb);
        row[2 * x + 3] = byte(128 + .5f * cr);
    }
    return 1;
}

enum m5_result m5_render_crop_with_backend(const struct m5_frame *source, struct m5_crop crop,
                                          struct m5_frame *dest, const float *weights,
                                          size_t weight_count, m5_progress progress, void *context,
                                          const struct m5_tile_backend *backend)
{
    if (!valid_frame(source) || !valid_frame(dest) ||
        source->width < tile || source->height < tile ||
        !crop.width || !crop.height || crop.width > source->width || crop.height > source->height ||
        crop.left > source->width - crop.width || crop.top > source->height - crop.height ||
        dest->width != 2 * crop.width || dest->height != 2 * crop.height ||
        overlaps(dest, (uintptr_t)source->data, source->capacity))
        return M5_FAILED;
    if (backend ? !backend->run :
        !weights || weight_count != weight_values() || image_values() != 3 * tile * tile ||
        enhanced_values() != 3 * side * side ||
        overlaps(dest, (uintptr_t)weights, weight_count * sizeof(float)))
        return M5_FAILED;

    unsigned total = ((crop.width + interior - 1) / interior) *
                     ((crop.height + interior - 1) / interior);
    unsigned done = 0;
    if (progress && !progress(context, done, total))
        return M5_CANCELLED;

    const size_t input_values = 3 * tile * tile, output_values = 3 * side * side;
    size_t count = input_values + output_values + (backend ? 0 : workspace_values());
    float *input = malloc(count * sizeof(float));
    if (!input)
        return M5_FAILED;
    float *output = input + input_values, *arena = output + output_values;
    enum m5_result result = M5_COMPLETE;
    for (unsigned y = 0; result == M5_COMPLETE && y < crop.height; y += interior) {
        unsigned top = tile_start(crop.top + y, source->height);
        unsigned h = min_u(interior, crop.height - y);
        for (unsigned x = 0; result == M5_COMPLETE && x < crop.width; x += interior) {
            unsigned left = tile_start(crop.left + x, source->width);
            unsigned w = min_u(interior, crop.width - x);
            unpack(source, left, top, input);
            if (backend) {
                result = backend->run(backend->context, input, output);
                if (result != M5_COMPLETE && result != M5_CANCELLED)
                    result = M5_FAILED;
            } else {
                sr_graph(input, weights, output, arena);
            }
            for (unsigned dy = 0; result == M5_COMPLETE && dy < 2 * h; ++dy) {
                unsigned i = (2 * (crop.top + y - top) + dy) * side + 2 * (crop.left + x - left);
                uint8_t *row = dest->data + (2 * y + dy) * dest->pitch + 4 * x;
                if (!pack(output, row, 2 * w, i))
                    result = M5_FAILED;
            }
            if (result == M5_COMPLETE && progress && !progress(context, ++done, total))
                result = M5_CANCELLED;
        }
    }
    free(input);
    return result;
}

enum m5_result m5_render_crop_controlled(const struct m5_frame *source, struct m5_crop crop,
                                        struct m5_frame *dest, const float *weights,
                                        size_t weight_count, m5_progress progress, void *context)
{
    return m5_render_crop_with_backend(source, crop, dest, weights, weight_count, progress, context, NULL);
}

int m5_render_crop(const struct m5_frame *source, struct m5_crop crop,
                   struct m5_frame *dest, const float *weights, size_t weight_count)
{
    return m5_render_crop_controlled(source, crop, dest, weights, weight_count, NULL, NULL)
           == M5_COMPLETE;
}
