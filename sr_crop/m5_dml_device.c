#define _POSIX_C_SOURCE 200809L
#define _FILE_OFFSET_BITS 64
#include "m5_dml_device.h"
#ifdef M5_DML_CHAIN
#include "m5_dml_chain.inc"
#elif defined(M5_DML_EXPERIMENT)
#include "m5_dml_experiment.inc"
#else
#include "m5_dml_weights.inc"
#endif
#include <limits.h>
#include <math.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>

enum { input_bytes = 0x52800, weight_bytes = 0x50000 };
enum { signature, sent, received, job, error };
#ifdef M5_DML_SPATIAL
#include "sim_graph_kernels.h"
enum { side = M5_TILE_SIDE, pixels = side * side, rows = 24, pitch = 136 * 32,
       output_bytes = rows * pitch * sizeof(int16_t), release_command = 10, irq_status = 11,
       plane = 16 * pixels };
#ifdef M5_DML_CHAIN
#ifdef M5_ADAPTIVE_CHAIN
#define DML_SIGNATURE UINT32_C(0x4143444c)
enum { shared_bytes = chain_shared_bytes };
#else
#define DML_SIGNATURE UINT32_C(0x3543444c)
enum { shared_bytes = chain_shared_bytes, guard_span = chain_map_bytes };
#endif
_Static_assert(chain_map_b + chain_map_bytes + 128 <= shared_bytes,"chain mapping");
#elif defined(M5_DML_EXPERIMENT)
#define DML_SIGNATURE UINT32_C(0x5845444c)
enum { shared_bytes = 0xa7000 };
#else
#define DML_SIGNATURE UINT32_C(0x5333444c)
enum { shared_bytes = 0xa4000, guard_span = output_bytes };
#endif
unsigned workspace_values(void);
#else
enum { output_bytes = 0x33900 };
enum { shared_bytes = 0xa4000, guard_span = output_bytes };
#define DML_SIGNATURE UINT32_C(0x4d35444c)
#endif

static uint32_t load(const uint32_t *p) { return __atomic_load_n(p,__ATOMIC_ACQUIRE); }
static void publish(uint32_t *p,uint32_t v) { __atomic_store_n(p,v,__ATOMIC_RELEASE); }

int m5_dml_map(struct m5_dml_device *d, int fd)
{
    uint8_t *shared = mmap(NULL,shared_bytes,PROT_READ|PROT_WRITE,MAP_SHARED,fd,(off_t)UINT64_C(0x2a0f98000));
    if (shared == MAP_FAILED) return 0;
    uint8_t *output = mmap(NULL,0x34000,PROT_READ|PROT_WRITE,MAP_SHARED,fd,(off_t)UINT64_C(0x2a0a90000));
    if (output == MAP_FAILED) {
        munmap(shared,shared_bytes);
        return 0;
    }
    d->control = (uint32_t *)shared;
#ifdef M5_DML_CHAIN
    d->input = (int16_t *)(shared+chain_map_a);
    d->output = (int16_t *)(shared+chain_map_b);
    d->weights = (int16_t *)(shared+chain_bank);
    d->parameters = (int16_t *)(output+chain_params);
#ifdef M5_ADAPTIVE_CHAIN
    d->output_window = output;
#endif
#else
    d->input = (int16_t *)(shared+0x1000);
    d->weights = (int16_t *)(shared+0x54000);
    d->output = (int16_t *)(output+128);
#endif
    if (load(d->control+signature) == DML_SIGNATURE) {
#ifdef M5_DML_SPATIAL
        d->workspace = malloc((workspace_values()+12*pixels) * sizeof(float));
        if (d->workspace) {
            d->reference = d->workspace+workspace_values();
            return 1;
        }
#else
        return 1;
#endif
    }
    munmap(output,0x34000);
    munmap(shared,shared_bytes);
    return 0;
}

void m5_dml_begin(struct m5_dml_device *d, struct m5_exchange *exchange, uint32_t id)
{
    d->exchange = exchange;
    d->id = id;
    d->serial = load(d->control+received);
    publish(d->control+job,0);
    publish(d->control+sent,d->serial);
    d->layer = UINT_MAX;
    for (unsigned i=0; i<8; ++i) d->shifts[i] = -1;
#ifdef M5_DML_SPATIAL
    d->submissions = d->tiles = 0;
    d->fallback = 0;
    d->reference_us = d->first_tile_us = 0;
    d->first_tile_error = 0;
    publish(d->control+release_command,0);
#ifdef M5_DML_CHAIN
    d->bias_shift = -1;
    d->single_before_chain = 0;
    memset(d->observed,0,sizeof d->observed);
    d->pack_us = d->wait_us = d->unpack_us = 0;
#endif
#endif
}

