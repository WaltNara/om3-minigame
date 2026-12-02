/* CALL stores its return PC at the caller's (sp). Reserve that word even
 * when the trace routine is assembled as a no-op. */
.macro m5_trace_save
 add -16,sp
 mov d0,(4,sp)
 mov d1,(8,sp)
 mov d2,(12,sp)
.endm
.macro m5_trace_restore
 mov (4,sp),d0
 mov (8,sp),d1
 mov (12,sp),d2
 add 16,sp
.endm
