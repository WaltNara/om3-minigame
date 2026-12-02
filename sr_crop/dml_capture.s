/* E147 one-shot capture of stock DML request images. All shared data uses
 * the uncached DRAM alias. The driver retains control of the engine. */
.am33_2
.text
.global dml_capture_start,dml_capture_complete,dml_capture_save,dml_capture_data

.equ capture, dml_capture_data+0x40000000

.ifdef dense_readback
.global dml_readback_group0,dml_readback_group1,dml_readback_armed,dml_dense_data,dml_zero_weights
.equ armed, dml_readback_armed+0x40000000
.equ shadow, .Lshadow+0x40000000
.equ dense, dml_dense_data+0x40000000
.equ original_map,0x094e7b60
.equ dense_bytes,211200
.equ guard_bytes,128
.equ zero_weights, dml_zero_weights+0x40000000
.equ zero_weights_bytes,0x50080
.equ zero_mode,2
.equ fixed_input,4
.ifdef matrix_probe
.equ trained_mode,16
.else
.equ trained_mode,8
.endif
.equ replace_weights,zero_mode|trained_mode
.ifdef trained_probe
.global dml_trained_payload
.equ trained_payload,dml_trained_payload+0x40000000
.ifdef matrix_probe
.equ trained_bytes,9216
.equ matrix_plane,zero_weights+0x18000
.else
.equ trained_bytes,2304
.endif
.equ fixed_plane,zero_weights+0x5000
.else
.equ fixed_plane,zero_weights
.endif
.global dml_probe_status
.equ probe_status,dml_probe_status+0x40000000
.endif

dml_capture_start:
 call .Lcapture_request,[d2,d3,a2,a3],32
 /* Displaced stock instructions. */
 mov (36,a2),d0
 mov 0x08000000,d2
 jmp dml_start_continue

.Lcapture_request:
 mov a0,(4,sp)
 mov a1,(8,sp)
 mov d1,(12,sp)
 mov (capture+4),d0
 cmp 0,d0
 bne .Lcapture_return
.ifdef dense_readback
 mov (armed),d0
 cmp 0,d0
 beq .Lcapture_return
 mov (probe_status+20),d0
 inc d0
 mov d0,(probe_status+20)
 mov a2,(probe_status+28)
 mov 1,d0
 mov d0,(probe_status+24)
 cmp 0xa33a1d18,a2
 bne .Lcapture_return
 /* Only redirect the validated stock schedule. The native start has
  * already claimed its busy flag. */
 mov 2,d0
 mov d0,(probe_status+24)
 mov (4,a2),a0
 cmp 0,a0
 beq .Lcapture_return
.ifdef matrix_probe
 mov (416,a0),d0
 cmp 0x094e28e0,d0
 bne .Lcapture_return
 mov (420,a0),d0
 cmp 0x58,d0
 bne .Lcapture_return
 mov (424,a0),d0
 cmp 0x580,d0
 bne .Lcapture_return
.endif
 mov (444,a0),d0
 cmp original_map,d0
 bne .Lcapture_return
 mov (468,a0),d0
 cmp original_map,d0
 bne .Lcapture_return
 mov (676,a0),d0
 cmp original_map,d0
 bne .Lcapture_return
 mov (452,a0),d0
 cmp 0x370,d0
 bne .Lcapture_return
 mov (684,a0),d0
 cmp 0x370,d0
 bne .Lcapture_return
 mov (688,a0),d0
 cmp 0x0b64ef78,d0
 bne .Lcapture_return
 mov (692,a0),d0
 cmp 32,d0
 bne .Lcapture_return
 /* The controlled weight probe uses the same final-stage allocation
  * and its original parameter block. */
 mov 3,d0
 mov d0,(probe_status+24)
 mov (436,a0),d0
 cmp 0x0959be20,d0
 bne .Lcapture_return
 mov (440,a0),d0
 cmp 0x095a0f08,d0
 bne .Lcapture_return
 mov 4,d0
 mov d0,(probe_status+24)
 mov (8,a2),a0
 cmp 0,a0
 beq .Lcapture_return
 mov (788,a0),d0
 cmp 0x000f000f,d0
 bne .Lcapture_return
 mov (armed),d0
 btst fixed_input,d0
 beq .Lcopy_groups
 mov (a2),a0
 cmp 0,a0
 beq .Lcapture_return
 mov (4,a0),d0
 cmp 40,d0
 bne .Lcapture_return
 mov (16,a0),d0
 cmp 40,d0
 bne .Lcapture_return
 mov (48,a0),d0
 cmp 640,d0
 bne .Lcapture_return
 mov (52,a0),d0
 cmp 480,d0
 bne .Lcapture_return
