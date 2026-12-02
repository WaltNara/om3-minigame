#ifndef OM3_M5_MATRIX_H
#define OM3_M5_MATRIX_H

#include "m5_frame.h"

/* Per-edit synchronous projection service. The service owns the layer banks,
 * DMA buffers, synchronization and device-specific bias/scale configuration.
 * It returns only after it has stopped accessing both buffers. */
struct m5_matrix_device {
    enum m5_result (*project)(void *context, unsigned layer, unsigned positions,
                              const int16_t *packed_input, int16_t *dense_output);
    void *context;
};

struct m5_matrix_workspace;
struct m5_matrix_workspace *m5_matrix_open(struct m5_matrix_device device);
void m5_matrix_close(struct m5_matrix_workspace *workspace);
/* Compatible with m5_tile_backend.run. One workspace per rendering worker. */
enum m5_result m5_matrix_tile(void *workspace, const float *input, float *output);

#endif
