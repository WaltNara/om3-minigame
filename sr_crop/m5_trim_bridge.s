/* Native side of the E147 playback exchange. The worker sees only the
 * mailbox, so a late ARM reply cannot change a released camera buffer. */
.am33_2
.include "m5_trace_macros.inc"
.text
.global m5_trim_bridge
.equ slot_addr,0xa0355000
.equ power_queue_id,0x60043552
.equ arm_is_running,0xa32a8748
.equ shutter_half_pressed,0xa32da075
.equ tag,0x4d355032
.equ sig0,0x4d334d4f
.equ sig1,0x414c5035
.equ sig2,0x31562d59
.equ sig3,0x701453a9
.equ chunk,4064
.equ args_d0,32
.equ args_d1,36
.equ args_src,40
.equ args_dst,44
.equ original,48
.equ src_ptr,52
.equ dst_ptr,56
.equ copied_output,64
.equ job,68
.equ last_seq,72
.equ poll_budget,76
.equ out_w,80
.equ out_h,82
.equ in_pitch,92
.equ out_pitch,96
.equ in_size,100
.equ out_size,104
.equ last_progress,108
.equ stall_budget,112
.ifdef playback_dml
.equ edit_start,116
.equ last_activity,120
.equ fast_polls,124
.equ us_timer,0x98900284
.equ edit_limit_us,900000000
.equ stall_limit_us,30000000
.endif
.equ extra,128
.equ trim_args,228

m5_trim_bridge:
 add -extra,sp
 mov d0,(args_d0,sp)
 mov d1,(args_d1,sp)
 mov a0,(args_src,sp)
 mov a1,(args_dst,sp)
 mov (trim_args,sp),a3
 mov a3,(original,sp)
 mov slot_addr,a2
 m5_trace_save
 mov 20,d0
 clr d1
 movhu (8,a1),d2
 call m5_trace,[],4
 m5_trace_restore
 /* The explicit Enhance worker reports unsupported geometry as a failure. */
 movhu (8,a1),d0
 cmp 0x0c02,d0
 bne reject_geom
 movhu (10,a0),d2
 cmp 128,d2
 bcs reject_size
 cmp 5184,d2
 bhi reject_size
 btst 1,d2
 bne reject_size
 movhu (12,a0),d3
 cmp 128,d3
 bcs reject_size
 cmp 3888,d3
 bhi reject_size
 cmp d3,d2
 bcs reject_size
 movhu (18,a0),d0
 movhu (20,a0),d1
 cmp 0,d1
 beq reject_size
 cmp d1,d0
 bcs reject_size
 asl2 d0
 lsr 1,d0
 asl2 d1
 lsr 1,d1
 cmp d2,d0
 bhi reject_size
 cmp d3,d1
 bhi stock
 movhu d0,(out_w,sp)
 movhu d1,(out_h,sp)
 m5_trace_save
 mov 22,d0
 movhu (out_w+16,sp),d1
 movhu (out_h+16,sp),d2
 call m5_trace,[],4
 m5_trace_restore
 add 63,d2
 and -64,d2
 add d2,d2
 mov d2,(in_pitch,sp)
 mulu d3,d2
 mov d2,(in_size,sp)
 add 63,d0
 and -64,d0
 add d0,d0
 mov d0,(out_pitch,sp)
 mulu d1,d0
 mov d0,(out_size,sp)

 /* Resolve the same bus addresses as the stock playback scaler. */
 mov (8,a3),d0
 mov (in_size,sp),d1
 mov (args_src,sp),a0
 mov 0,a1
 call checked_pool,[d2,d3,a2,a3],56
 cmp 0,d0
 beq reject_pool
 mov d0,(src_ptr,sp)
 mov (12,a3),d0
 mov (out_size,sp),d1
 mov (args_dst,sp),a0
 mov 1,a1
 call checked_pool,[d2,d3,a2,a3],56
 cmp 0,d0
 beq reject_pool
 mov d0,(dst_ptr,sp)
 mov (out_size,sp),d1
 add d1,d0
 mov (src_ptr,sp),d1
 cmp d1,d0
 bls check_enabled
 mov (in_size,sp),d0
 add d1,d0
 mov (dst_ptr,sp),d1
 cmp d1,d0
 bls check_enabled
 mov 45,d0
 mov (src_ptr,sp),d1
 mov (dst_ptr,sp),d2
 call m5_trace,[],4
 bra reject_pool

check_enabled:
.ifndef enhance_only
 mov enable_path,a0
 mov read_mode,a1
 call fopen,[],4
 cmp 0,a0
 beq stock
 call fclose,[],4
