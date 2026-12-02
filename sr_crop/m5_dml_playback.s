/* E147 playback projection service. Only the bridge task starts jobs.
 * Stock submissions and power transitions serialize with playback admission. */
.am33_2
.text
.global dml_tick,dml_release,dml_stock_start,dml_stock_open,dml_stock_close,dml_irq_mode

.equ ctl,0xa0f98000
.equ busy,0xa3371150
.equ timer,0x98900284
.equ semaphore,0x970001c0
.equ lock_bit,128
.equ owner,ctl+20
.equ stock_power,ctl+24
.equ pending,ctl+28
.equ started,ctl+32
.equ completed,ctl+36

/* A fresh boot can reach Playback before subject detection attaches IRQ 285.
 * The private request polls the status latch and runs the native completion
 * routine itself. Stock submissions still enable the normal interrupt. */
dml_irq_mode:
 mov (owner),d0
 cmp 0,d0
 bne .Lprivate_irq
 mov 0xffff,d0
 jmp native_irq_enable
.Lprivate_irq:
 clr d0
 jmp native_irq_enable

/* Same native CALL frames as the stock driver. */
dml_stock_start:
 bset lock_bit,(semaphore)
 bne .Lstock_refused
 mov (owner),d0
 cmp 0,d0
 bne .Lstock_unlock
 call .Lstart,[d2,d3,a2],20
 bclr lock_bit,(semaphore)
 ret [d2,d3,a2],20
.Lstock_unlock:
 bclr lock_bit,(semaphore)
.Lstock_refused:
 mov 1,d0
 ret [d2,d3,a2],20

dml_stock_open:
 mov 1,d0
 mov d0,(stock_power)
 bset lock_bit,(semaphore)
 bne .Lpower_return
 mov (owner),d0
 cmp 0,d0
 bne .Lpower_unlock
 call .Lopen,[d2],12
 bra .Lpower_unlock
dml_stock_close:
 clr d0
 mov d0,(stock_power)
 bset lock_bit,(semaphore)
 bne .Lpower_return
 mov (owner),d0
 cmp 0,d0
 bne .Lpower_unlock
 call .Lclose,[d2],12
.Lpower_unlock:
 bclr lock_bit,(semaphore)
.Lpower_return:
 ret [d2],12

.Lstart:
 mov a0,a2
 cmp 0,a2
 beq .Lnull
 jmp native_start_rest
.Lnull:
 mov 1,d0
 ret [d2,d3,a2],20
.Lopen:
 mov 0x98800348,a0
 jmp native_open_rest
.Lclose:
 mov 0x08000000,d2
 jmp native_close_rest

/* The stock ISR clears busy after invoking this callback. */
.Lfinished:
 mov 1,d0
 mov d0,(completed)
 retf [],0

/* Called with the live bridge request ID. Return 2 for a fresh successful
 * completion, 1 while this job owns DML, or 0 otherwise. */
dml_tick:
 mov d0,d3
 mov (ctl+4),d2
 cmp 0,d2
 beq .Lreturn
 mov (ctl+8),d0
 cmp d2,d0
 beq .Lreturn
 mov (ctl),d0
 cmp signature,d0
 bne .Lreturn
 mov (ctl+12),d0
 cmp d3,d0
 bne .Lreturn
 mov (pending),d0
 cmp 0,d0
 beq .Lsubmit
 mov (completed),d0
 cmp 0,d0
 bne .Lcheck_busy
 mov (0x9c180004),d0
.ifdef spatial
 mov d0,(ctl+44)
.endif
 btst 0x4000,d0
 beq .Ltimeout
 add -4,sp
 mov native_completion,a0
 calls (a0)
 add 4,sp
.Lcheck_busy:
 mov (busy),d0
 cmp 0,d0
 bne .Ltimeout
 mov d0,(pending)
 mov d0,(ctl+16)
 mov d2,(ctl+8)
 mov 2,d0
 ret [d2,d3,a2,a3],32
.Ltimeout:
 mov (started),d0
 mov (timer),d1
 sub d1,d0
 and 0x7fffffff,d0
.ifdef chain_count_offset
 mov (ctl+48),d1
 cmp 1,d1
 beq .Lsingle_deadline
 cmp 250000,d0
 bra .Lcheck_deadline
.Lsingle_deadline:
.endif
 cmp 100000,d0
.Lcheck_deadline:
 bcs .Lreturn
 call dml_release,[d2,d3,a2,a3],32
 bra .Lfail
.Lsubmit:
.ifdef spatial
 mov (ctl+40),d0
 cmp 0,d0
 beq .Lreserve
 call dml_release,[d2,d3,a2,a3],32
 clr d0
 mov d0,(ctl+16)
 mov d2,(ctl+8)
 bra .Lreturn
.Lreserve:
.endif
 mov (owner),d0
 cmp d3,d0
 beq .Lprepare
 bset lock_bit,(semaphore)
 bne .Lfail
 mov (busy),d0
 cmp 0,d0
 bne .Lbusy_unlock
 mov d3,(owner)
 call .Lopen,[d2],12
 bclr lock_bit,(semaphore)