.Lcopy_groups:
 clr d0
 mov d0,(probe_status+24)
.endif
 mov a2,a0
 mov capture+48,a1
 mov .Lgroup_sizes,a3
 mov 1,d3
 clr d2
.Lgroup:
 mov (a0),d0
 cmp 0,d0
 beq .Labsent
 or d3,d2
 mov d0,a2
 mov (a3),d1
.Lword:
 mov (a2),d0
 mov d0,(a1)
 inc4 a2
 inc4 a1
 sub 4,d1
 bne .Lword
 bra .Lnext
.Labsent:
 mov (a3),d1
 add d1,a1
.Lnext:
 inc4 a0
 inc4 a3
 asl d3
 cmp 256,d3
 bne .Lgroup
 mov d2,(capture+8)
.ifdef dense_readback
 /* Preserve stock descriptors. Only the stock writers receive our copies.
  * In fixed mode record the actual input pointers in the file as well. */
 mov (armed),d0
 btst fixed_input,d0
 beq .Lshadow_output
 mov fixed_plane,d0
 lsr 4,d0
 mov d0,(capture+48)
 mov d0,(capture+60)
.Lshadow_output:
 mov capture+568,a0
 mov shadow,a1
 mov 696,d1
.Lshadow_word:
 mov (a0),d0
 mov d0,(a1)
 inc4 a0
 inc4 a1
 sub 4,d1
 bne .Lshadow_word
 mov dense+guard_bytes,d0
 lsr 4,d0
 mov shadow,a0
 mov d0,(444,a0)
 mov d0,(468,a0)
 mov d0,(676,a0)
 mov (armed),d0
 btst replace_weights,d0
 beq .Lcapture_publish
 mov zero_weights,d0
 lsr 4,d0
 mov d0,(436,a0)
 mov (armed),d1
 btst fixed_input,d1
 beq .Lcapture_publish
 mov d0,(capture+568+436)
.ifdef matrix_probe
 btst trained_mode,d1
 beq .Lcapture_publish
 mov matrix_plane,d0
 lsr 4,d0
 mov d0,(416,a0)
 mov d0,(capture+568+416)
.endif
.Lcapture_publish:
.ifdef matrix_probe
 mov (0x98900284),d0
 mov d0,(probe_status+36)
.endif
.endif
 mov 1,d0
 mov d0,(capture+4)
.Lcapture_return:
 mov (4,sp),a0
 mov (8,sp),a1
 mov (12,sp),d1
 ret [d2,d3,a2,a3],32

.ifdef dense_readback
/* Both input planes read the same unchanged 307200-byte zero block. The
 * replacement weight bank is already larger than either input plane. */
dml_readback_group0:
 mov (capture+4),d0
 cmp 1,d0
 bne .Lstock_group0
 mov (armed),d0
 btst fixed_input,d0
 beq .Lstock_group0
 mov capture+48,a0
.Lstock_group0:
 call dml_group0_writer,[],0
 jmp dml_group0_continue

/* Reached at the driver's single call to write group 1. */
dml_readback_group1:
 mov (capture+4),d0
 cmp 1,d0
 bne .Lstock_group1
 mov shadow,a0
.Lstock_group1:
 call dml_group1_writer,[],0
 jmp dml_group1_continue
.endif

/* Entered only on the stock completion bit. d1 is overwritten by the stock
 * handler before it is read again. The status d0 is saved before replay. */