.endif

/* Publish clean control words for a newly starting worker, or reuse the
 * existing mailbox once the worker advertises readiness. */
 mov (a2),d0
 cmp tag,d0
 beq claim_checked
 call m5_enhance_claim_mailbox,[],4
claim_checked:
 mov (112,a2),d0
 cmp sig0,d0
 bne reject_sig
 mov (116,a2),d0
 cmp sig1,d0
 bne reject_sig
 mov (120,a2),d0
 cmp sig2,d0
 bne reject_sig
 mov (124,a2),d0
 cmp sig3,d0
 bne reject_sig

 movbu (arm_is_running),d0
 cmp 0,d0
 bne wait_ready
 movhu (power_queue_id),d0
 cmp 0,d0
 beq reject_power
 exth d0
 clr d1
 mov d1,(8,sp)
 mov d1,(12,sp)
 mov d1,(20,sp)
 mov 1,d1
 mov d1,(16,sp)
 mov sp,a0
 add 8,a0
 mov 16,d1
 mov 0,a1
 call queue_write_16,[d2,d3,a2,a3],24
 cmp 0,d0
 bne reject_power
 m5_trace_save
 mov 23,d0
 clr d1
 clr d2
 call m5_trace,[],4
 m5_trace_restore

wait_ready:
 mov 12000,d0
 mov d0,(poll_budget,sp)
.Lready:
 movbu (shutter_half_pressed),d0
 cmp 0,d0
 bne reject_press
 mov (a2),d0
 cmp tag,d0
 bne .Lready_wait
.ifdef enhance_only
 mov (112,a2),d0
 cmp 0x4d334d4f,d0
 bne reject_sig
 mov (116,a2),d0
 cmp 0x414c5035,d0
 bne reject_sig
 mov (120,a2),d0
 cmp 0x31562d59,d0
 bne reject_sig
 mov (124,a2),d0
 cmp 0x701453a9,d0
 bne reject_sig
.endif
 mov (4,a2),d0
 mov (108,a2),d1
 cmp d1,d0
 beq begin
.Lready_wait:
 mov (poll_budget,sp),d0
 add -1,d0
 beq reject_ready
 mov d0,(poll_budget,sp)
 mov 1,d0
 call task_delay,[d2,a2,a3],16
 bra .Lready

begin:
 m5_trace_save
 mov 24,d0
 clr d1
 clr d2
 call m5_trace,[],4
 m5_trace_restore
 mov (in_pitch,sp),d0
 mov d0,(44,a2)
 mov (out_pitch,sp),d0
 mov d0,(48,a2)
 mov (in_size,sp),d0
 mov d0,(52,a2)
 mov (out_size,sp),d0
 mov d0,(56,a2)
 mov a2,a0
 add 60,a0
 mov (args_src,sp),a1
 mov 24,d0
 call copy_bytes,[d2,d3,a2,a3],28
 mov a2,a0
 add 84,a0
 mov (args_dst,sp),a1
 mov 24,d0
 call copy_bytes,[d2,d3,a2,a3],28
 clr d0
 mov d0,(60,a2)
 mov d0,(64,a2)
 mov d0,(84,a2)
 mov d0,(88,a2)
 mov d0,(copied_output,sp)
 mov d0,(last_seq,sp)
 mov d0,(last_progress,sp)
 mov d0,(12,a2)
 mov d0,(16,a2)
 mov d0,(20,a2)
.ifdef enhance_only
 mov d0,(36,a2)
 mov d0,(40,a2)
.endif
.ifdef playback_dml
 mov (us_timer),d0
 mov d0,(edit_start,sp)
 mov d0,(last_activity,sp)
 mov 32,d0
 mov d0,(fast_polls,sp)
.else
 mov 240000,d0
 mov d0,(poll_budget,sp)
 mov 12000,d0
 mov d0,(stall_budget,sp)
.endif
 mov (4,a2),d0
 inc d0
 bne .Lnonzero
 inc d0
.Lnonzero:
 mov d0,(job,sp)
 mov d0,(4,a2)
 m5_trace_save
 mov 25,d0
 clr d1
 mov (job+16,sp),d2
 call m5_trace,[],4
 m5_trace_restore

poll:
.ifdef playback_dml
 mov (job,sp),d0
 call dml_tick,[d2,d3,a2,a3],32
 mov d0,d3
 mov (us_timer),d1
 cmp 2,d3
 bne .Lcheck_edit_clock
 mov d1,(last_activity,sp)
