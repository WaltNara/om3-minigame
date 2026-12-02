#ifndef OM3_NEON_DOT_H
#define OM3_NEON_DOT_H

#include <arm_neon.h>
#include <stdint.h>

static inline int32x4_t mac16(int32x4_t sum, int8x16_t input, int8x16_t weight)
{
    int16x8_t low = vmull_s8(vget_low_s8(input), vget_low_s8(weight));
    int16x8_t high = vmull_s8(vget_high_s8(input), vget_high_s8(weight));
    return vpadalq_s16(vpadalq_s16(sum, low), high);
}

static inline int32_t reduce(int32x4_t sum)
{
    int32x2_t pair = vadd_s32(vget_low_s32(sum), vget_high_s32(sum));
    return vget_lane_s32(vpadd_s32(pair, pair), 0);
}

#endif
