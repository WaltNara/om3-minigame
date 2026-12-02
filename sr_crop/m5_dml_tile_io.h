/* Transpose in normal RAM and use the existing bulk-copy path for device
 * buffers. The DML map is 32 words per pixel with 16 active lanes. */
#if defined(__ARM_NEON) && !defined(SR_SCALAR)
static void transpose_lanes(float32x4_t values[4])
{
    float32x4x2_t lo=vtrnq_f32(values[0],values[1]);
    float32x4x2_t hi=vtrnq_f32(values[2],values[3]);
    values[0]=vcombine_f32(vget_low_f32(lo.val[0]),vget_low_f32(hi.val[0]));
    values[1]=vcombine_f32(vget_low_f32(lo.val[1]),vget_low_f32(hi.val[1]));
    values[2]=vcombine_f32(vget_high_f32(lo.val[0]),vget_high_f32(hi.val[0]));
    values[3]=vcombine_f32(vget_high_f32(lo.val[1]),vget_high_f32(hi.val[1]));
}
#endif

static void pack_chain_tile(const float *stem,int16_t *packed)
{
    memset(packed,0,side*chain_pitch*sizeof *packed);
#if defined(__ARM_NEON) && !defined(SR_SCALAR)
    for (unsigned c=0; c<16; c+=4) {
        for (unsigned y=0; y<side; ++y) {
            for (unsigned x=0; x<side; x+=4) {
                const float *pixel=stem+c*pixels+y*side+x;
                float32x4_t values[4];
                for (unsigned lane=0; lane<4; ++lane)
                    values[lane]=vaddq_f32(vmulq_n_f32(vld1q_f32(pixel+lane*pixels),
                                                       chain_input_scale[c+lane]),vdupq_n_f32(0.5f));
                transpose_lanes(values);
                for (unsigned pixel_index=0; pixel_index<4; ++pixel_index)
                    vst1_s16(packed+chain_at(y,x+pixel_index)+c,
                             vqmovn_s32(vcvtq_s32_f32(values[pixel_index])));
            }
        }
    }
#else
    for (unsigned y=0; y<side; ++y)
        for (unsigned x=0; x<side; ++x)
            for (unsigned c=0; c<16; ++c)
                packed[chain_at(y,x)+c]=(int16_t)(stem[c*pixels+y*side+x]*chain_input_scale[c]+0.5f);
#endif
}

static int unpack_chain_rows(const int16_t *packed,float *dest,unsigned first,unsigned count,
                             const float inverse[16])
{
#if defined(__ARM_NEON) && !defined(SR_SCALAR)
    uint16x4_t invalid=vdup_n_u16(0);
    for (unsigned c=0; c<16; c+=4) {
        for (unsigned y=0; y<count; ++y) {
            for (unsigned x=0; x<side; x+=4) {
                float32x4_t values[4];
                for (unsigned pixel_index=0; pixel_index<4; ++pixel_index) {
                    int16x4_t v=vld1_s16(packed+chain_at(y,x+pixel_index)+c);
                    // A negative value also compares above INT16_MAX as unsigned.
                    invalid=vorr_u16(invalid,vcge_u16(vreinterpret_u16_s16(v),vdup_n_u16(INT16_MAX)));
                    values[pixel_index]=vcvtq_f32_s32(vmovl_s16(v));
                }
                transpose_lanes(values);
                float *pixel=dest+c*pixels+(first+y)*side+x;
                for (unsigned lane=0; lane<4; ++lane)
                    vst1q_f32(pixel+lane*pixels,vmulq_n_f32(values[lane],inverse[c+lane]));
            }
        }
    }
    return vget_lane_u64(vreinterpret_u64_u16(invalid),0)==0;
#else
    for (unsigned y=0; y<count; ++y)
        for (unsigned x=0; x<side; ++x)
            for (unsigned c=0; c<16; ++c) {
                int16_t v=packed[chain_at(y,x)+c];
                if (v<0 || v==INT16_MAX) return 0;
                dest[c*pixels+(first+y)*side+x]=v*inverse[c];
            }
    return 1;
#endif
}