.Lcheck_edit_clock:
 mov (edit_start,sp),d0
 sub d1,d0
 and 0x7fffffff,d0
 cmp edit_limit_us,d0
 bcc reject_edit_deadline
.endif
 movbu (shutter_half_pressed),d0
 cmp 0,d0
 bne reject_cancel
 mov (36,a2),d0
 mov (last_progress,sp),d1
 cmp d1,d0
 beq .Lcheck_stall
 mov d0,(last_progress,sp)
 m5_trace_save
 mov 26,d0
 mov (36,a2),d1
 mov (40,a2),d2
 call m5_trace,[],4
 m5_trace_restore
.ifdef enhance_only
 mov (job,sp),d0
 call m5_enhance_post_progress,[],4
.endif
.ifdef playback_dml
 mov (us_timer),d0
 mov d0,(last_activity,sp)
.else
 mov 30000,d0
 mov d0,(stall_budget,sp)
.endif
.Lcheck_stall:
 mov (16,a2),d2
 mov (last_seq,sp),d0
 cmp d0,d2
 bne action
.ifdef playback_dml
 mov (last_activity,sp),d0
 mov (us_timer),d1
 sub d1,d0
 and 0x7fffffff,d0
 cmp stall_limit_us,d0
 bcc reject_worker_stall
 /* Give short submissions a chance to complete between scheduler ticks.
  * Yield regularly even while the lease is active. */
 cmp 0,d3
 beq .Lyield
 mov (fast_polls,sp),d0
 add -1,d0
 mov d0,(fast_polls,sp)
 bne poll
.Lyield:
 mov 32,d0
 mov d0,(fast_polls,sp)
.else
 mov (stall_budget,sp),d0
 add -1,d0
 beq reject_cancel
 mov d0,(stall_budget,sp)
 mov (poll_budget,sp),d0
 add -1,d0
 beq reject_cancel
 mov d0,(poll_budget,sp)
.endif
 mov 1,d0
 call task_delay,[d2,a2,a3],16
 bra poll

action:
 mov (8,a2),d0
 mov (job,sp),d1
 cmp d1,d0
 bne cancel_job
 mov (last_seq,sp),d0
 inc d0
 cmp d2,d0
 bne cancel_job
 mov (24,a2),d0
 cmp 1,d0
 beq input
 cmp 2,d0
 beq output
 cmp 3,d0
 bne cancel_job
 mov (copied_output,sp),d0
 mov (56,a2),d1
 cmp d1,d0
 bne cancel_job
 mov (original,sp),a0
 movhu (out_w,sp),d0
 movhu d0,(24,a0)
 movhu (out_h,sp),d0
 movhu d0,(26,a0)
 m5_trace_save
 mov 27,d0
 movhu (out_w+16,sp),d1
 movhu (out_h+16,sp),d2
 call m5_trace,[],4
 m5_trace_restore
 mov d2,(20,a2)
.ifdef playback_dml
 call dml_release,[d2,d3,a2,a3],32
.endif
 add extra,sp
 clr d0
 ret [d2,d3,a2,a3],84

input:
 mov (28,a2),d3
 mov (52,a2),d0
 mov (src_ptr,sp),a1
 mov a2,a0
 add 128,a0
 add d3,a1
 call validate_chunk,[],4
 cmp 0,d0
 beq reject_chunk
 call copy_frame_chunk,[],4
 cmp 0,d0
 bne reject_copy
 bra acknowledge

output:
 mov (copied_output,sp),d3
 mov (56,a2),d0
 mov (dst_ptr,sp),a0
 mov a2,a1
 add 128,a1
 add d3,a0
 call validate_chunk,[],4
 cmp 0,d0
 beq reject_chunk
 add d0,d3
 call copy_frame_chunk,[],4
 cmp 0,d0
 bne reject_copy
 mov d3,(copied_output,sp)

acknowledge:
 mov d2,(last_seq,sp)
 mov d2,(20,a2)
.ifdef playback_dml
 mov (us_timer),d0
 mov d0,(last_activity,sp)
.else
 mov 30000,d0
 mov d0,(stall_budget,sp)
.endif
 bra poll

cancel_job:
 mov 7,d1
.Lcancel:
 mov (job,sp),d0
 mov d0,(12,a2)
 m5_trace_save
 mov 28,d0
 clr d2
 call m5_trace,[],4
 m5_trace_restore
 bra reject

/* Every decline records the reason it took, so a camera run says which
 * admission check refused the job instead of only reporting no output. */
reject_geom:
 mov 1,d1
 bra reject
reject_size:
 mov 2,d1
 bra reject
reject_pool:
 mov 3,d1
 bra reject