dml_capture_complete:
 mov (capture+4),d1
 cmp 1,d1
 bne .Lcomplete_resume
 mov d0,(capture+12)
.ifdef matrix_probe
 mov (0x98900284),d1
 mov d1,(probe_status+40)
.endif
 mov 2,d1
 mov d1,(capture+4)
.Lcomplete_resume:
 mov 0x08000000,d0
 jmp dml_complete_continue

/* Runs at the operation-25 call. Preserve the native five-argument CALL
 * frame, including the media context above it. */
dml_capture_save:
 mov d0,(24,sp)
 mov (enhance_phase),d0
 cmp 3,d0
 mov (24,sp),d0
 bne .Lsave_continue
 call .Ldump,[d2,d3,a2,a3],40
.Lsave_continue:
 jmp previous_operation

.Ldump:
 mov d0,(4,sp)
 mov d1,(8,sp)
 mov a0,(12,sp)
 mov a1,(16,sp)
 mov (capture+4),d0
.ifdef dense_readback
 cmp 0,d0
 bne .Lcheck_complete
 mov (armed),d0
 cmp 0,d0
 bne .Lstatus_then_return
 mov .Lenable_path,a0
 mov .Lread_mode,a1
 call trace_fopen,[],4
 cmp 0,a0
 beq .Ltry_zero
 mov 1,d2
 bra .Lmarker_open
.Ltry_zero:
 mov .Lzero_enable,a0
 mov .Lread_mode,a1
 call trace_fopen,[],4
 cmp 0,a0
.ifdef trained_probe
 beq .Ltry_trained
.else
 beq .Ldump_return
.endif
 mov zero_mode,d2
 bra .Lmarker_open
.ifdef trained_probe
.Ltry_trained:
 mov .Ltrained_enable,a0
 mov .Lread_mode,a1
 call trace_fopen,[],4
 cmp 0,a0
 beq .Ldump_return
 mov trained_mode|fixed_input,d2
.endif
.Lmarker_open:
 call trace_fclose,[d2,a2,a3],16
 cmp 0,d0
 bne .Ldump_return
.ifdef trained_probe
 btst trained_mode,d2
 bne .Lcopy_trained
.endif
 mov .Lfixed_enable,a0
 mov .Lread_mode,a1
 call trace_fopen,[],4
 cmp 0,a0
 beq .Lpublish_arm
 call trace_fclose,[d2,a2,a3],16
 cmp 0,d0
 bne .Ldump_return
 or fixed_input,d2
.ifdef trained_probe
 bra .Lpublish_arm
.Lcopy_trained:
 mov trained_payload,a0
 mov zero_weights,a1
 mov trained_bytes,d1
.Ltrained_word:
 mov (a0),d0
 mov d0,(a1)
 inc4 a0
 inc4 a1
 sub 4,d1
 bne .Ltrained_word
.endif
.Lpublish_arm:
 mov d2,(armed)
 bra .Lstatus_then_return
.Lcheck_complete:
 cmp 1,d0
 beq .Lstatus_then_return
.endif
 cmp 2,d0
 bne .Ldump_return
 mov .Lpath,a0
 mov capture,a1
 mov .Lend-dml_capture_data,d0
 call .Lwrite,[d2,d3,a2,a3],40
 cmp 0,d0
.ifdef dense_readback
 beq .Lstatus_then_return
 mov 1,d0
 mov d0,(probe_status+32)
.else
 beq .Ldump_return
.endif
.ifdef dense_readback
 mov .Ldense_path,a0
 mov (armed),d0
.ifdef trained_probe
 btst trained_mode,d0
 bne .Ldump_trained
.endif
 btst zero_mode,d0
 beq .Ldump_dense
 mov .Lzero_path,a0
.ifdef trained_probe
 bra .Ldump_dense
.Ldump_trained:
 mov .Ltrained_path,a0
.endif
.Ldump_dense:
 mov dense,a1
 mov dense_bytes+2*guard_bytes,d0
 call .Lwrite,[d2,d3,a2,a3],40
 cmp 0,d0
 beq .Lstatus_then_return
 mov 3,d0
 mov d0,(probe_status+32)
