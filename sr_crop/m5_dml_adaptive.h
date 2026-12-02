/* Compare trained output with independently generated hashes before using DML
 * for an edit. A fixed native table limits all possible DMA configurations. */
enum { adaptive_mode=13, adaptive_phase=15, adaptive_render=8 };
enum { later_weights=1, later_biases=2 };
enum { layout_count=sizeof chain_layouts/sizeof *chain_layouts };

struct chain_trial {
    int bias_shift;
    uint32_t clean,weights,biases,both,stage2,stage3,stage4,stage5;
};

static void select_chain_layout(struct m5_dml_device *d,unsigned index)
{
    const struct chain_layout *layout=chain_layouts+index;
    uint8_t *shared=(uint8_t *)d->control;
    // Each attempt sees a zeroed DMA workspace, including the unused gaps.
    // Leave the mailbox and native descriptor table outside these writes.
    memset(shared+0x1000,0,chain_dma_bytes-0x1000);
    memset(d->output_window,0,chain_table_offset);
    d->layout=index;
    d->adaptive_bytes=layout->rows*chain_pitch*sizeof(int16_t);
    d->input=(int16_t *)(shared+layout->map_a);
    d->output=(int16_t *)(shared+layout->map_b);
    d->weights=(int16_t *)(shared+layout->bank);
    publish(d->control+adaptive_mode,index);
}

static void load_chain_banks(struct m5_dml_device *d,unsigned groups)
{
    const struct chain_layout *layout=chain_layouts+d->layout;
    const size_t bank_bytes=sizeof chain_weights/5;
    for (unsigned i=0; i<5; ++i) {
        uint8_t *bank=(uint8_t *)d->weights+i*layout->bank_stride;
        int16_t *params=(int16_t *)((uint8_t *)d->parameters+i*layout->bias_stride);
        if (!i || (groups&later_weights))
            memcpy(bank,(const uint8_t *)chain_weights+i*bank_bytes,bank_bytes);
        else
            memset(bank,0,bank_bytes);
        memset(params,0,chain_param_stride);
        if (!i || (groups&later_biases))
            for (unsigned c=0; c<16; ++c)
                params[c]=(int16_t)(chain_bias[i*16+c]*(1 << d->bias_shift));
    }
}

static enum m5_result measure_chain(struct m5_dml_device *d,unsigned phase,unsigned count)
{
    chain_seed(d);
    memset(d->output,0xa5,d->adaptive_bytes);
    publish(d->control+adaptive_phase,phase);
    return chain_submit(d,count);
}

static void capture_adaptive(const struct m5_dml_device *d,const struct chain_trial *tests,
                             unsigned attempted,enum m5_result status)
{
    if (!d->capture_path) return;
    char temporary[512];
    int len=snprintf(temporary,sizeof temporary,"%s.part",d->capture_path);
    if (len<0 || (size_t)len>=sizeof temporary) return;
    FILE *file=fopen(temporary,"w");
    if (!file) return;
    fprintf(file,"M5ADAPT1 job=%u selected=%d status=%d irq=%#x submissions=%u\n",
            d->id,d->fallback ? -1 : (int)d->layout,status,load(d->control+irq_status),d->submissions);
    for (unsigned i=0; i<attempted; ++i) {
        const struct chain_layout *l=chain_layouts+i;
        const struct chain_trial *t=tests+i;
        fprintf(file,"layout=%s bias_shift=%d first_expected=%08x clean=%08x "
                "weights_only=%08x biases_only=%08x both=%08x stage2=%08x stage3=%08x "
                "stage4=%08x stage5=%08x expected2=%08x expected3=%08x expected4=%08x expected5=%08x\n",
                l->name,t->bias_shift,l->golden[0],t->clean,t->weights,t->biases,t->both,
                t->stage2,t->stage3,t->stage4,t->stage5,l->golden[1],l->golden[2],l->golden[3],l->golden[4]);
    }
    fputs("END M5ADAPT1\n",file);
    int ok=!ferror(file);
    if (fclose(file)) ok=0;
    if (!ok || rename(temporary,d->capture_path)) remove(temporary);
}

static enum m5_result qualify_chain(struct m5_dml_device *d)
{
#ifdef M5_RELEASE_LAYOUT
    _Static_assert(M5_RELEASE_LAYOUT >= 0 && M5_RELEASE_LAYOUT < layout_count,
                   "Invalid release descriptor");
    const unsigned first = M5_RELEASE_LAYOUT, end = first + 1;
#else
    const unsigned first = 0, end = layout_count;
#endif
    struct chain_trial tests[layout_count]={0};
    enum m5_result status=M5_COMPLETE;
    unsigned attempted=0;
    d->fallback=12;
    for (unsigned i=first; i<end; ++i) {
        struct chain_trial *t=&tests[i];
        const struct chain_layout *l=&chain_layouts[i];
        ++attempted;
        select_chain_layout(d,i);
        publish(d->control+adaptive_phase,0);
        status=qualify_bias(d);
        t->bias_shift=d->bias_shift;
        if (status!=M5_COMPLETE) break;
        if (d->bias_shift<0) continue;
        int fits=1;
        for (unsigned k=0; k<5*16; ++k) {
            int32_t value=chain_bias[k]*(1 << d->bias_shift);
            if (value<INT16_MIN || value>INT16_MAX) fits=0;
        }
        if (!fits) continue;
#ifndef M5_RELEASE_LAYOUT
        load_chain_banks(d,0);
        status=measure_chain(d,1,1);
        if (status!=M5_COMPLETE) break;
        t->clean=chain_hash(d->output,l->rows);
        if (t->clean!=l->golden[0]) continue;
        if (i==0) {
            load_chain_banks(d,later_weights);
            status=measure_chain(d,2,1);
            if (status!=M5_COMPLETE) break;
            t->weights=chain_hash(d->output,l->rows);
            load_chain_banks(d,later_biases);
            status=measure_chain(d,3,1);
            if (status!=M5_COMPLETE) break;
            t->biases=chain_hash(d->output,l->rows);
        }
#endif
        load_chain_banks(d,later_weights|later_biases);
        status=measure_chain(d,4,1);
        if (status!=M5_COMPLETE) break;
        t->both=chain_hash(d->output,l->rows);
        if (t->both!=l->golden[0]) continue;
        status=measure_chain(d,5,2);
        if (status!=M5_COMPLETE) break;
        t->stage2=chain_hash(d->input,l->rows);
        if (t->stage2!=l->golden[1]) continue;
        status=measure_chain(d,6,3);
        if (status!=M5_COMPLETE) break;
        t->stage3=chain_hash(d->output,l->rows);
        if (t->stage3!=l->golden[2]) continue;
        status=measure_chain(d,7,5);
        if (status!=M5_COMPLETE) break;
        t->stage4=chain_hash(d->input,l->rows);
        t->stage5=chain_hash(d->output,l->rows);
        if (t->stage4!=l->golden[3] || t->stage5!=l->golden[4]) continue;
        d->fallback=0;
        for (unsigned k=2; k<7; ++k) d->shifts[k]=15;
        publish(d->control+adaptive_phase,adaptive_render);
        break;
    }
#ifndef M5_RELEASE_LAYOUT
    capture_adaptive(d,tests,attempted,status);
#else
    (void)attempted;
#endif
    return status;
}
