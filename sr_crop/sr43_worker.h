#ifndef OM3_SR43_WORKER_H
#define OM3_SR43_WORKER_H

#include <stdint.h>

/* Pointers belong to the worker's address space. All five buffers (including
 * the model, workspace and job descriptor) must be distinct. Width and height
 * are packed grid cells, including the context supplied by the caller.
 */
struct sr43_tile {
    const uint8_t *input;
    int8_t *output;
    uint32_t width, height;
    uint32_t input_pitch, output_pitch;
    uint32_t input_size, output_size;
};

/* Input is uint8 luma, 3 x 3 samples per cell. Output is signed luma correction,
 * 4 x 4 samples per cell. Returns 1 on success and 0 on invalid geometry or
 * model. Workspace size is cells * (padded_width + 2 * padded_half_width).
 */
int sr43_run(const uint8_t *model, uint32_t model_size, const struct sr43_tile *tile,
             int8_t *workspace, uint32_t workspace_size);

#endif