static int live(const struct m5_dml_device *d)
{
    return load(&d->exchange->request) == d->id && load(&d->exchange->cancel) != d->id;
}

static enum m5_result submit(struct m5_dml_device *d)
{
    if (!live(d)) return M5_CANCELLED;
#ifdef M5_DML_SPATIAL
    if (!load(d->control+release_command))
        ++d->submissions;
#endif
    uint8_t *out = (uint8_t *)d->output;
#if defined(M5_DML_EXPERIMENT)
    unsigned guard_span = d->experiment_bytes;
#elif defined(M5_ADAPTIVE_CHAIN)
    unsigned guard_span = d->adaptive_bytes;
#endif
    memset(out-128,0xa5,128);
    memset(out+guard_span,0xa5,128);
#ifdef M5_DML_CHAIN
    uint8_t *input_guard = (uint8_t *)d->input;
    memset(input_guard-128,0xa5,128);
    memset(input_guard+guard_span,0xa5,128);
#endif
    publish(d->control+job,d->id);
    if (++d->serial == 0) ++d->serial;
    publish(d->control+sent,d->serial);
    const struct timespec pause = {0,75000};
    struct timespec start, now;
#ifdef M5_DML_CHAIN
    const int64_t limit_ns = 400000000;
#else
    const int64_t limit_ns = 250000000;
#endif
    if (clock_gettime(CLOCK_MONOTONIC,&start)) return M5_FAILED;
    while (load(d->control+received) != d->serial) {
        if (!live(d)) return M5_CANCELLED;
        nanosleep(&pause,NULL);
        if (clock_gettime(CLOCK_MONOTONIC,&now) ||
            (now.tv_sec-start.tv_sec)*1000000000LL+now.tv_nsec-start.tv_nsec > limit_ns)
            return M5_FAILED;
    }
    if (!live(d)) return M5_CANCELLED;
    if (load(d->control+error)) return M5_FAILED;
    for (unsigned i=0; i<128; ++i)
        if ((out-128)[i] != 0xa5 || (out+guard_span)[i] != 0xa5) return M5_FAILED;
#ifdef M5_DML_CHAIN
    for (unsigned i=0; i<128; ++i)
        if ((input_guard-128)[i] != 0xa5 || (input_guard+guard_span)[i] != 0xa5) return M5_FAILED;
#endif
    return M5_COMPLETE;
}

#ifndef M5_DML_SPATIAL
static unsigned location(unsigned p,unsigned c,unsigned groups)
{
    return (p/15*groups+c/32)*704 + p%15*32+c%32;
}

/* Learn one shared accumulator shift from mixed signed vectors. The stage's
 * parameter block is zero. The worker adds the trained bias after readback. */
static enum m5_result qualify(struct m5_dml_device *d,unsigned index)
{
    const struct m5_dml_layer *layer = &dml_layers[index];
    int64_t dots[32][16] = {{0}};
    unsigned rng = 147;
    memset(d->input,0,input_bytes);
    memset(d->output,0xa5,output_bytes);
    for (unsigned p=1; p<32; ++p) {
        for (unsigned c=0; c<layer->inputs; ++c) {
            rng = rng*1664525u+1013904223u;
            int sample = (int)(rng>>21)-1024;
            d->input[location(p,c,16)] = sample;
            for (unsigned o=0; o<layer->outputs; ++o)
                dots[p][o] += (int64_t)sample*layer->bank[(c/16)*512+16*o+c%16];
        }
    }
    enum m5_result result = submit(d);
    if (result != M5_COMPLETE) return result;
    int matched = -1;
    for (unsigned q=0; q<=27; ++q) {
        int ok = 1, span = 0;
        for (unsigned p=0; p<32 && ok; ++p) {
            for (unsigned o=0; o<layer->outputs; ++o) {
                long expected = lrint(ldexp((double)dots[p][o],-(int)q));
                int actual = d->output[location(p,o,10)];
                if (expected < -32768 || expected > 32767 || labs(expected-actual) > 1) {
                    ok = 0;
                    break;
                }
                if (abs(actual) > span) span = abs(actual);
            }
        }
        if (ok && span >= 32) {
            if (matched >= 0) return M5_FAILED;
            matched = q;
        }
    }
    if (matched < 0) return M5_FAILED;
    d->shifts[index] = matched;
    return M5_COMPLETE;
}

