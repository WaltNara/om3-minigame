/* E147 DML job runner for the standalone replay.
 * Caller owns the engine before submitting and serializes access to this
 * context. Keep the context, groups and DMA buffers alive until poll has
 * consumed the completion and the driver has cleared its busy word. */
.am33_2
.text
.global dml_job_submit,dml_job_poll,dml_job_abandon,dml_job_complete

.equ state,0
.equ discard,4
.equ status,8
.equ request,12
.equ driver_busy,0xa3371150
.equ pending,1
.equ signalled,2
.equ cancelled,2
.equ idle,3
.equ refused,4
.equ failed,5

/* a0 = initial zeroed, uncached 56-byte context. a1 = 44-byte descriptor.
 * Return 0 when started, 4 on rejected submission. */
dml_job_submit:
 mov (state,a0),d0
 cmp 0,d0
 bne .Lrefused
 mov a0,a2
 add request,a0
 /* Eight group pointers plus the reserved word. The callback and cookie
  * in the caller's descriptor are replaced in our own copy. */
 mov 9,d1
.Lcopy_group:
 mov (a1),d0
 mov d0,(a0)
 inc4 a1
 inc4 a0
 add -1,d1
 bne .Lcopy_group
 mov dml_job_complete,d0
 mov d0,(a0)
 mov a2,(4,a0)
 clr d0
 mov d0,(discard,a2)
 mov d0,(status,a2)
 mov pending,d0
 mov d0,(state,a2)
 mov a2,a0
 add request,a0
 call dml_start,[d2,d3,a2],20
 cmp 0,d0
 beq .Lsubmit_return
 clr d0
 mov d0,(state,a2)
.Lrefused:
 mov refused,d0
.Lsubmit_return:
 ret [a2],8

/* IRQ callback ABI from the native driver. a0 is our callback argument. */
dml_job_complete:
 mov d0,(status,a0)
 mov signalled,d0
 mov d0,(state,a0)
 retf [],0

/* a0 = context. Return 1 while live, otherwise consume completion and
 * return 0 for success, 2 for discarded output or 5 for device error.
 * Return 3 when no request is active. */
dml_job_poll:
 mov (state,a0),d0
 cmp 0,d0
 beq .Lidle
 cmp signalled,d0
 bne .Lpending
 mov (driver_busy),d0
 cmp 0,d0
 bne .Lpending
 mov d0,(state,a0)
 mov (discard,a0),d0
 cmp 0,d0
 bne .Lcancelled
 mov (status,a0),d0
 cmp 0,d0
 beq .Lpoll_return
 mov failed,d0
 bra .Lpoll_return
.Lcancelled:
 mov cancelled,d0
 bra .Lpoll_return
.Lidle:
 mov idle,d0
 bra .Lpoll_return
.Lpending:
 mov pending,d0
.Lpoll_return:
 ret [],4

/* A caller can time out or cancel at any point after submit. Mark the
 * result for discard and keep the job live until the engine drains. */
dml_job_abandon:
 mov (state,a0),d0
 cmp 0,d0
 beq .Lidle
 mov pending,d0
 mov d0,(discard,a0)
 ret [],4
