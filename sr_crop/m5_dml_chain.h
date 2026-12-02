/* Private implementation for the five-stage playback worker. The two
 * guarded feature maps alternate as input/output inside one DML request. */
static unsigned chain_at(unsigned y, unsigned x)
{
    return y * chain_pitch + x * 32;
}

static unsigned chain_rows_for(const struct m5_dml_device *d)
{
#ifdef M5_ADAPTIVE_CHAIN
    return chain_layouts[d->layout].rows;
#else
    (void)d;
    return chain_rows;
#endif
}

static uint32_t chain_hash(const int16_t *map,unsigned height)
{
    uint32_t hash = 2166136261u;
    for (unsigned y=0; y<height; ++y)
        for (unsigned x=0; x<chain_width; ++x)
            for (unsigned c=0; c<16; ++c)
                hash = (hash ^ (uint16_t)map[chain_at(y,x)+c])*16777619u;
    return hash;
}

static void chain_seed(struct m5_dml_device *d)
{
    unsigned rng = 147;
    unsigned height=chain_rows_for(d);
    memset(d->input,0,height*chain_pitch*sizeof(int16_t));
    for (unsigned y=0; y<height; ++y)
        for (unsigned x=0; x<chain_width; ++x)
            for (unsigned c=0; c<16; ++c) {
                rng = rng*1664525u+1013904223u;
                d->input[chain_at(y,x)+c] = (int)(rng>>21)-1024;
            }
}

static void chain_observe(struct m5_dml_device *d,unsigned index,const int16_t *map)
{
    unsigned height=chain_rows_for(d);
    const unsigned coordinates[][2] = {{0,0},{height/2,chain_width/2},{height-1,chain_width-1}};
    d->observed[index] = chain_hash(map,height);
    for (unsigned p=0; p<3; ++p)
        memcpy(d->samples[index][p],map+chain_at(coordinates[p][0],coordinates[p][1]),16*sizeof(int16_t));
}

static enum m5_result chain_submit(struct m5_dml_device *d, unsigned count)
{
    publish(d->control+12,count);
    return submit(d);
}

static void capture_chain(struct m5_dml_device *d)
{
    if (!d->capture_path) return;
    char path[512];
    int length = snprintf(path,sizeof path,"%s.part",d->capture_path);
    if (length < 0 || (size_t)length >= sizeof path) return;
    FILE *file = fopen(path,"w");
    if (!file) return;
    fprintf(file,"M5CHAIN3 job=%u serial=%u irq=%#x fallback=%d written=%u bias_shift=%d\nbias_probe",
            d->id,d->serial,load(d->control+irq_status),d->fallback,d->probe_written,d->bias_shift);
    for (unsigned i=0; i<16; ++i) fprintf(file," %d",d->bias_probe[i]);
    fputc('\n',file);
    for (unsigned p=0; p<2; ++p) {
        fprintf(file,"dot_probe dot=%d",p==0 ? 64 : -64);
        for (unsigned c=0; c<16; ++c) fprintf(file," %d",d->signed_probe[p][c]);
        fputc('\n',file);
    }
    for (unsigned i=0; i<5; ++i)
        fprintf(file,"stage=%u expected=%08x observed=%08x\n",i+1,chain_golden[i],d->observed[i]);
    fprintf(file,"single_before_chain=%08x\n",d->single_before_chain);
    for (unsigned i=0; i<5; ++i) {
        if (!d->observed[i]) continue;
        for (unsigned p=0; p<3; ++p) {
            fprintf(file,"samples stage=%u point=%u",i+1,p);
            for (unsigned c=0; c<16; ++c) fprintf(file," %d",d->samples[i][p][c]);
            fputc('\n',file);
        }
    }
    fputs("END M5CHAIN3\n",file);
    int ok = !ferror(file);
    if (fclose(file)) ok = 0;
    if (!ok || rename(path,d->capture_path)) remove(path);
}

static enum m5_result qualify_bias(struct m5_dml_device *d)
{
    int16_t *params = d->parameters;
    unsigned height=chain_rows_for(d), bytes=height*chain_pitch*sizeof(int16_t);
    d->bias_shift=-1;
    memset(d->weights,0,sizeof chain_weights/5);
    memset(d->input,0,bytes);
    memset(d->output,0xa5,bytes);
    // The centre tap exercises signed bias. A trained 3x3 preflight below
    // qualifies all tap directions with nonuniform signed input.
    for (unsigned c=0; c<16; ++c) {
        int magnitude = c%8 ? (int)((8+c%8)*64) : 32;
        params[c] = c<8 ? magnitude : -magnitude;
        d->weights[4*32*16+c*16+c] = 16384;
        for (unsigned y=0; y<height; ++y) {
            for (unsigned x=chain_width/3; x<2*chain_width/3; ++x) d->input[chain_at(y,x)+c] = 128;
            for (unsigned x=2*chain_width/3; x<chain_width; ++x) d->input[chain_at(y,x)+c] = -128;
        }
    }
    enum m5_result status = chain_submit(d,1);
    if (status != M5_COMPLETE) return status;
    memcpy(d->bias_probe,d->output+chain_at(height/2,0),sizeof d->bias_probe);
    memcpy(d->signed_probe[0],d->output+chain_at(height/2,chain_width/3),sizeof d->signed_probe[0]);
    memcpy(d->signed_probe[1],d->output+chain_at(height/2,2*chain_width/3),sizeof d->signed_probe[1]);
    d->probe_written=0;
    unsigned inconsistent=0;
    for (unsigned y=0; y<height; ++y)
        for (unsigned x=0; x<chain_width; ++x)
            for (unsigned c=0; c<16; ++c) {
                int value=d->output[chain_at(y,x)+c];
                d->probe_written+=value != (int16_t)0xa5a5;
                int expected=x<chain_width/3 ? d->bias_probe[c] : d->signed_probe[x>=2*chain_width/3][c];
                inconsistent+=value != expected;
            }
    for (int shift=0; shift<=5; ++shift) {
        int match = 1;
        for (unsigned c=0; c<16; ++c) {
            int bias = params[c] / (1 << shift);
            if (d->bias_probe[c] != (bias>0 ? bias : 0) ||
                d->signed_probe[0][c] != (bias+64>0 ? bias+64 : 0) ||
                d->signed_probe[1][c] != (bias-64>0 ? bias-64 : 0)) match=0;
        }
        if (match && !inconsistent) d->bias_shift = shift;
    }
    return M5_COMPLETE;
}

