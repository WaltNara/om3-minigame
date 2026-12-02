/* Run the standard model's spatial convolution at tile size on an ARM body. */
#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <time.h>

enum { width = 128, height = 96, channels = 16, repeats = 200 };
static int8_t input[(width + 2) * (height + 2) * channels];
static int8_t weights[9 * channels * channels];
static int32_t output[width * height * channels];

void sr43_bottleneck(const int8_t *input, const int8_t *weights, int32_t *output,
                     unsigned width, unsigned height);

typedef struct {
    unsigned start, rows;
} Stripe;

static void *convolve(void *arg)
{
    const Stripe *stripe = arg;
    for (unsigned run = 0; run < repeats; run++) {
        sr43_bottleneck(input + stripe->start * (width + 2) * channels,
                        weights, output + stripe->start * width * channels,
                        width + 2, stripe->rows + 2);
    }
    return NULL;
}

static double seconds(struct timespec start, struct timespec end)
{
    return (double)(end.tv_sec - start.tv_sec) + 1e-9 * (end.tv_nsec - start.tv_nsec);
}

static int bench(unsigned workers)
{
    Stripe first = {0, height / workers};
    Stripe second = {height / 2, height / 2};
    struct timespec start, end;
    pthread_t other;
    if (clock_gettime(CLOCK_MONOTONIC, &start) != 0)
        return 1;
    if (workers == 2 && pthread_create(&other, NULL, convolve, &second) != 0)
        return 1;
    convolve(&first);
    if (workers == 2 && pthread_join(other, NULL) != 0)
        return 1;
    if (clock_gettime(CLOCK_MONOTONIC, &end) != 0)
        return 1;
    double elapsed = seconds(start, end);
    if (elapsed <= 0)
        return 1;
    int64_t checksum = 0;
    for (unsigned i = 0; i < sizeof output / sizeof *output; i++)
        checksum += output[i];
    double gmac = (double)repeats * width * height * 9 * channels * channels / 1e9;
    printf("%u worker(s) %.3f s %.3f GMAC/s checksum=%" PRId64 "\n",
           workers, elapsed, gmac / elapsed, checksum);
    return 0;
}

int main(void)
{
    for (unsigned i = 0; i < sizeof input; i++)
        input[i] = (int8_t)((int)((i ^ (i >> 5)) & 255) - 128);
    for (unsigned i = 0; i < sizeof weights; i++)
        weights[i] = (int8_t)((int)((i * 13 + (i >> 3)) & 255) - 128);
    return bench(1) || bench(2);
}
