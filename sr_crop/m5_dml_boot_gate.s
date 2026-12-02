/* These entry points are in the stock stage-4 load extent. CPU 3 initializes
 * DML after stages 3 and 4. It can run before stage 6 and the playback service
 * are present. Reproduce the displaced stock instructions until both stage-6
 * initialization and the playback control signature are visible. */
.am33_2
.text
.global dml_boot_start,dml_boot_open,dml_boot_close,dml_boot_irq

.macro playback_after_boot target
 mov (0xa32de58c),d0
 btst 0x20,d0
 beq 1f
 mov (0xa0f98000),d0
 cmp signature,d0
 bne 1f
 jmp \target
1:
.endm

dml_boot_open:
 playback_after_boot dml_stock_open
 mov 0x98800348,a0
 jmp native_open_rest

dml_boot_close:
 playback_after_boot dml_stock_close
 mov 0x08000000,d2
 jmp native_close_rest

dml_boot_start:
 playback_after_boot dml_stock_start
 mov a0,a2
 cmp 0,a2
 beq .Lrefused
 jmp native_start_rest
.Lrefused:
 jmp native_start_refused

dml_boot_irq:
 playback_after_boot dml_irq_mode
 mov 0xffff,d0
 jmp native_irq_enable
