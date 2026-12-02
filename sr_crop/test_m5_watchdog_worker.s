/* Simulator-only producer. Offer the next serial only after the real
 * dml_tick has acknowledged the previous one. Model completion at start. */
.am33_2
.text
.global offer, complete, delay, no_trace, no_copy
.equ ctl,0xa0f98000
.equ slot,0xa0355000
.equ fixture,0xa2208000
offer:
 mov d0,(ctl+12)
 mov d0,(slot+8)
 mov (fixture),d1
 cmp 0,d1
 beq .Lservice
 mov (ctl+8),d2
 mov (ctl+4),d3
 cmp d2,d3
 bne .Lservice
 mov (fixture+4),d3
 cmp d2,d3
 bne .Lnext
 add requests_per_tile,d3
 mov d3,(fixture+4)
 mov (slot+36),d3
 inc d3
 mov d3,(slot+36)
.Lnext:
 cmp d2,d1
 beq .Ldone
 inc d2
 mov d2,(ctl+4)
 bra .Lservice
.Ldone:
 mov 3,d1
 mov d1,(slot+24)
 mov 1,d1
 mov d1,(slot+16)
.Lservice:
 jmp dml_tick

complete:
 mov 1,d0
 mov d0,(ctl+36)
 clr d0
 ret [d2,d3,a2],20
delay:
 mov (fixture+8),d0
 inc d0
 mov d0,(fixture+8)
 ret [d2,a2,a3],16
no_trace:
 cmp 21,d0
 bne .Ltraced
 mov d1,(fixture+12)
.Ltraced:
 ret [],4
no_copy:
 ret [d2,d3,a2,a3],28