.endif
 mov 3,d0
 mov d0,(capture+4)
.ifdef dense_readback
.Lstatus_then_return:
 mov (armed),d0
 mov d0,(probe_status+8)
 mov (capture+4),d0
 mov d0,(probe_status+12)
 mov (capture+12),d0
 mov d0,(probe_status+16)
 mov .Lstatus_path,a0
 mov probe_status,a1
 mov .Lstatus_end-dml_probe_status,d0
 call .Lwrite,[d2,d3,a2,a3],40
.endif
.Ldump_return:
 mov (4,sp),d0
 mov (8,sp),d1
 mov (12,sp),a0
 mov (16,sp),a1
 ret [d2,d3,a2,a3],40

/* d0 bytes, a0 path, a1 source. Return one after writing and closing. */
.Lwrite:
 mov d0,d3
 mov a1,a3
 mov .Lmode,a1
 call trace_fopen,[],4
 cmp 0,a0
 beq .Lwrite_failed
 mov a0,a2
 mov a0,a1
 mov a3,a0
 mov 1,d0
 mov d3,d1
 call trace_fwrite,[d2,d3,a2,a3],24
 mov d0,d2
 mov a2,a0
 call trace_fclose,[d2,a2,a3],16
 cmp d3,d2
 bne .Lwrite_failed
 cmp 0,d0
 bne .Lwrite_failed
 mov 1,d0
 ret [d2,d3,a2,a3],40
.Lwrite_failed:
 clr d0
 ret [d2,d3,a2,a3],40

.Lpath: .asciz "C:\\OM3MOD\\SR\\M5DML.BIN"
.Lmode: .asciz "wb"
.ifdef dense_readback
.Ldense_path: .asciz "C:\\OM3MOD\\SR\\M5DENSE.BIN"
.Lenable_path: .asciz "C:\\OM3MOD\\SR\\DMLON.TXT"
.Lzero_path: .asciz "C:\\OM3MOD\\SR\\M5ZERO.BIN"
.Lzero_enable: .asciz "C:\\OM3MOD\\SR\\DMLZERO.TXT"
.Lfixed_enable: .asciz "C:\\OM3MOD\\SR\\DMLFIX.TXT"
.Lstatus_path: .asciz "C:\\OM3MOD\\SR\\M5DMLST.BIN"
.ifdef trained_probe
.ifdef matrix_probe
.Ltrained_enable: .asciz "C:\\OM3MOD\\SR\\DMLMAT.TXT"
.Ltrained_path: .asciz "C:\\OM3MOD\\SR\\M5MAT.BIN"
.else
.Ltrained_enable: .asciz "C:\\OM3MOD\\SR\\DMLSR.TXT"
.Ltrained_path: .asciz "C:\\OM3MOD\\SR\\M5SR.BIN"
.endif
.endif
.Lread_mode: .asciz "rb"
.endif
.balign 4
.Lgroup_sizes:
 .long 520,696,1224,52,832,416,4,48

dml_capture_data:
 .ascii "DML1"
 .long 0,0,0 /* state, present groups, IRQ status */
 .long 520,696,1224,52,832,416,4,48
 .space 3792
.Lend:

.ifdef dense_readback
.balign 4
dml_readback_armed: .long 0
dml_probe_status:
 .ascii "DMLS"
.ifdef matrix_probe
 .long 2,0,0,0,0,0,0,0,0,0
.else
 .long 1,0,0,0,0,0,0,0
.endif
.Lstatus_end:
.Lshadow: .space 696
.ifdef trained_probe
.balign 4
dml_trained_payload: .space trained_bytes
.endif
.balign 128
dml_dense_data: .space dense_bytes+2*guard_bytes,0xa5
.balign 128
dml_zero_weights: .space zero_weights_bytes
.ifdef matrix_probe
/* The zero prefix of this input aliases only the unused zero portion of
 * the terminal bank. Its four nonzero rows follow both data allocations. */
.space 0x18000+11*22528-zero_weights_bytes
.global dml_matrix_rows
dml_matrix_rows: .space 4*22528
.endif
.endif