.Lprepare:
.ifdef diagnostic_count
 mov (ctl+48),d0
 cmp diagnostic_count,d0
 bcc .Ldiagnostic_bad
.ifdef diagnostic_alternate
 cmp diagnostic_alternate,d0
 bcc .Ldiagnostic_ready
.endif
 mov dml_diagnostic_table,a0
 mov dml_diagnostic_table+diagnostic_row_bytes+4,a1
.Ldiagnostic_select:
 cmp 0,d0
 beq .Ldiagnostic_patch
 add diagnostic_row_bytes,a1
 add -1,d0
 bra .Ldiagnostic_select
.Ldiagnostic_patch:
 mov (a0),d1
 cmp -1,d1
 beq .Ldiagnostic_ready
 mov dml_descriptor_groups,a2
 add d1,a2
 mov (a1),d0
 mov d0,(a2)
 add 4,a0
 add 4,a1
 bra .Ldiagnostic_patch
.Ldiagnostic_bad:
 call dml_release,[d2,d3,a2,a3],32
 bra .Lfail
.Ldiagnostic_ready:
.endif
.ifdef chain_count_offset
.ifdef layout_count
 mov (ctl+52),d0
 cmp layout_count,d0
 bcc .Lbad_count
 mov (ctl+56),d1
 cmp d1,d0
 beq .Llayout_ready
 mov layout_table,a0
.Llayout_seek:
 cmp 0,d0
 beq .Llayout_copy
 add layout_bytes,a0
 add -1,d0
 bra .Llayout_seek
.Llayout_copy:
 mov dml_descriptor_groups,a1
 mov layout_bytes/4,d1
.Llayout_word:
 mov (a0),d0
 mov d0,(a1)
 add 4,a0
 add 4,a1
 add -1,d1
 bne .Llayout_word
 mov (ctl+52),d0
 mov d0,(ctl+56)
.Llayout_ready:
.endif
 mov (ctl+48),d0
 cmp 1,d0
 bcs .Lbad_count
 cmp 5,d0
 bhi .Lbad_count
 mov d0,(dml_descriptor_groups+chain_count_offset)
 bra .Lcount_ready
.Lbad_count:
 call dml_release,[d2,d3,a2,a3],32
 bra .Lfail
.Lcount_ready:
.endif
 clr d0
 mov d0,(completed)
.ifdef spatial
 mov d0,(ctl+44)
.endif
 mov (timer),d0
 mov d0,(started)
 mov d2,(pending)
 mov request,a0
.ifdef diagnostic_alternate
 mov (ctl+48),d0
 cmp diagnostic_alternate,d0
 bcs .Lrequest_ready
 mov request_alternate,a0
.Lrequest_ready:
.endif
 call .Lstart,[d2,d3,a2],20
 cmp 0,d0
 beq .Lreturn
 call dml_release,[d2,d3,a2,a3],32
 bra .Lfail
.Lbusy_unlock:
 bclr lock_bit,(semaphore)
.Lfail:
 mov 1,d0
 mov d0,(ctl+16)
 mov d2,(ctl+8)
.Lreturn:
 mov (owner),d0
 cmp d3,d0
 bne .Lidle
 mov 1,d0
 ret [d2,d3,a2,a3],32
.Lidle:
 clr d0
 ret [d2,d3,a2,a3],32

/* Reset before releasing any outstanding DMA. Buffers remain pinned. */
dml_release:
 mov (owner),d0
 cmp 0,d0
 beq .Lrelease_return
.Lrelease_lock:
 bset lock_bit,(semaphore)
 bne .Lrelease_lock
 mov (pending),d0
 cmp 0,d0
 bne .Lreset
 mov (stock_power),d0
 cmp 0,d0
 bne .Ldrop
.Lreset:
 call .Lclose,[d2],12
 mov (stock_power),d0
 cmp 0,d0
 beq .Ldrop
 call .Lopen,[d2],12
.Ldrop:
 clr d0
 mov d0,(pending)
 mov d0,(owner)
 bclr lock_bit,(semaphore)
.Lrelease_return:
 ret [d2,d3,a2,a3],32

.balign 4
request:
 .long group0,group1,group2,group3,group4,group5,group6,0,0,.Lfinished,0
.ifdef diagnostic_alternate
request_alternate:
 .long ctl+0x80,ctl+0x288,ctl+0x540,ctl+0xa08,ctl+0xa3c,ctl+0xd7c,ctl+0xf1c,0,0,.Lfinished,0
.endif
.global dml_descriptor_groups
dml_descriptor_groups:
group0: .space 520
group1: .space 696
group2: .space 1224
group3: .space 52
group4: .space 832
group5: .space 416
group6: .space 4
.ifdef diagnostic_count
.global dml_diagnostic_table
dml_diagnostic_table: .space diagnostic_bytes
.endif
