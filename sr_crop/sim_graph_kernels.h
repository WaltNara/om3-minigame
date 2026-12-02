#include <math.h>
#include <stdint.h>
#include <string.h>

#if defined(__ARM_NEON) && !defined(SR_SCALAR)
#include <arm_neon.h>
#endif

/* Fixed-size NCHW inference. Padding is staged once so that the inner
 * accumulation has contiguous loads and no per-tap boundary checks. */
static __attribute__((noinline)) void conv(const float *src, const float *weight, const float *bias,
                 float *dst, float *pad, unsigned width, unsigned height,
                 unsigned inputs, unsigned outputs, unsigned kernel, unsigned groups)
{
    unsigned radius = kernel / 2;
    unsigned pitch = width + 2 * radius, rows = height + 2 * radius;
    if (radius) {
        memset(pad, 0, inputs * pitch * rows * sizeof(float));
        for (unsigned c = 0; c < inputs; ++c)
            for (unsigned y = 0; y < height; ++y)
                memcpy(pad + (c * rows + y + radius) * pitch + radius,
                       src + (c * height + y) * width, width * sizeof(float));
        src = pad;
    }
    unsigned in_group = inputs / groups, out_group = outputs / groups;
    for (unsigned out = 0; out < outputs; ++out) {
        const float *base = src + (out / out_group) * in_group * pitch * rows;
        const float *filter = weight + out * in_group * kernel * kernel;
        for (unsigned y = 0; y < height; ++y) {
            unsigned x = 0;
#if defined(__ARM_NEON) && !defined(SR_SCALAR)
            for (; x + 8 <= width; x += 8) {
                float32x4_t low = vdupq_n_f32(bias ? bias[out] : 0), high = low;
                const float *tap = filter;
                for (unsigned c = 0; c < in_group; ++c) {
                    for (unsigned ky = 0; ky < kernel; ++ky) {
                        const float *row = base + (c * rows + y + ky) * pitch + x;
                        for (unsigned kx = 0; kx < kernel; ++kx) {
                            float coeff = *tap++;
                            low = vmlaq_n_f32(low, vld1q_f32(row + kx), coeff);
                            high = vmlaq_n_f32(high, vld1q_f32(row + kx + 4), coeff);
                        }
                    }
                }
                float *target = dst + (out * height + y) * width + x;
                vst1q_f32(target, low);
                vst1q_f32(target + 4, high);
            }
            for (; x + 4 <= width; x += 4) {
                float32x4_t sum = vdupq_n_f32(bias ? bias[out] : 0);
                const float *tap = filter;
                for (unsigned c = 0; c < in_group; ++c) {
                    for (unsigned ky = 0; ky < kernel; ++ky) {
                        const float *row = base + (c * rows + y + ky) * pitch + x;
                        for (unsigned kx = 0; kx < kernel; ++kx)
                            sum = vmlaq_n_f32(sum, vld1q_f32(row + kx), *tap++);
                    }
                }
                vst1q_f32(dst + (out * height + y) * width + x, sum);
            }
#endif
            for (; x < width; ++x) {
                float sum = bias ? bias[out] : 0;
                const float *tap = filter;
                for (unsigned c = 0; c < in_group; ++c) {
                    for (unsigned ky = 0; ky < kernel; ++ky) {
                        const float *row = base + (c * rows + y + ky) * pitch + x;
                        for (unsigned kx = 0; kx < kernel; ++kx)
                            sum += row[kx] * *tap++;
                    }
                }
                dst[(out * height + y) * width + x] = sum;
            }
        }
    }
}

static void max_pool(const float *src, float *dst, unsigned channels,
                     unsigned width, unsigned height, unsigned step)
{
    for (unsigned c = 0; c < channels; ++c) {
        for (unsigned y = 0; y < height; y += step) {
            for (unsigned x = 0; x < width; x += step) {
                float maximum = src[(c * height + y) * width + x];
                for (unsigned dy = 0; dy < step; ++dy)
                    for (unsigned dx = 0; dx < step; ++dx) {
                        float value = src[(c * height + y + dy) * width + x + dx];
                        if (value > maximum)
                            maximum = value;
                    }
                *dst++ = maximum;
            }
        }
    }
}

static void resize_linear(const float *src, float *dst, unsigned channels,
                          unsigned sw, unsigned sh, unsigned dw, unsigned dh)
{
    for (unsigned c = 0; c < channels; ++c) {
        for (unsigned y = 0; y < dh; ++y) {
            float sy = (y + 0.5f) * sh / dh - 0.5f;
            if (sy < 0) sy = 0;
            unsigned a = (unsigned)sy, b = a + (a + 1 < sh);
            float wy = sy - a;
            for (unsigned x = 0; x < dw; ++x) {
                float sx = (x + 0.5f) * sw / dw - 0.5f;
                if (sx < 0) sx = 0;
                unsigned l = (unsigned)sx, r = l + (l + 1 < sw);
                float wx = sx - l;
                float top = src[a * sw + l] * (1-wx) + src[a * sw + r] * wx;
                float bottom = src[b * sw + l] * (1-wx) + src[b * sw + r] * wx;
                *dst++ = top * (1-wy) + bottom * wy;
            }
        }
        src += sw * sh;
    }
}
