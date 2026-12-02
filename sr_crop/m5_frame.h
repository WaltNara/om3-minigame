#ifndef OM3_M5_FRAME_H
#define OM3_M5_FRAME_H

#include <stddef.h>
#include <stdint.h>

enum { M5_TILE_SIDE = 128, M5_TILE_HALO = 9, M5_TILE_INTERIOR = M5_TILE_SIDE-2*M5_TILE_HALO };

/* Mapped CPU views, with capacity measured from the first visible byte.
 * The caller owns and synchronizes both buffers. Format is full-range BT.601
 * Y0 Cb Y1 Cr. Confirm this convention for the actual Trim descriptor first.
 * A crop is expressed in decoded source pixels before the stock scaler. */
struct m5_frame {
    uint8_t *data;
    size_t capacity, pitch;
    unsigned width, height;
};

struct m5_crop {
    unsigned left, top, width, height;
};

/* Return 0 to cancel. Called before work and after each completed tile, on
 * the worker thread. Keep the callback short and use caller-owned state. */
typedef int (*m5_progress)(void *context, unsigned done, unsigned total);

enum m5_result { M5_CANCELLED = -1, M5_FAILED = 0, M5_COMPLETE = 1 };

/* One complete tile. Input and output are normalized planar RGB, with
 * 128 × 128 and 256 × 256 samples per plane respectively. The callback
 * owns its accelerator work buffers and can retain copies independently.
 * The caller reuses input and output as soon as the callback returns. */
struct m5_tile_backend {
    enum m5_result (*run)(void *context, const float *input, float *output);
    void *context;
};

/* Destination must be a separate buffer exactly twice the crop dimensions.
 * Only submit it for encoding after success (1). Failure (0) may leave a
 * partially written destination. The selected source remains read-only. */
int m5_render_crop(const struct m5_frame *source, struct m5_crop crop,
                   struct m5_frame *dest, const float *weights, size_t weight_count);

enum m5_result m5_render_crop_controlled(const struct m5_frame *source, struct m5_crop crop,
                                        struct m5_frame *dest, const float *weights,
                                        size_t weight_count, m5_progress progress, void *context);

enum m5_result m5_render_crop_with_backend(const struct m5_frame *source, struct m5_crop crop,
                                          struct m5_frame *dest, const float *weights,
                                          size_t weight_count, m5_progress progress, void *context,
                                          const struct m5_tile_backend *backend);

#endif
