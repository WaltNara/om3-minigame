/* Valid 3x3 convolution for the 16-channel spatial layer in the standard model.
 * Input and output are NHWC. Weights are [output][y][x][input]. This probe
 * returns raw sums so the reference can check the integer arithmetic exactly.
 */
#include "neon_dot.h"

enum { channels = 16, kernel = 3, taps = kernel * kernel * channels };

void sr43_bottleneck(const int8_t *input, const int8_t *weights, int32_t *output,
                     unsigned width, unsigned height)
{
    for (unsigned row = 2; row < height; row++) {
        for (unsigned col = 2; col < width; col++) {
            for (unsigned out = 0; out < channels; out += 4) {
                const int8_t *filter = weights + out * taps;
                int32x4_t a = vdupq_n_s32(0), b = a, c = a, d = a;
                for (unsigned ky = 0; ky < kernel; ky++) {
                    const int8_t *src = input + ((row - 2 + ky) * width + col - 2) * channels;
                    for (unsigned kx = 0; kx < kernel; kx++) {
                        int8x16_t v = vld1q_s8(src + kx * channels);
                        const int8_t *w = filter + (ky * kernel + kx) * channels;
                        a = mac16(a, v, vld1q_s8(w));
                        b = mac16(b, v, vld1q_s8(w + taps));
                        c = mac16(c, v, vld1q_s8(w + 2 * taps));
                        d = mac16(d, v, vld1q_s8(w + 3 * taps));
                    }
                }
                *output++ = reduce(a);
                *output++ = reduce(b);
                *output++ = reduce(c);
                *output++ = reduce(d);
            }
        }
    }
}
