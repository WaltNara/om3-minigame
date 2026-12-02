#include "m5_playback.h"

static unsigned le16(const uint8_t *p)
{
    return p[0] | (unsigned)p[1] << 8;
}

int m5_plan_trim(const uint8_t src[24], const uint8_t dst[24], struct m5_trim_plan *plan)
{
    if (!src || !dst || !plan || le16(dst + 8) != 0x0c02)
        return 0;

    unsigned width = le16(src + 10), height = le16(src + 12);
    unsigned crop_w = le16(src + 18), crop_h = le16(src + 20);
    unsigned cx = le16(src + 14), cy = le16(src + 16);
    if (width < height || width < 128 || height < 128 || width % 2 ||
        width > 5184 || height > 3888 || !crop_h || crop_w < crop_h ||
        crop_w > width / 2 || crop_h > height / 2 ||
        le16(dst + 10) != crop_w || le16(dst + 12) != crop_h ||
        le16(dst + 18) != crop_w || le16(dst + 20) != crop_h ||
        cx < crop_w / 2 || cy < crop_h / 2)
        return 0;

    unsigned left = (cx - crop_w / 2) & ~1u, top = cy - crop_h / 2;
    if (left > width - crop_w || top > height - crop_h)
        return 0;
    *plan = (struct m5_trim_plan){
        {left, top, crop_w, crop_h}, width, height, 2 * crop_w, 2 * crop_h,
        2 * ((2 * crop_w + 63) & ~63u)
    };
    return 1;
}

enum m5_result m5_render_trim(const struct m5_trim_plan *plan, const struct m5_frame *source,
                              struct m5_frame *dest, const float *weights, size_t weight_count,
                              m5_progress progress, void *context)
{
    if (!plan || !source || !dest || source->width != plan->source_width ||
        source->height != plan->source_height ||
        dest->width != plan->width || dest->height != plan->height ||
        dest->pitch < plan->minimum_pitch)
        return M5_FAILED;
    return m5_render_crop_controlled(source, plan->crop, dest, weights, weight_count,
                                     progress, context);
}
