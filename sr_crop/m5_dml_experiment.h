/* Controlled single-stage experiment. Each request starts with the same
 * seeded input. The playback image always comes from the A53 reference. */
static void *experiment_address(uint8_t *window,uint32_t *shared,uint32_t address)
{
    if (address>=UINT32_C(0xa0f98000))
        return (uint8_t *)shared+(address-UINT32_C(0xa0f98000));
    return window+(address-UINT32_C(0xa0a90000));
}

static enum m5_result run_experiment(struct m5_dml_device *d)
{
    enum { width=128, row_words=4352, count=sizeof experiment_cases/sizeof *experiment_cases };
    // Mapping base stays fixed even as the descriptor switches destinations.
    uint8_t *window=(uint8_t *)d->output-128;
    char path[512];
    if (!d->capture_path) return M5_FAILED;
    int len=snprintf(path,sizeof path,"%s.part",d->capture_path);
    if (len<0 || (size_t)len>=sizeof path) return M5_FAILED;
    FILE *file=fopen(path,"w");
    if (!file) return M5_FAILED;
    fputs("M5DMLAB1\n",file);
    enum m5_result status=M5_COMPLETE;
    for (unsigned i=0; i<=count; ++i) {
        const unsigned mode=i==count ? 0 : i;
        const struct experiment_case *e=&experiment_cases[mode];
        d->output=experiment_address(window,d->control,e->output);
        d->experiment_bytes=e->rows*row_words*sizeof(int16_t);
        int16_t *input=experiment_address(window,d->control,e->input);
        int16_t *bank=experiment_address(window,d->control,e->weights);
        int16_t *params=experiment_address(window,d->control,e->params);
        memset(input,0,mode==0 ? input_bytes : d->experiment_bytes);
        if (!e->keep_output) memset(d->output,0xa5,d->experiment_bytes);
        memset(params,0,128);
        memset(experiment_address(window,d->control,e->box),0,9*16);
        // The original worker cleared the entire bank window. Restore it
        // for the control even after newer cases wrote output into that area.
        if (mode==0) memset(bank,0,weight_bytes);
#ifdef EXPERIMENT_ALTERNATE
        if (e->preload) {
            for (unsigned k=0; k<4; ++k) {
                memcpy((uint8_t *)bank+(k+1)*experiment_bank_stride,
                       experiment_later_banks[k],sizeof experiment_original);
                uint8_t *later=(uint8_t *)params+(k+1)*experiment_bias_stride;
                memset(later,0,experiment_bias_stride);
                memcpy(later,experiment_later_bias[k],sizeof experiment_later_bias[k]);
            }
        }
#endif
        memcpy(bank,e->rescaled ? experiment_rescaled : experiment_original,sizeof experiment_original);
        if (e->bias) memcpy(params,experiment_bias,sizeof experiment_bias);
        uint32_t rng=147;
        for (unsigned y=0; y<e->rows; ++y)
            for (unsigned x=0; x<width; ++x)
                for (unsigned c=0; c<16; ++c) {
                    rng=rng*1664525u+1013904223u;
                    input[y*row_words+x*32+c]=(int)(rng>>21)-1024;
                }
        if (e->probe) {
            memset(bank,0,sizeof experiment_original);
            for (unsigned c=0; c<16; ++c) {
                int magnitude=c%8 ? (int)((8+c%8)*64) : 32;
                params[c]=c<8 ? magnitude : -magnitude;
                bank[4*32*16+c*16+c]=16384;
            }
            for (unsigned y=0; y<e->rows; ++y)
                for (unsigned x=0; x<width; ++x)
                    for (unsigned c=0; c<16; ++c)
                        input[y*row_words+x*32+c]=x<width/3 ? 0 : x<2*width/3 ? 128 : -128;
        }
        publish(d->control+12,mode);
        status=submit(d);
        uint32_t hash=2166136261u;
        unsigned written=0,bad_rows=0;
        int first_row=-1;
        if (status==M5_COMPLETE) {
            for (unsigned y=0; y<e->rows; ++y) {
                uint32_t row=2166136261u;
                for (unsigned x=0; x<width; ++x)
                    for (unsigned c=0; c<16; ++c) {
                        uint16_t v=(uint16_t)d->output[y*row_words+x*32+c];
                    written+=v!=0xa5a5;
                        hash=(hash^v)*16777619u;
                        row=(row^v)*16777619u;
                    }
                if (row!=e->row_hash[y]) {
                    if (first_row<0) first_row=(int)y;
                    ++bad_rows;
                }
            }
        }
        fprintf(file,"case=%s status=%d irq=%#x expected=%08x observed=%08x written=%u "
                "bad_rows=%u first_bad_row=%d samples=",
                i==count ? "repeat_control" : e->name,status,load(d->control+irq_status),
                e->hash,hash,written,bad_rows,first_row);
        if (status==M5_COMPLETE) {
            const int16_t *sample=d->output+(e->rows/2)*row_words+64*32;
            for (unsigned c=0; c<16; ++c) fprintf(file,"%s%d",c ? "," : "",sample[c]);
        }
        fputc('\n',file);
        if (status!=M5_COMPLETE) break;
    }
    d->output=(int16_t *)(window+128);
    d->experiment_bytes=output_bytes;
    fputs("END M5DMLAB1\n",file);
    int ok=!ferror(file);
    if (fclose(file)) ok=0;
    if (!ok || rename(path,d->capture_path)) {
        remove(path);
        return M5_FAILED;
    }
    return status;
}
