#include "sr43_worker.h"

#include <stddef.h>

#if defined(__ARM_NEON)
#include "neon_dot.h"
#endif

enum { max_width = 48, max_layers = 26, max_tile = 160 };

struct layer {
    const int8_t *weights;
    int32_t bias[max_width];
    unsigned shift;
};

static uint32_t word(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static unsigned padded(unsigned count)
{
    return (count + 15) & ~15u;
}

static int parse_layer(const uint8_t **data, uint32_t *remaining,
                       struct layer *layer, unsigned inputs, unsigned outputs, unsigned kernel)
{
    uint32_t bytes = padded(inputs) * outputs * kernel * kernel;
    uint32_t header = (outputs + 1) * 4;
    const uint8_t *p = *data;
    if (*remaining < header + bytes || word(p) > 30)
        return 0;
    layer->shift = word(p);
    for (unsigned i = 0; i < outputs; i++) {
        uint32_t bits = word(p + (i + 1) * 4);
        int32_t bias = bits <= INT32_MAX ? (int32_t)bits : -1 - (int32_t)~bits;
        if (bias < -(1 << 30) || bias > (1 << 30))
            return 0;
        layer->bias[i] = bias;
    }
    layer->weights = (const int8_t *)(p + header);
    *remaining -= header + bytes;
    *data += header + bytes;
    return 1;
}

#if defined(__ARM_NEON)
static inline int32x2_t sum_lanes(int32x4_t a, int32x4_t b)
{
    return vpadd_s32(vadd_s32(vget_low_s32(a), vget_high_s32(a)),
                     vadd_s32(vget_low_s32(b), vget_high_s32(b)));
}

static inline void store_four(int8_t *dest, int32x4_t sums, const int32_t *bias,
                              int32x4_t shift, int relu, int residual)
{
    int32x4_t value = vaddq_s32(sums, vld1q_s32(bias));
    /* Round magnitudes so negative halfway cases round away from zero too. */
    int32x4_t sign = vshrq_n_s32(value, 31);
    int32x4_t magnitude = vrshlq_s32(vabsq_s32(value), shift);
    value = vsubq_s32(veorq_s32(magnitude, sign), sign);
    if (residual) {
        uint32_t previous;
        __builtin_memcpy(&previous, dest, sizeof previous);
        int16x8_t skip = vmovl_s8(vreinterpret_s8_u32(vdup_n_u32(previous)));
        value = vaddq_s32(value, vmovl_s16(vget_low_s16(skip)));
    }
    int16x4_t half = vqmovn_s32(value);
    int8x8_t bytes = vqmovn_s16(vcombine_s16(half, half));
    if (relu)
        bytes = vmax_s8(bytes, vdup_n_s8(0));
    uint32_t result = vget_lane_u32(vreinterpret_u32_s8(bytes), 0);
    __builtin_memcpy(dest, &result, sizeof result);
}
#else
static int32_t rescale(int32_t value, unsigned shift)
{
    if (!shift)
        return value;
    unsigned positive = (unsigned)(value < 0 ? -value : value);
    int32_t rounded = (int32_t)((positive + (1u << (shift - 1))) >> shift);
    return value < 0 ? -rounded : rounded;
}

static int8_t clamp(int32_t value, int32_t minimum)
{
    if (value < minimum)
        return (int8_t)minimum;
    return value > 127 ? 127 : (int8_t)value;
}
#endif

static void convolution(const struct layer *layer, const int8_t *source, int8_t *dest,
                        unsigned width, unsigned height, unsigned input_pitch,
                        unsigned outputs, unsigned kernel, int relu, int residual)
{
    unsigned output_pitch = padded(outputs);
    unsigned tap_count = kernel * kernel * input_pitch;
    unsigned radius = kernel / 2;
#if defined(__ARM_NEON)
    int32x4_t shift = vdupq_n_s32(-(int32_t)layer->shift);
#endif
    for (unsigned y = 0; y < height; y++) {
        for (unsigned x = 0; x < width; x++, dest += output_pitch) {
            unsigned ky_min = y < radius ? radius - y : 0;
            unsigned kx_min = x < radius ? radius - x : 0;
            unsigned ky_end = y + radius < height ? kernel : height + radius - y;
            unsigned kx_end = x + radius < width ? kernel : width + radius - x;
            unsigned out = 0;
#if defined(__ARM_NEON)
            /* Consecutive horizontal taps are consecutive bytes in both
             * tensors, including at a clipped image boundary. */
            unsigned row_bytes = (kx_end - kx_min) * input_pitch;
            unsigned cell = (y + ky_min - radius) * width + x + kx_min - radius;
            const int8_t *input_start = source + cell * input_pitch;
            const int8_t *filter_start = layer->weights + (ky_min * kernel + kx_min) * input_pitch;
            for (; out < outputs; out += 4) {
                int32x4_t a = vdupq_n_s32(0), b = a, c = a, d = a;
                const int8_t *filter = filter_start + out * tap_count;
                for (unsigned ky = ky_min; ky < ky_end; ky++) {
                    unsigned row = ky - ky_min;
                    const int8_t *p = input_start + row * width * input_pitch;
                    const int8_t *w = filter + row * kernel * input_pitch;
                    for (unsigned i = 0; i < row_bytes; i += 16) {
                        int8x16_t values = vld1q_s8(p + i);
                        a = mac16(a, values, vld1q_s8(w + i));
                        b = mac16(b, values, vld1q_s8(w + tap_count + i));
                        c = mac16(c, values, vld1q_s8(w + 2 * tap_count + i));
                        d = mac16(d, values, vld1q_s8(w + 3 * tap_count + i));
                    }
                }
                int32x4_t sums = vcombine_s32(sum_lanes(a, b), sum_lanes(c, d));
                store_four(dest + out, sums, layer->bias + out, shift, relu, residual);
            }
#else
            for (; out < outputs; out++) {
                int32_t sum = layer->bias[out];
                const int8_t *filter = layer->weights + out * tap_count;
                for (unsigned ky = ky_min; ky < ky_end; ky++) {
                    for (unsigned kx = kx_min; kx < kx_end; kx++) {
                        unsigned cell = (y + ky - radius) * width + (x + kx - radius);
                        const int8_t *p = source + cell * input_pitch;
                        const int8_t *w = filter + (ky * kernel + kx) * input_pitch;
                        for (unsigned i = 0; i < input_pitch; i++)
                            sum += p[i] * w[i];
                    }
                }
                int32_t value = rescale(sum, layer->shift);
                if (residual)
                    value += dest[out];
                dest[out] = clamp(value, relu ? 0 : -128);
            }
#endif
            for (; out < output_pitch; out++)
                dest[out] = 0;
        }
    }
}

static void pack(const struct sr43_tile *tile, int8_t *packed)
{
    for (unsigned y = 0; y < tile->height; y++) {
        for (unsigned x = 0; x < tile->width; x++, packed += 16) {
            const uint8_t *src = tile->input + y * 3 * tile->input_pitch + x * 3;
            for (unsigned phase = 0; phase < 9; phase++)
                packed[phase] = (int8_t)((int)src[(phase / 3) * tile->input_pitch + phase % 3] - 128);
            for (unsigned phase = 9; phase < 16; phase++)
                packed[phase] = 0;
        }
    }
}

static int valid_plane(unsigned width, unsigned height, uint32_t pitch, uint32_t bytes)
{
    return pitch >= width && width <= bytes && pitch <= (bytes - width) / (height - 1);
}

int sr43_run(const uint8_t *model, uint32_t model_size, const struct sr43_tile *tile,
             int8_t *workspace, uint32_t workspace_size)
{
    if (!model || !tile || !workspace || model_size < 16 ||
        word(model) != 0x33345253u || word(model + 4) != 1 ||
        !tile->input || !tile->output || !tile->width || !tile->height ||
        tile->width > max_tile || tile->height > max_tile)
        return 0;
    /* The pixel planes have at least three rows. Limit the supplied pitches
     * before arithmetic, including the address offsets inside the loops. */
    unsigned width = tile->width, height = tile->height;
    if (!valid_plane(width * 3, height * 3, tile->input_pitch, tile->input_size) ||
        !valid_plane(width * 4, height * 4, tile->output_pitch, tile->output_size))
        return 0;
    unsigned channels = word(model + 8), blocks = word(model + 12);
    if (!((channels == 24 && blocks == 4) || (channels == 32 && blocks == 6) ||
          (channels == 48 && blocks == 8)))
        return 0;
    unsigned inner = channels / 2, pixels = width * height;
    unsigned wide = padded(channels), narrow = padded(inner);
    if (workspace_size < pixels * (wide + 2 * narrow))
        return 0;

    struct layer layers[max_layers];
    const uint8_t *data = model + 16;
    uint32_t remaining = model_size - 16;
    unsigned head = 1 + blocks * 3;
    if (!parse_layer(&data, &remaining, layers, 9, channels, 3))
        return 0;
    for (unsigned i = 1; i < head; i += 3) {
        if (!parse_layer(&data, &remaining, layers+i, channels, inner, 1) ||
            !parse_layer(&data, &remaining, layers+i+1, inner, inner, 3) ||
            !parse_layer(&data, &remaining, layers+i+2, inner, channels, 1))
            return 0;
    }
    if (!parse_layer(&data, &remaining, layers+head, channels, 16, 3) || remaining)
        return 0;

    int8_t *features = workspace;
    int8_t *first = features + pixels * wide;
    int8_t *second = first + pixels * narrow;
    pack(tile, first);
    convolution(layers, first, features, width, height, 16, channels, 3, 0, 0);
    for (unsigned i = 1; i < head; i += 3) {
        convolution(layers+i, features, first, width, height, wide, inner, 1, 1, 0);
        convolution(layers+i+1, first, second, width, height, narrow, inner, 3, 1, 0);
        convolution(layers+i+2, second, features, width, height, narrow, channels, 1, 0, 1);
    }
    convolution(layers+head, features, first, width, height, wide, 16, 3, 0, 0);
    for (unsigned y = 0; y < height; y++) {
        for (unsigned x = 0; x < width; x++, first += 16) {
            int8_t *dest = tile->output + y * 4 * tile->output_pitch + x * 4;
            for (unsigned phase = 0; phase < 16; phase++)
                dest[(phase / 4) * tile->output_pitch + phase % 4] = first[phase];
        }
    }
    return 1;
}
