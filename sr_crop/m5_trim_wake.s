/* E147 1.1 landscape Trim call at 0x618f6a9a. Keep the original 84-byte
 * frame contract and pass all four scaler arguments through unchanged. */
.am33_2
.text
.global m5_trim_wake
.equ power_queue_id, 0x60043552
.equ arm_is_running, 0xa32a8748

m5_trim_wake:
 mov d0,(32,sp)
 mov d1,(36,sp)
 mov a0,(40,sp)
 mov a1,(44,sp)

 movbu (arm_is_running),d0
 cmp 0,d0
 bne resume_resize
 movhu (power_queue_id),d0
 cmp 0,d0
 beq resume_resize
 exth d0
 /* Word 0 omits a reply queue. Word 2 = 1 starts the normal, non-Wi-Fi
  * owner. The queue writer copies the 16-byte record. */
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

resume_resize:
 mov (32,sp),d0
 mov (36,sp),d1
 mov (40,sp),a0
 mov (44,sp),a1
 call stock_resize,[d2,d3,a2,a3],84
 ret [d2,d3,a2,a3],84