enum m5_result m5_dml_project(void *context,unsigned index,unsigned count,
                             const int16_t *input,int16_t *output)
{
    struct m5_dml_device *d = context;
    if (index >= 8 || count == 0 || count > 225) return M5_FAILED;
    if (!live(d)) return M5_CANCELLED;
    const struct m5_dml_layer *layer = &dml_layers[index];
    if (d->layer != index) {
        /* Clear all unused lanes and banks at the start of each edit. */
        if (d->layer == UINT_MAX)
            memset(d->weights,0,weight_bytes);
        else
            memset(d->weights,0,dml_layers[d->layer].bank_bytes);
        memcpy(d->weights,layer->bank,layer->bank_bytes);
        d->layer = index;
    }
    if (d->shifts[index] < 0) {
        enum m5_result status = qualify(d,index);
        if (status != M5_COMPLETE) return status;
    }
    memcpy(d->input,input,input_bytes);
    enum m5_result status = submit(d);
    if (status != M5_COMPLETE) return status;
    double unit = ldexp(1.0,d->shifts[index]);
    for (unsigned p=0; p<count; ++p) {
        for (unsigned o=0; o<layer->outputs; ++o) {
            unsigned at = location(p,o,10);
            int value = d->output[at];
            if (value == INT16_MIN || value == INT16_MAX) return M5_FAILED;
            double projected = ldexp(value*unit+layer->bias[o],-layer->shift);
            output[at] = projected <= INT16_MIN ? INT16_MIN :
                         projected >= INT16_MAX ? INT16_MAX : (int16_t)lrint(projected);
        }
    }
    return M5_COMPLETE;
}
#else
void sr_graph(const float *, const float *, float *, float *);

#if !defined(M5_DML_CHAIN) && !defined(M5_DML_EXPERIMENT)
static unsigned sample_at(unsigned y,unsigned x,unsigned c)
{
    return y * pitch + x * 32 + c;
}

static void select_layer(struct m5_dml_device *d,unsigned index)
{
    if (d->layer == index) return;
    const struct m5_dml_layer *layer = &dml_layers[index];
    if (d->layer == UINT_MAX) memset(d->weights,0,weight_bytes);
    /* Nine banks, one per spatial tap, each with 32 output lanes and 16
     * input lanes. This is a candidate ordering for a physical 3x3 stage. */
    memcpy(d->weights,layer->bank,layer->bank_bytes);
    d->layer = index;
}

static void capture_spatial(struct m5_dml_device *d,unsigned layer,enum m5_result status,
                            unsigned count,const uint32_t (*points)[2],const int64_t (*dots)[16])
{
    if (!d->capture_path || !*d->capture_path) return;
    char temporary[512];
    int length = snprintf(temporary,sizeof temporary,"%s.part",d->capture_path);
    if (length < 0 || (size_t)length >= sizeof temporary) return;
    FILE *file = fopen(temporary,"wb");
    if (!file) return;
    uint32_t ack = load(d->control+received);
    unsigned bytes = status != M5_CANCELLED && ack == d->serial && !load(d->control+error)
        ? output_bytes+256 : 0;
    const uint32_t header[] = {0x3153354d,d->id,d->serial,ack,load(d->control+irq_status),
        load(d->control+error),(uint32_t)status,layer,side,rows,pitch,16,count,bytes};
    int ok = fwrite(header,sizeof header,1,file) == 1
        && fwrite(points,sizeof *points,count,file) == count
        && fwrite(dots,sizeof *dots,count,file) == count
        && (!bytes || fwrite((uint8_t *)d->output-128,1,bytes,file) == bytes);
    if (fclose(file)) ok = 0;
    if (ok && !rename(temporary,d->capture_path))
        d->capture_path = NULL;
    else
        remove(temporary);
}

