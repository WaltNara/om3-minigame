#ifndef OM3_M5_PLAYBACK_H
#define OM3_M5_PLAYBACK_H

#include "m5_frame.h"

/* Landscape E147 Trimming request at the call to play_img_resize_yc.
 * Addresses in the firmware descriptors are deliberately ignored. The
 * caller provides mapped buffers, real capacities, and actual pitches. */
struct m5_trim_plan {
    struct m5_crop crop;
    unsigned source_width, source_height;
    unsigned width, height;
    size_t minimum_pitch;
};

int m5_plan_trim(const uint8_t trim_src[24], const uint8_t trim_dst[24],
                 struct m5_trim_plan *plan);

/* Invoke after acquiring and invalidating the decoded frame. The caller
 * publishes and cleans the output only on success, before JPEG encoding. */
enum m5_result m5_render_trim(const struct m5_trim_plan *plan, const struct m5_frame *source,
                              struct m5_frame *dest, const float *weights, size_t weight_count,
                              m5_progress progress, void *context);

#endif
