#include "m5_matrix.h"
#include <math.h>
#include <stdlib.h>
#include <string.h>

enum { side = M5_TILE_SIDE, pixels = side*side, block = 225, group_words = 704, activation_scale = 1024 };
struct m5_matrix_workspace {
    struct m5_matrix_device device;
    int16_t stem[16*pixels], skip[12*pixels], a[16*pixels], b[16*pixels];
    int16_t input[15*16*group_words], output[15*10*group_words];
};

struct m5_matrix_workspace *m5_matrix_open(struct m5_matrix_device device)
{
    if (!device.project) return NULL;
    struct m5_matrix_workspace *w = malloc(sizeof *w);
    if (w) w->device = device;
    return w;
}

void m5_matrix_close(struct m5_matrix_workspace *w) { free(w); }

static unsigned location(unsigned p, unsigned channel, unsigned groups)
{
    return (p/15*groups+channel/32)*group_words + p%15*32 + channel%32;
}

static enum m5_result layer(struct m5_matrix_workspace *w, unsigned index,
                            const int16_t *src, int16_t *dst)
{
    static const unsigned kernels[] = {1,5,3,3,3,3,3,5};
    unsigned k = kernels[index], inputs = index < 2 ? 3 : 16;
    unsigned outputs = index == 0 || index == 7 ? 12 : 16;
    for (unsigned first = 0; first < pixels; first += block) {
        unsigned n = pixels-first < block ? pixels-first : block;
        memset(w->input, 0, sizeof w->input);
        for (unsigned p = 0; p < n; ++p) {
            int x = (first+p)%side, y = (first+p)/side;
            for (unsigned c = 0; c < inputs; ++c)
                for (unsigned ky = 0; ky < k; ++ky)
                    for (unsigned kx = 0; kx < k; ++kx) {
                        int xx = x+(int)kx-(int)(k/2), yy = y+(int)ky-(int)(k/2);
                        if ((unsigned)xx < side && (unsigned)yy < side) {
                            unsigned ch = (c*k+ky)*k+kx;
                            w->input[location(p,ch,16)] = src[(c*side+yy)*side+xx];
                        }
                    }
        }
        enum m5_result status = w->device.project(w->device.context,index,n,w->input,w->output);
        if (status != M5_COMPLETE) return status == M5_CANCELLED ? status : M5_FAILED;
        for (unsigned c = 0; c < outputs; ++c)
            for (unsigned p = 0; p < n; ++p) {
                int16_t v = w->output[location(p,c,10)];
                dst[c*pixels+first+p] = (index > 0 && index < 7 && v < 0) ? 0 : v;
            }
    }
    return M5_COMPLETE;
}

static int16_t add_saturated(int16_t a, int16_t b)
{
    int sum = (int)a + b;
    return sum > INT16_MAX ? INT16_MAX : sum < INT16_MIN ? INT16_MIN : (int16_t)sum;
}

enum m5_result m5_matrix_tile(void *context, const float *input, float *output)
{
    struct m5_matrix_workspace *w = context;
    if (!w || !input || !output) return M5_FAILED;
    for (unsigned i = 0; i < 3*pixels; ++i) {
        if (!(input[i] >= 0 && input[i] <= 1)) return M5_FAILED;
        w->a[i] = (int16_t)lrintf(input[i]*activation_scale);
    }
    enum m5_result status = layer(w,0,w->a,w->skip);
    if (status != M5_COMPLETE) return status;
    status = layer(w,1,w->a,w->stem);
    if (status != M5_COMPLETE) return status;
    const int16_t *src = w->stem;
    int16_t *dst = w->a;
    for (unsigned index = 2; index <= 6; ++index) {
        status = layer(w,index,src,dst);
        if (status != M5_COMPLETE) return status;
        src = dst;
        dst = dst == w->a ? w->b : w->a;
    }
    for (unsigned i = 0; i < 16*pixels; ++i) w->a[i] = add_saturated(src[i],w->stem[i]);
    status = layer(w,7,w->a,w->b);
    if (status != M5_COMPLETE) return status;
    for (unsigned c = 0; c < 12; ++c)
        for (unsigned i = 0; i < pixels; ++i) {
            unsigned y = i/side*2 + (c%4)/2, x = i%side*2 + c%2;
            output[(c/4*side*2+y)*side*2+x] = add_saturated(w->b[c*pixels+i],w->skip[c*pixels+i])/(float)activation_scale;
        }
    return M5_COMPLETE;
}