static enum m5_result qualify_spatial(struct m5_dml_device *d,unsigned index,int *mismatch)
{
    const struct m5_dml_layer *layer = &dml_layers[index];
    static const uint32_t probes[][2] = {{0,0},{0,127},{23,0},{23,127},
        {1,1},{3,17},{5,32},{8,47},{10,64},{12,79},{16,95},{21,111}};
    int64_t dots[sizeof probes/sizeof *probes][16] = {{0}};
    unsigned rng = 147;
    memset(d->input,0,input_bytes);
    memset(d->output,0xa5,output_bytes);
    for (unsigned y=0; y<rows; ++y)
        for (unsigned x=0; x<side; ++x)
            for (unsigned c=0; c<16; ++c) {
                rng = rng*1664525u+1013904223u;
                d->input[sample_at(y,x,c)] = (int)(rng>>21)-1024;
            }
    for (unsigned p=0; p<sizeof probes/sizeof *probes; ++p)
        for (unsigned ky=0; ky<3; ++ky)
            for (unsigned kx=0; kx<3; ++kx) {
                unsigned y = probes[p][0]+ky-1, x = probes[p][1]+kx-1;
                if (y >= rows || x >= side) continue;
                const int16_t *tap = layer->bank + (ky*3+kx)*512;
                for (unsigned o=0; o<16; ++o)
                    for (unsigned c=0; c<16; ++c)
                        dots[p][o] += (int64_t)d->input[sample_at(y,x,c)] * tap[o*16+c];
            }
    enum m5_result status = submit(d);
    if (index == 2)
        capture_spatial(d,index,status,sizeof probes/sizeof *probes,probes,dots);
    if (status != M5_COMPLETE) return status;
    int matched = -1;
    for (int shift=0; shift<=27; ++shift) {
        int ok = 1, span = 0;
        for (unsigned p=0; p<sizeof probes/sizeof *probes && ok; ++p)
            for (unsigned o=0; o<16; ++o) {
                long expected = lrint(ldexp((double)dots[p][o],-shift));
                int actual = d->output[sample_at(probes[p][0],probes[p][1],o)];
                if (expected <= INT16_MIN || expected >= INT16_MAX || labs(expected-actual) > 1) {
                    ok = 0;
                    break;
                }
                if (abs(actual) > span) span = abs(actual);
            }
        if (ok && span >= 32) {
            if (matched >= 0) {
                matched = -1;
                break;
            }
            matched = shift;
        }
    }
    if (matched < 0) {
        *mismatch = 1;
        return M5_FAILED;
    }
    d->shifts[index] = matched;
    return M5_COMPLETE;
}

static enum m5_result spatial_layer(struct m5_dml_device *d,unsigned index,
                                    const float *source,float *dest)
{
    const struct m5_dml_layer *layer = &dml_layers[index];
    select_layer(d,index);
    float unit = ldexpf(1.0f,d->shifts[index]-(int)layer->shift-10);
    float bias_scale = ldexpf(1.0f,-(int)layer->shift-10);
    float bias[16];
    for (unsigned c=0; c<16; ++c) bias[c] = layer->bias[c]*bias_scale;
    for (unsigned first=0; first<side;) {
        if (!live(d)) return M5_CANCELLED;
        unsigned top = first ? first-1 : 0;
        if (top > side-rows) top = side-rows;
        unsigned end = top+rows == side ? side : top+rows-1;
        for (unsigned y=0; y<rows; ++y)
            for (unsigned x=0; x<side; ++x)
                for (unsigned c=0; c<16; ++c) {
                    float v = source[c*pixels+(top+y)*side+x]*1024.0f;
                    if (!(v >= INT16_MIN && v <= INT16_MAX)) return M5_FAILED;
                    d->input[sample_at(y,x,c)] = (int16_t)lrintf(v);
                }
        for (unsigned i=0; i<rows*pitch; ++i) d->output[i] = INT16_MIN;
        enum m5_result status = submit(d);
        if (status != M5_COMPLETE) return status;
        for (unsigned y=first; y<end; ++y)
            for (unsigned x=0; x<side; ++x)
                for (unsigned c=0; c<16; ++c) {
                    int raw = d->output[sample_at(y-top,x,c)];
                    if (raw == INT16_MIN || raw == INT16_MAX) return M5_FAILED;
                    float v = raw*unit + bias[c];
                    dest[c*pixels+y*side+x] = v > 0 ? v : 0;
                }
        first = end;
    }
    return M5_COMPLETE;
}

#endif
static enum m5_result release_spatial(struct m5_dml_device *d)
{
    publish(d->control+release_command,1);
    enum m5_result status = submit(d);
    publish(d->control+release_command,0);
    return status;
}

static uint64_t spatial_clock_us(void)
{
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC,&now)) return 0;
    return (uint64_t)now.tv_sec*1000000 + now.tv_nsec/1000;
}

#ifdef M5_DML_CHAIN
#include "m5_dml_chain.h"
#endif
#ifdef M5_DML_EXPERIMENT
#include "m5_dml_experiment.h"
#endif

