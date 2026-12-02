#ifndef OM3_M5_DML_DEVICE_H
#define OM3_M5_DML_DEVICE_H

#include "m5_matrix.h"
#include "m5_exchange.h"

struct m5_dml_device {
    uint32_t *control;
    int16_t *input, *weights, *output;
    struct m5_exchange *exchange;
    uint32_t id, serial;
    unsigned layer;
    int shifts[8];
#ifdef M5_DML_SPATIAL
    const float *model;
    const char *capture_path;
    float *workspace;
    float *reference;
    unsigned submissions, tiles;
    unsigned reference_us, first_tile_us;
    float first_tile_error;
    int fallback;
#ifdef M5_DML_EXPERIMENT
    unsigned experiment_bytes;
#endif
#ifdef M5_DML_CHAIN
#ifdef M5_ADAPTIVE_CHAIN
    uint8_t *output_window;
    unsigned layout, adaptive_bytes;
#endif
    int16_t *parameters;
    int bias_shift;
    unsigned probe_written;
    int16_t bias_probe[16];
    int16_t signed_probe[2][16];
    uint32_t observed[5];
    uint32_t single_before_chain;
    int16_t samples[5][3][16];
    uint64_t pack_us, wait_us, unpack_us;
#endif
#endif
};

int m5_dml_map(struct m5_dml_device *device, int fd);
void m5_dml_begin(struct m5_dml_device *device, struct m5_exchange *exchange, uint32_t id);
enum m5_result m5_dml_project(void *device, unsigned layer, unsigned count,
                              const int16_t *input, int16_t *output);
#ifdef M5_DML_SPATIAL
enum m5_result m5_dml_spatial_tile(void *device, const float *input, float *output);
#endif

#endif