reject_press:
 mov 4,d1
 bra reject
reject_sig:
 mov 5,d1
 bra reject
reject_ready:
 mov 6,d1
 bra reject
reject_cancel:
 mov 7,d1
 bra .Lcancel
.ifdef playback_dml
reject_worker_stall:
 mov 11,d1
 bra .Lcancel
reject_edit_deadline:
 mov 12,d1
 bra .Lcancel
.endif
reject_copy:
 mov d0,d2
 mov 46,d0
 mov (24,a2),d1
 call m5_trace,[],4
 mov 10,d1
 bra .Lcancel
reject_chunk:
 mov 8,d1
 bra .Lcancel
reject_power:
 mov 9,d1
reject:
 m5_trace_save
 mov 21,d0

 clr d2
 call m5_trace,[],4
 m5_trace_restore
 bra stock

stock:
.ifdef playback_dml
 call dml_release,[d2,d3,a2,a3],32
.endif
 m5_trace_save
 mov 30,d0
 clr d1
 clr d2
 call m5_trace,[],4
 m5_trace_restore
.ifdef enhance_only
 /* The copy path discards the output pool on any worker error. */
 mov 0x3901,d0
 add extra,sp
 ret [d2,d3,a2,a3],84
.else
 mov (args_d0,sp),d0
 mov (args_d1,sp),d1
 mov (args_src,sp),a0
 mov (args_dst,sp),a1
 add extra,sp
 call stock_resize,[d2,d3,a2,a3],84
 ret [d2,d3,a2,a3],84
.endif

.ifdef enhance_only
/* GUI-task reader. d0 is the request ID recorded by the owning Enhance dialog.
 * Return 0 while preparing, 1..99 for completed tiles, or -1 for a different
 * job. The save dialog owns completion after the JPEG recorder replies. */
.global m5_enhance_percent
m5_enhance_percent:
 cmp 0,d0
 beq .Lother_job
 mov slot_addr,a0
 mov (4,a0),d1
 cmp d1,d0
 bne .Lother_job
 mov (12,a0),d1
 cmp d1,d0
 beq .Lother_job
 mov (40,a0),d1
 cmp 0,d1
 beq .Lno_tiles
 cmp 432,d1
 bhi .Lother_job
 mov (36,a0),d0
 cmp d1,d0
 bhi .Lother_job
 mov d1,a1
 mov 99,d1
 mulu d1,d0
 mov a1,d1
 ext d0
 div d1,d0
 ret [],4
.Lno_tiles:
 clr d0
 ret [],4
.Lother_job:
 mov -1,d0
 ret [],4

/* Notify the GUI of new tile counts. It reads the latest counters when it
 * receives the event, so delayed events never paint an old percentage. */
.include "m5_enhance_events.inc"
.global m5_enhance_post_progress
m5_enhance_post_progress:
 mov d0,d1
 mov enhance_progress_event,d0
 call post_gui_event,[a2],64
 ret [],4
.endif

/* Reset the control words before publishing the layout that the A53 waits
 * for. Reached only while the ready word is clear. */
.global m5_enhance_claim_mailbox
m5_enhance_claim_mailbox:
 mov slot_addr,a0
 clr d0
 mov d0,(112,a0)
 mov d0,(0,a0)
 mov d0,(4,a0)
 mov d0,(8,a0)
 mov d0,(12,a0)
 mov d0,(16,a0)
 mov d0,(20,a0)
 mov d0,(24,a0)
 mov d0,(28,a0)
 mov d0,(32,a0)
 mov d0,(36,a0)
 mov d0,(40,a0)
 mov d0,(108,a0)
 mov sig1,d0
 mov d0,(116,a0)
 mov sig2,d0
 mov d0,(120,a0)
 mov sig3,d0
 mov d0,(124,a0)
 mov sig0,d0
 mov d0,(112,a0)
 ret [],4

/* d0 = group, d1 = required bytes, a0 = descriptor, a1 = source/dest.
 * Validate the bus address and allocation before accessing either frame. */
checked_pool:
 mov d1,(20,sp)
 mov (a0),d3
 mov a1,(24,sp)
 mov d0,d2
 mov a1,d1
 mov 40,d0
 call m5_trace,[],4
 mov d2,d0
 call get_pool,[d2,d3],24
 mov d0,a2
 mov d0,d1
 mov d3,d2
 mov 41,d0
 call m5_trace,[],4
 mov 1,a3
 cmp 0,a2
 beq .Lpool_bad
 mov 2,a3
 cmp 0,d3
 beq .Lpool_bad
 btst 3,d3
 bne .Lpool_bad
 mov a2,d0
 call pool_address,[d2],8
 cmp d3,d0
 bne .Lpool_bad
 mov 3,a3
 mov (20,sp),d2
 add d3,d2
 cmp d3,d2
 bls .Lpool_bad
 cmp slot_addr,d2
 bls .Lpool_bounds
 cmp slot_addr+8192,d3
 bcs .Lpool_bad
