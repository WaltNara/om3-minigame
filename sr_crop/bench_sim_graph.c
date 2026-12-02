#define _POSIX_C_SOURCE 200809L
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

unsigned image_values(void), enhanced_values(void), weight_values(void), workspace_values(void);
void sr_graph(const float *, const float *, float *, float *);

static int read_values(const char *path, float *values, unsigned n)
{
    FILE *file = fopen(path, "rb");
    if (!file)
        return 0;
    int ok = fread(values, sizeof(float), n, file) == n && fgetc(file) == EOF && !ferror(file);
    fclose(file);
    return ok;
}

static double elapsed(const struct timespec *start, const struct timespec *end)
{
    return end->tv_sec - start->tv_sec + 1e-9 * (end->tv_nsec - start->tv_nsec);
}

int main(int argc, char **argv)
{
    if (argc != 4) {
        fprintf(stderr, "Usage: %s IMAGE.f32 WEIGHTS.f32 REFERENCE.f32\n", argv[0]);
        return 2;
    }
    unsigned inputs = image_values(), outputs = enhanced_values(), coefficients = weight_values();
    float *image = malloc(inputs * sizeof(float));
    float *weights = malloc(coefficients * sizeof(float));
    float *result = malloc(outputs * sizeof(float));
    float *reference = malloc(outputs * sizeof(float));
    float *arena = malloc(workspace_values() * sizeof(float));
    if (!image || !weights || !result || !reference || !arena ||
        !read_values(argv[1], image, inputs) || !read_values(argv[2], weights, coefficients) ||
        !read_values(argv[3], reference, outputs)) {
        fprintf(stderr, "Cannot load benchmark inputs or allocate workspace\n");
        return 1;
    }
    sr_graph(image, weights, result, arena);
    enum { runs = 5 };
    for (unsigned i = 0; i < runs; ++i) {
        struct timespec start, end;
        if (clock_gettime(CLOCK_MONOTONIC, &start))
            return 1;
        sr_graph(image, weights, result, arena);
        if (clock_gettime(CLOCK_MONOTONIC, &end))
            return 1;
        printf("run %u %.3f ms\n", i + 1, 1000 * elapsed(&start, &end));
    }
    float peak = 0;
    for (unsigned i = 0; i < outputs; ++i) {
        if (!isfinite(result[i]) || !isfinite(reference[i]))
            return 1;
        float difference = fabsf(result[i] - reference[i]);
        if (difference > peak)
            peak = difference;
    }
    printf("%u samples, max abs error %.8g, workspace %zu bytes\n",
           outputs, peak, (size_t)workspace_values() * sizeof(float));
    return peak > 0.0002f;
}
