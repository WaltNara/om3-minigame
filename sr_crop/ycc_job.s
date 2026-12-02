/* Resume a 2x crop into a separate packed 4:2:2 destination.
 * CALL [],4. a0 = job, a1 = 1788-byte aligned scratch. All pointers are
 * already mapped and owned by the caller. Never retain a firmware pointer
 * here beyond the call. Caller may yield after each tile.
 * d0 = 0 invalid geometry/capacity, 1 more, 2 complete, 3 cancelled.
 */
.am33_2
.text
.global sr_ycc_step
.set j_src,0
.set j_src_bytes,4
.set j_src_pitch,8
.set j_dst,12
.set j_dst_bytes,16
.set j_dst_pitch,20
.set j_width,24
.set j_height,28
.set j_left,32
.set j_top,36
.set j_x,40
.set j_y,44
.set j_cancel,48

.macro reject cond
 \cond 9f
 jmp .Linvalid
9:
.endm

sr_ycc_step:
 movm [d2,d3,a2,a3],(sp)
 add -32,sp
 mov a0,a3
 mov a1,a2
 mov (j_cancel,a3),d0
 cmp 0,d0
 beq 1f
 mov 3,d0
 jmp .Lreturn
1:
 /* Full image dimensions and crop origin. */
 mov (j_width,a3),d2
 cmp 4,d2
 reject bcc
 cmp 8192,d2
 reject bls
 btst 3,d2
 reject beq
 mov (j_height,a3),d3
 cmp 2,d3
 reject bcc
 cmp 8192,d3
 reject bls
 btst 1,d3
 reject beq
 mov d2,d0
 lsr 1,d0
 mov d0,(4,sp)
 mov d3,d1
 lsr 1,d1
 mov d1,(8,sp)
 mov (j_left,a3),d0
 mov (4,sp),d1
 cmp d1,d0
 reject bls
 btst 1,d0
 reject beq
 mov (j_top,a3),d0
 mov (8,sp),d1
 cmp d1,d0
 reject bls

 /* Pitch and capacity of each mapping. The extents must not overlap. */
 add d2,d2
.macro check_image ptr, pitch, cap, end_slot
 mov (\pitch,a3),d0
 cmp d2,d0
 reject bcc
 cmp 32768,d0
 reject bls
 btst 3,d0
 reject beq
 mul d3,d0
 mov (\cap,a3),d1
 cmp d0,d1
 reject bcc
 mov (\ptr,a3),d1
 cmp 0,d1
 reject bne
 btst 3,d1
 reject beq
 add d1,d0
 cmp d1,d0
 reject bhi
 mov d0,(\end_slot,sp)
.endm
 check_image j_src,j_src_pitch,j_src_bytes,12
 check_image j_dst,j_dst_pitch,j_dst_bytes,16
 mov (j_src,a3),d0
 mov (16,sp),d1
 cmp d1,d0
 bcc 3f
 mov (j_dst,a3),d0
 mov (12,sp),d1
 cmp d1,d0
 reject bcc
3:
 mov (j_x,a3),d0
 mov (4,sp),d1
 cmp d1,d0
 reject bcs
 btst 1,d0
 reject beq
 mov (j_y,a3),d0
 mov (8,sp),d1
 cmp d1,d0
 reject bls
 bne .Ltile
 mov (j_x,a3),d0
 cmp 0,d0
 reject beq
 jmp .Lcomplete

.Ltile:
 mov (4,sp),d0
 mov (j_x,a3),d1
 sub d1,d0
 cmp 64,d0
 bls 4f
 mov 64,d0
4:
 mov d0,(20,sp)
 mov (j_left,a3),d0
 add d1,d0
 add -2,d0
 mov d0,(24,sp)
 mov (j_top,a3),d0
 mov (j_y,a3),d1
 add d1,d0
 add -2,d0
 mov d0,d3
 clr d2
.Lrow:
 mov d3,d0
 cmp 0,d0
 bge 5f
 clr d0
5:
 mov (j_height,a3),d1
 cmp d1,d0
 bcs 6f
 mov d1,d0
 add -1,d0
6:
 mov (j_src_pitch,a3),d1
 mul d1,d0
 mov (j_src,a3),a0
 add d0,a0
 mov d2,d0
 mov 136,d1
 mul d1,d0
 mov a2,a1
 add d0,a1
 mov (24,sp),d0
 mov (20,sp),d1
 add 4,d1
 mov d1,(28,sp)
.Lsample:
 mov (j_width,a3),d1
 cmp 0,d0
 bge 8f
 clr d1
 bra 1f
8:
 cmp d1,d0
 bcs 2f
 add -1,d1
 bra 1f
2:
 mov d0,d1
1:
 add d1,d1
 movhu (d1,a0),d1
 movhu d1,(a1)
 add 2,a1
 inc d0
 mov (28,sp),d1
 add -1,d1
 mov d1,(28,sp)
 bne .Lsample
 inc d3
 inc d2
 cmp 5,d2
 bne .Lrow

 mov a2,a0
 mov a2,a1
 add 680,a1
 mov (20,sp),d0
 call sr_ycc_tile,[],4
 cmp 1,d0
 reject beq

 /* Place the two processed rows at the destination pitch. */
 mov (j_y,a3),d0
 add d0,d0
 mov (j_dst_pitch,a3),d1
 mul d1,d0
 mov (j_dst,a3),a1
 add d0,a1
 mov (j_x,a3),d0
 asl2 d0
 add d0,a1
 mov a2,a0
 add 1276,a0
 mov (20,sp),d3
 mov d3,d2
1:
 mov (a0),d0
 mov d0,(a1)
 inc4 a0
 inc4 a1
 add -1,d2
 bne 1b
 mov (j_dst_pitch,a3),d0
 mov d3,d1
 asl2 d1
 sub d1,d0
 add d0,a1
 mov a2,a0
 add 1532,a0
 mov d3,d2
1:
 mov (a0),d0
 mov d0,(a1)
 inc4 a0
 inc4 a1
 add -1,d2
 bne 1b
 mov (j_x,a3),d0
 add d3,d0
 mov (4,sp),d1
 cmp d1,d0
 bcs 1f
 clr d0
 mov (j_y,a3),d1
 inc d1
 mov d1,(j_y,a3)
1:
 mov d0,(j_x,a3)
 mov (j_y,a3),d0
 mov (8,sp),d1
 cmp d1,d0
 beq .Lcomplete
 mov 1,d0
 bra .Lreturn
.Lcomplete:
 mov 2,d0
 bra .Lreturn
.Linvalid:
 clr d0
.Lreturn:
 add 32,sp
 movm (sp),[d2,d3,a2,a3]
 ret [],4
