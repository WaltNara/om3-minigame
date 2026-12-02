/* Let stock command 131 prepare the save in its original context. Defer
 * operation 25 only after the confirmed crop passes the media preflight. */
.am33_2
.text
.global m5_enhance_start_async,m5_enhance_async_entry,m5_enhance_async_active
.global m5_enhance_media_check,m5_enhance_confirm_trace,m5_enhance_operation_trace
.global m5_enhance_queue
.include "m5_trace_macros.inc"
.include "m5_enhance_events.inc"

.equ stack_size,0xc000

m5_enhance_async_active: .long 0

/* The Busy wizard's original caller stays synchronous through admission. */
m5_enhance_confirm_trace:
 mov (enhance_phase),d0
 cmp 3,d0
 bne .Lconfirm_stock
 call .Lconfirm,[d2,d3,a2,a3],24
 jmp busy_after_save
.Lconfirm_stock:
 call stock_trim_save,[],4
 jmp busy_after_save

.Lconfirm:
 mov a0,a2
 mov 48,d0
 clr d1
 clr d2
 call m5_trace,[],4
 mov a2,a0
 call stock_trim_save,[],4
 m5_trace_save
 mov (4,sp),d2
 mov 48,d0
 mov 1,d1
 call m5_trace,[],4
 m5_trace_restore
 cmp 0,d0
 bne .Lconfirm_dump
 mov (m5_enhance_async_active),d1
 cmp 0,d1
 bne .Lconfirm_done
.Lconfirm_dump:
 m5_trace_save
 call dump_trace,[d2,d3,a2,a3],36
 m5_trace_restore
.Lconfirm_done:
 ret [d2,d3,a2,a3],24

/* Same CALL frame and fifth argument as the native media check. */
m5_enhance_media_check:
 mov d0,(20,sp)
 mov (enhance_phase),d0
 cmp 3,d0
 mov (20,sp),d0
 beq .Lenhance_media
 jmp stock_save_space
.Lenhance_media:
 /* The renderer uses the confirmed sensor-space dimensions. */
 movhu (1478,a3),d2
 movhu (1480,a3),d3
 cmp 0,d2
 beq .Lgeometry_error
 cmp 2592,d2
 bhi .Lgeometry_error
 cmp 0,d3
 beq .Lgeometry_error
 cmp 1944,d3
 bhi .Lgeometry_error
 cmp d3,d2
 bcs .Lgeometry_error
 add d2,d2
 add d3,d3
 mov d2,a0
 mov d3,a1
 mov d0,(24,sp)
 mov (48,sp),d0
 mov d0,(4,sp)
 mov (24,sp),d0
 call stock_save_space,[d2,d3,a2,a3],44
 m5_trace_save
 mov (64,sp),d1
 mov (4,sp),d2
 mov 18,d0
 call m5_trace,[],4
 m5_trace_restore
 cmp 0,d0
 beq .Lmedia_return
 m5_trace_save
 call dump_trace,[d2,d3,a2,a3],36
 m5_trace_restore
.Lmedia_return:
 ret [d2,d3,a2,a3],44
.Lgeometry_error:
 /* Let the original check run and leave invalid Enhance geometry for
  * the renderer's image-edit error path. */
 jmp stock_save_space

/* The original save-start frame is still alive here. The preflight branch
 * has already accepted the output geometry and media. */
m5_enhance_start_async:
 mov (enhance_phase),d0
 cmp 3,d0
 beq .Ldefer
 clr d0
 mov (0x6036bb78),a0
 jmp stock_operation_continue
.Ldefer:
 mov a3,a0
 call m5_enhance_queue,[d2,d3,a2,a3],48
 cmp 0,d0
 bne .Lqueue_dump
 jmp stock_save_end
.Lqueue_dump:
 call dump_trace,[d2,d3,a2,a3],36
.Lqueue_failed:
 jmp stock_operation_failed