#ifndef M5_ADAPTIVE_CHAIN
static enum m5_result qualify_chain(struct m5_dml_device *d)
{
    int16_t *params=d->parameters;
    const size_t bank_bytes=sizeof chain_weights/5;
    const unsigned param_words=chain_param_stride/sizeof *params;
    memset(params,0,5*chain_param_stride);
    enum m5_result status=qualify_bias(d);
    if (status!=M5_COMPLETE) return status;
    d->fallback = 7;
    if (d->bias_shift >= 0) {
        for (unsigned i=0; i<5*16; ++i) {
            int64_t value = (int64_t)chain_bias[i] * (1LL << d->bias_shift);
            if (value < INT16_MIN || value > INT16_MAX) {
                capture_chain(d);
                return M5_COMPLETE;
            }
            params[(i/16)*param_words+i%16] = (int16_t)value;
        }
        for (unsigned i=0; i<5; ++i)
            memcpy((uint8_t *)d->weights+i*chain_bank_stride,
                   (const uint8_t *)chain_weights+i*bank_bytes,bank_bytes);
        for (unsigned i=2; i<7; ++i) d->shifts[i]=15;
        chain_seed(d);
        status = chain_submit(d,1);
        if (status != M5_COMPLETE) return status;
        chain_observe(d,0,d->output);
        d->single_before_chain = d->observed[0];
        if (d->single_before_chain != chain_golden[0]) {
            d->fallback = 10;
            capture_chain(d);
            return M5_COMPLETE;
        }
        d->fallback = 0;
        chain_seed(d);
        status = chain_submit(d,5);
        if (status != M5_COMPLETE) return status;
        chain_observe(d,3,d->input);
        chain_observe(d,4,d->output);
        if (d->observed[3] != chain_golden[3] || d->observed[4] != chain_golden[4]) {
            d->fallback = 8;
            // Localize a hardware mismatch in this same edit. Each prefix
            // starts from the same input even when DML overwrote map A.
            for (unsigned n=1; n<=3; ++n) {
                chain_seed(d);
                status = chain_submit(d,n);
                if (status != M5_COMPLETE) return status;
                chain_observe(d,n-1,n%2 ? d->output : d->input);
            }
        }
    }
    capture_chain(d);
    return M5_COMPLETE;
}
#else
#include "m5_dml_adaptive.h"
#endif

#include "m5_dml_tile_io.h"

static enum m5_result chain_body(struct m5_dml_device *d,const float *stem,float *dest,
                                 void *scratch)
{
    // The second body plane and skip workspace are unused until the
    // A53 output projection. Reuse them for one packed tile and readback.
    _Static_assert((side+chain_rows)*chain_pitch*sizeof(int16_t)
                   <= (16+12)*pixels*sizeof(float),"chain transfer scratch");
    int16_t *packed_tile=scratch;
    int16_t *packed_rows=packed_tile+side*chain_pitch;
    float inverse[16];
    unsigned height=chain_rows_for(d);
    for (unsigned c=0; c<16; ++c) inverse[c]=1.0f/chain_output_scale[c];
#ifndef M5_RELEASE_LAYOUT
    uint64_t start=spatial_clock_us();
#endif
    pack_chain_tile(stem,packed_tile);
#ifndef M5_RELEASE_LAYOUT
    uint64_t packed_at=spatial_clock_us();
    if (start && packed_at>=start) d->pack_us+=packed_at-start;
#endif
    for (unsigned first=0; first<side;) {
        if (!live(d)) return M5_CANCELLED;
        unsigned top=first<chain_halo ? 0 : first-chain_halo;
        if (top>side-height) top=side-height;
        unsigned end=top+height;
        if (end<side) end-=chain_halo;
#ifndef M5_RELEASE_LAYOUT
        start=spatial_clock_us();
#endif
        memcpy(d->input,packed_tile+top*chain_pitch,height*chain_pitch*sizeof(int16_t));
        for (unsigned y=first; y<end; ++y) d->output[chain_at(y-top,0)]=INT16_MIN;
#ifndef M5_RELEASE_LAYOUT
        uint64_t sent_at = spatial_clock_us();
#endif
        enum m5_result status = chain_submit(d,5);
        if (status != M5_COMPLETE) return status;
#ifndef M5_RELEASE_LAYOUT
        uint64_t done = spatial_clock_us();
#endif
        memcpy(packed_rows,d->output+(first-top)*chain_pitch,(end-first)*chain_pitch*sizeof(int16_t));
        if (!unpack_chain_rows(packed_rows,dest,first,end-first,inverse)) return M5_FAILED;
#ifndef M5_RELEASE_LAYOUT
        uint64_t finished = spatial_clock_us();
        if (start && start<=sent_at && sent_at<=done && done<=finished) {
            d->pack_us+=sent_at-start;
            d->wait_us+=done-sent_at;
            d->unpack_us+=finished-done;
        }
#endif
        first=end;
    }
    return M5_COMPLETE;
}
