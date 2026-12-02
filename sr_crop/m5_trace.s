/* Event trace for the on-camera diagnostic build.
 *
 * Hooks keep events in the shared block. The A53 trace reader maps that
 * block and appends new records to OM3MOD/SR/M5EVENT.TXT. If confirmation
 * or the save stops early, write OM3MOD/SR/M5SAVE.BIN as well.
 *
 * Layout, at the top of the exchange block (slot + 4192, exclusive to the
 * trace because the staging window is limited to 4064 bytes):
 *   +0   magic  0x4d355452
 *   +4   count  records written since power-on
 *   +8   newest sequence
 *   +12  reserved
 *   +16  128 records of 16 bytes: sequence, code, argument, value
 *
 * Every event is written straight into uncached shared memory: a record that
 * is only in local RAM would be lost when the A53 is still powered down, and
 * the whole point is to see what happened before a wake. A repeat of the
 * previous (code, argument, value) is dropped so that menu refresh traffic
 * cannot push the interesting events out of the ring.
 *
 * Code map (kept in step with M5_TRACE_CODES.md and analyse_event_log.py):
 *    1 image command dispatched         argument: command number
 *    2 crop adapter entry               argument: edit kind, value: d1 token
 *    3 submit waiter                    value: completion token
 *    4 JPEG Edit row label requested    value: string id
 *    5 JPEG Edit rows registered        value: row count
 *    6 JPEG Edit availability queried   argument: list type, value: record
 *    7 JPEG Edit availability shifted   argument: 1624 record, value: new 200
 *    8 selection action type            argument: action, value: wizard type
 *    9 selection opened                 argument: action
 *   10 wizard step                      argument: wizard type, value: phase
 *   11 GUI message                      argument: id, value: payload
 *   12 paint                            value: phase
 *   13 busy closed
 *   20 bridge entry                     value: edit kind
 *   21 bridge rejected                  argument: reason, value: detail
 *   22 mailbox claimed                  value: previous ready word
 *   23 A53 power requested
 *   24 A53 ready
 *   25 job numbered                     value: request id
 *   26 progress                         argument: tile, value: total
 *   27 result accepted                  argument: width, value: height
 *   28 session rejected or cancelled    argument: reason
 *   29 bridge handed back
 *   30 stock passthrough                argument: reason
 */
.am33_2
.text
.global m5_trace,m5_enhance_dump_trace
.equ trace_base,0xa0356060
.equ trace_magic,0x4d355452

/* d0 = code, d1 = argument, d2 = value. Preserves d0..d3, a0, a1. */
m5_trace:
.ifdef trace_noop
 ret [],4
.else
 movm [d2,d3,a2,a3],(sp)
 add -16,sp
 mov d0,(sp)
 mov d1,(4,sp)
 mov a0,(8,sp)
 mov a1,(12,sp)
 mov (last_code),d3
 cmp d0,d3
 bne .Laccept
 mov (last_arg),d3
 cmp d1,d3
 bne .Laccept
 mov (last_value),d3
 cmp d2,d3
 beq .Lreturn
.Laccept:
 mov d0,(last_code)
 mov d1,(last_arg)
 mov d2,(last_value)
 mov trace_base,a2
 mov (a2),a3
 cmp trace_magic,a3
 beq .Lready
 mov trace_magic,a3
 mov a3,(a2)
 mov 0,a3
 mov a3,(4,a2)
 mov a3,(8,a2)
.Lready:
 mov (4,a2),d3
 add 1,d3
 mov d3,(8,a2)
 sub 1,d3
 and 0x7f,d3
 asl2 d3
 asl2 d3
 mov d3,a3
 add a2,a3
 add 16,a3
 mov (8,a2),d3
 mov d3,(a3)
 mov d0,(4,a3)
 mov d1,(8,a3)
 mov d2,(12,a3)
 mov d3,(4,a2)
.Lreturn:
 mov (sp),d0
 mov (4,sp),d1
 mov (8,sp),a0
 mov (12,sp),a1
 add 16,sp
 movm (sp),[d2,d3,a2,a3]
 ret [],4
.endif

/* Best-effort early save failure snapshot. Use the same file API and
 * argument order as the stock diagnostic writer at 0x600552de. */
m5_enhance_dump_trace:
.ifdef trace_noop
 ret [d2,d3,a2,a3],36
.else
 mov trace_path,a0
 mov trace_mode,a1
 call trace_fopen,[],4
 cmp 0,a0
 beq .Ldump_done
 mov a0,(24,sp)
 mov a0,a1
 mov trace_base,a0
 mov 1,d0
 mov 2064,d1
 call trace_fwrite,[d2,d3,a2,a3],24
 mov (24,sp),a0
 call trace_fclose,[d2,a2,a3],16
.Ldump_done:
 ret [d2,d3,a2,a3],36

trace_path: .asciz "C:\\OM3MOD\\SR\\M5SAVE.BIN"
trace_mode: .asciz "wb"

.balign 4
last_code:
 .long -1
last_arg:
 .long -1
last_value:
 .long -1
.endif