.Lpool_bounds:
 mov sp,a0
 add 28,a0
 mov sp,a1
 add 30,a1
 mov a0,d1
 add 4,d1
 clr d0
 mov d0,(32,sp)
 mov a2,d0
 call pool_info,[d2,d3,a2,a3],44
 mov d0,d1
 mov (32,sp),d2
 mov 42,d0
 call m5_trace,[],4
 cmp 0,d1
 bne .Lcheck_owner
 mov 4,a3
 mov (20,sp),d0
 cmp d0,d2
 bcs .Lpool_bad
 bra .Lpool_ok
.Lcheck_owner:
 /* A stock fixed bank with zero geometry can report no image size.
  * Verify its element capacity and both endpoint owners using the same
  * live-element method used by the E147 allocator. */
 mov 5,a3
 mov a2,d1
 and 0xff00,d1
 cmp 0x7700,d1
 bcc .Lpool_bad
 mov d1,(36,sp)
 lsr 5,d1
 mov 0x606e21a4,a0
 add d1,a0
 mov (a0),a0
 cmp 0,a0
 beq .Lpool_bad
 mov (a0),a1
 mov (12,a1),d0
 cmp 0x60543d58,d0
 bne .Lpool_bad
 mov (12,a0),d0
 cmp 0,d0
 beq .Lpool_bad
 mov d0,d2
 mov 47,d0
 mov a2,d1
 call m5_trace,[],4
 mov 4,a3
 mov (20,sp),d1
 cmp d1,d2
 bcs .Lpool_bad
 mov 6,a3
 mov d3,d0
 mov (36,sp),d1
 call pool_owner,[d2,d3,a2,a3],56
 mov a2,d2
 cmp d2,d0
 bne .Lpool_bad
 mov (20,sp),d0
 add d3,d0
 sub 1,d0
 mov (36,sp),d1
 call pool_owner,[d2,d3,a2,a3],56
 cmp d2,d0
 bne .Lpool_bad
 mov 43,d0
 mov a2,d1
 mov (20,sp),d2
 call m5_trace,[],4
.Lpool_ok:
 mov d3,d0
 ret [d2,d3,a2,a3],56
.Lpool_bad:
 mov 44,d0
 mov (24,sp),d1
 mov a3,d2
 call m5_trace,[],4
 clr d0
 ret [d2,d3,a2,a3],56

/* E147 playback passes bus addresses unchanged to PLAY_IMGPRO_COPY_INFO.
 * Use CPU copying only for chunks entirely in the direct DRAM window. */
copy_frame_chunk:
 add -4,sp
 mov a0,d1
 cmp 0xa0000000,d1
 bcs .Lbus_copy
 add d0,d1
 cmp 0xb8000000,d1
 bhi .Lbus_copy
 mov a1,d1
 cmp 0xa0000000,d1
 bcs .Lbus_copy
 add d0,d1
 cmp 0xb8000000,d1
 bhi .Lbus_copy
 call copy_bytes,[d2,d3,a2,a3],28
 clr d0
 add 4,sp
 ret [],4
.Lbus_copy:
 call playback_bus_copy,[d2,d3,a2,a3],32
 add 4,sp
 ret [],4

/* d0 is the exact frame byte count and d3 the next sequential offset.
 * Preserve the copy arguments in a0/a1, and return the checked count. */
validate_chunk:
 btst 3,d3
 bne .Lbad_chunk
 mov (28,a2),d1
 cmp d1,d3
 bne .Lbad_chunk
 cmp d3,d0
 bls .Lbad_chunk
 sub d3,d0
 cmp chunk,d0
 bls .Lcompare
 mov chunk,d0
.Lcompare:
 mov (32,a2),d1
 cmp 0,d1
 beq .Lbad_chunk
 btst 3,d1
 bne .Lbad_chunk
 cmp d0,d1
 bhi .Lbad_chunk
 mov d1,d0
 bra .Lchunk_ok
.Lbad_chunk:
 clr d0
.Lchunk_ok:
 ret [],4

.ifndef enhance_only
enable_path: .asciz "C:\\OM3MOD\\SR\\M5ON.TXT"
read_mode: .asciz "rb"
.endif
