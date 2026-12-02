/* One bounded tile for the E147 ISP's packed 0x0c02 Y0 Cb Y1 Cr format.
 * Call with frame [],4. a0: five packed source spans, stride 136 bytes,
 * including two halo pixels at each side. The caller maps the source,
 * clamps at photo boundaries and supplies the bytes in scratch RAM.
 * a1: 1108-byte work area. d0: even count of meaningful pixels, 2..64.
 * Returns d0=1 on success. Two packed output rows at a1(original)+596,
 * each 256-byte stride, 4*count valid bytes. Invalid count writes nothing.
 * Chroma uses sample replication. The neural net touches only luma.
 */
.am33_2
.text
.global sr_ycc_tile
sr_ycc_tile:
 cmp 2,d0
 bcs .Lbad
 cmp 64,d0
 bhi .Lbad
 btst 1,d0
 bne .Lbad
 movm [d2,d3,a2,a3],(sp)
 add -4,sp
 mov d0,d3
 mov a0,a2
 mov a1,a3

 /* Gather the Y channel into the same five-row layout as sr_row. */
.macro gather ycc_offset, y_offset
 mov a2,a0
 add \ycc_offset,a0
 mov a3,a1
 add \y_offset,a1
 mov d3,d1
 add 4,d1
1:
 movbu (a0),d0
 movbu d0,(a1)
 add 2,a0
 inc a1
 add -1,d1
 bne 1b
.endm
 gather 0,0
 gather 136,68
 gather 272,136
 gather 408,204
 gather 544,272

 mov a3,a0
 mov a3,a1
 add 340,a1
 mov a3,d1
 add 468,d1
 mov d3,d0
 call sr_row,[],4

 /* Copy the two output luma rows to even byte offsets in packed YCC. */
.macro pack_y luma, packed
 mov a3,a0
 add \luma,a0
 mov a3,a1
 add \packed,a1
 mov d3,d1
 add d1,d1
1:
 movbu (a0),d0
 movbu d0,(a1)
 inc a0
 add 2,a1
 add -1,d1
 bne 1b
.endm
 pack_y 340,596
 pack_y 468,852

 /* Duplicate each original Cb/Cr pair horizontally and to the next row. */
 mov a2,a0
 add 276,a0
 mov a3,a1
 add 596,a1
 mov a3,a2
 add 852,a2
1:
 movbu (1,a0),d0
 movbu (3,a0),d1
 movbu d0,(1,a1)
 movbu d1,(3,a1)
 movbu d0,(5,a1)
 movbu d1,(7,a1)
 movbu d0,(1,a2)
 movbu d1,(3,a2)
 movbu d0,(5,a2)
 movbu d1,(7,a2)
 inc4 a0
 add 8,a1
 add 8,a2
 add -2,d3
 bne 1b
 add 4,sp
 movm (sp),[d2,d3,a2,a3]
 mov 1,d0
 ret [],4
.Lbad:
 clr d0
 ret [],4