enum m5_result m5_dml_spatial_tile(void *context,const float *input,float *output)
{
    struct m5_dml_device *d = context;
    const float *w = d->model;
#ifdef M5_DML_EXPERIMENT
    if (!d->fallback) {
        enum m5_result status = run_experiment(d);
        if (status != M5_COMPLETE) return status;
        status = release_spatial(d);
        if (status != M5_COMPLETE) return status;
        d->fallback = 11;
    }
    sr_graph(input,w,output,d->workspace);
    return live(d) ? M5_COMPLETE : M5_CANCELLED;
#else
    if (!d->tiles && !d->fallback) {
#ifdef M5_DML_CHAIN
        enum m5_result status = qualify_chain(d);
        if (status != M5_COMPLETE) return status;
        if (d->fallback) {
            status = release_spatial(d);
            if (status != M5_COMPLETE) return status;
        }
#else
        for (unsigned i=2; i<7; ++i) {
            select_layer(d,i);
            int mismatch = 0;
            enum m5_result status = qualify_spatial(d,i,&mismatch);
            if (status != M5_COMPLETE) {
                if (!mismatch) return status;
                /* The release is acknowledged only after the MN service has
                 * completed or reset its pending transfer. */
                status = release_spatial(d);
                if (status != M5_COMPLETE) return status;
                d->fallback = (int)i - 1;
                break;
            }
        }
#endif
    }
    if (!live(d)) return M5_CANCELLED;
    if (d->fallback) {
        sr_graph(input,w,output,d->workspace);
        return live(d) ? M5_COMPLETE : M5_CANCELLED;
    }
    uint64_t start = d->tiles ? 0 : spatial_clock_us();
    float *stem=d->workspace, *a=stem+plane, *b=a+plane, *skip=b+plane, *pad=skip+12*pixels;
    conv(input,w+64,w+48,stem,pad,side,side,3,16,5,1);
    for (unsigned i=0; i<plane; ++i) if (stem[i] < 0) stem[i]=0;
    const float *src = stem;
    float *dst = a;
#ifdef M5_DML_CHAIN
    enum m5_result body_status = chain_body(d,stem,a,b);
    if (body_status != M5_COMPLETE) return body_status;
    src = a;
    dst = b;
#else
    for (unsigned i=2; i<7; ++i) {
        enum m5_result status = spatial_layer(d,i,src,dst);
        if (status != M5_COMPLETE) return status;
        src = dst;
        dst = dst == a ? b : a;
    }
#endif
    for (unsigned i=0; i<plane; ++i) dst[i] = src[i]+stem[i];
    conv(input,w+12,w,skip,pad,side,side,3,12,1,1);
    conv(dst,w+12876,w+12864,stem,pad,side,side,16,12,5,1);
    for (unsigned i=0; i<12*pixels; ++i) {
        unsigned c=i/pixels, y=i%pixels/side, x=i%side;
        output[((c/4*side+y)*2+c%4/2)*2*side+2*x+c%2] = stem[i]+skip[i];
    }
    if (!live(d)) return M5_CANCELLED;
    if (!d->tiles) {
        uint64_t ref_start = spatial_clock_us();
        sr_graph(input,w,d->reference,d->workspace);
        uint64_t end = spatial_clock_us();
        d->first_tile_us = start && ref_start >= start ? ref_start-start : 0;
        d->reference_us = ref_start && end >= ref_start ? end-ref_start : 0;
        for (unsigned i=0; i<12*pixels; ++i) {
            float predicted = fminf(1.0f,fmaxf(0.0f,output[i]));
            float expected = fminf(1.0f,fmaxf(0.0f,d->reference[i]));
            d->first_tile_error = fmaxf(d->first_tile_error,fabsf(predicted-expected));
        }
        if (d->first_tile_error > 3.0f/255.0f) {
            enum m5_result status = release_spatial(d);
            if (status != M5_COMPLETE) return status;
            d->fallback = 6;
            memcpy(output,d->reference,12*pixels*sizeof(float));
            return live(d) ? M5_COMPLETE : M5_CANCELLED;
        }
#ifdef M5_DML_CHAIN
        if (d->reference_us && d->first_tile_us >= d->reference_us) {
            enum m5_result status = release_spatial(d);
            if (status != M5_COMPLETE) return status;
            d->fallback = 9;
            memcpy(output,d->reference,12*pixels*sizeof(float));
            return live(d) ? M5_COMPLETE : M5_CANCELLED;
        }
#endif
    }
    ++d->tiles;
    return live(d) ? M5_COMPLETE : M5_CANCELLED;
#endif
}
#endif