m5_enhance_queue:
 mov (m5_enhance_async_active),d0
 cmp 0,d0
 bne .Lalready_active
 mov a0,(saved_owner)
 mov (task_id),d0
 cmp 0,d0
 bgt .Lactivate
 clr d0
 mov d0,(4,sp)
 mov d0,(8,sp)
 /* A null stack tells acre_tsk to allocate from the kernel's stack pool.
  * The camera object allocator refuses this size. */
 mov d0,(24,sp)
 mov m5_enhance_async_entry,d0
 mov d0,(12,sp)
 /* The stock OXF GUI runs at priority 55. A higher number yields to it. */
 mov 56,d0
 mov d0,(16,sp)
 mov stack_size,d0
 mov d0,(20,sp)
 mov sp,a0
 add 4,a0
 call create_task,[d2,a2,a3],20
 mov d0,d2
 mov 50,d0
 mov 1,d1
 call m5_trace,[],4
 mov d2,d0
 cmp 0,d0
 ble .Lqueue_error
 mov d0,(task_id)
.Lactivate:
 mov 1,d1
 mov d1,(m5_enhance_async_active)
 call activate_task,[d2,d3,a2],16
 mov d0,d2
 mov 50,d0
 mov 2,d1
 call m5_trace,[],4
 mov d2,d0
 cmp 0,d0
 beq .Lqueued
 clr d0
 mov d0,(m5_enhance_async_active)
 bra .Lqueue_error
.Lalready_active:
 mov d0,d2
 mov 50,d0
 clr d1
 call m5_trace,[],4
.Lqueue_error:
 mov 0xf0000001,d0
.Lqueued:
 ret [d2,d3,a2,a3],48

m5_enhance_async_entry:
 /* The kernel enters a task through CALLS and expects MDR on RETF. */
 add -8,sp
 mov mdr,d0
 mov d0,(4,sp)
 call .Lwork,[],8
 mov (4,sp),d0
 mov d0,mdr
 add 8,sp
 retf [],0

.Lwork:
 mov (enhance_job),d0
 mov d0,(4,sp)
 call .Lresume_save,[d2,d3,a2,a3],16
 clr d0
 mov d0,(m5_enhance_async_active)
 mov d0,(saved_owner)
 mov (4,sp),d1
 cmp 0,d1
 beq .Lwork_done
 mov enhance_finished_event,d0
 call post_gui_event,[a2],64
.Lwork_done:
 ret [],8

/* Recreate just the native continuation frame. Its remaining code uses the
 * owner in a3 and the status word at sp+20, including its error branch. */
.Lresume_save:
 add -7688,sp
 mov sp,a0
 add 20,a0
 mov a0,(16,sp)
 clr d0
 mov d0,(20,sp)
 mov (saved_owner),a3
 mov (enhance_phase),d2
 mov 50,d0
 mov 3,d1
 call m5_trace,[],4
 cmp 3,d2
 bne .Lqueue_dump
 clr d0
 mov (0x6036bb78),a0
 jmp stock_operation_continue

/* Same frame and media context as the native operation-25 call. */
m5_enhance_operation_trace:
 mov d0,(24,sp)
 mov (m5_enhance_async_active),d0
 cmp 0,d0
 beq .Loperation_stock
 mov (saved_owner),d0
 mov d0,d2
 mov a0,d0
 cmp d2,d0
 bne .Loperation_stock
 mov d1,(28,sp)
 mov 51,d0
 clr d1
 clr d2
 call m5_trace,[],4
 mov (56,sp),d0
 mov d0,(4,sp)
 mov (24,sp),d0
 mov (28,sp),d1
 call stock_operation,[d2,d3,a2,a3],52
 m5_trace_save
 mov (4,sp),d2
 mov 51,d0
 mov 1,d1
 call m5_trace,[],4
 m5_trace_restore
 cmp 0,d0
 beq .Loperation_return
 m5_trace_save
 call dump_trace,[d2,d3,a2,a3],36
 m5_trace_restore
.Loperation_return:
 ret [d2,d3,a2,a3],52
.Loperation_stock:
 mov (24,sp),d0
 jmp stock_operation

.balign 4
task_id: .long 0
saved_owner: .long 0
