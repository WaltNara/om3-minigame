/* Time the whole camera model on a production-sized tile, including its halo. */
#define _POSIX_C_SOURCE 200809L
#include "sr43_worker.h"

#include <inttypes.h>
#include <stdio.h>
#include <time.h>

enum { max_width = 148, max_height = 116, max_channels = 112 };
static uint8_t model[128 * 1024];
static uint8_t input[max_width * max_height * 9];
static int8_t output[max_width * max_height * 16];
static int8_t workspace[max_width * max_height * max_channels];

int main(int argc, char **argv)
{
    if (argc != 2) {
        fprintf(stderr, "Usage: bench_worker MODEL.sr43\n");
        return 2;
    }
    FILE *file = fopen(argv[1], "rb");
    if (!file) {
        perror(argv[1]);
        return 1;
    }
    size_t bytes = fread(model, 1, sizeof model, file);
    int invalid = ferror(file) || !feof(file) || bytes < 16;
    fclose(file);
    if (invalid) {
        fprintf(stderr, "Cannot read the model bundle\n");
        return 1;
    }
    unsigned blocks = model[12];
    if (!(blocks == 4 || blocks == 6 || blocks == 8))
        return 1;
    unsigned halo = blocks + 2;
    struct sr43_tile tile = {
        .input = input, .output = output,
        .width = 128 + 2 * halo, .height = 96 + 2 * halo,
        .input_size = sizeof input, .output_size = sizeof output,
    };
    tile.input_pitch = tile.width * 3;
    tile.output_pitch = tile.width * 4;
    for (unsigned i = 0; i < tile.input_pitch * tile.height * 3; i++)
        input[i] = (uint8_t)(i ^ (i >> 5));

    enum { repeats = 5 };
    struct timespec start, end;
    if (clock_gettime(CLOCK_MONOTONIC, &start))
        return 1;
    for (unsigned i = 0; i < repeats; i++) {
        if (!sr43_run(model, bytes, &tile, workspace, sizeof workspace)) {
            fprintf(stderr, "Worker rejected the model or tile\n");
            return 1;
        }
    }
    if (clock_gettime(CLOCK_MONOTONIC, &end))
        return 1;
    double elapsed = (double)(end.tv_sec - start.tv_sec) +
                     1e-9 * (end.tv_nsec - start.tv_nsec);
    int64_t checksum = 0;
    for (unsigned i = 0; i < tile.output_pitch * tile.height * 4; i++)
        checksum += output[i];
    printf("%" PRIu32 "x%" PRIu32 " packed tile, %u runs, %.3f ms per tile, checksum=%" PRId64 "\n",
           tile.width, tile.height, repeats, 1000 * elapsed / repeats, checksum);
    return 0;
}
