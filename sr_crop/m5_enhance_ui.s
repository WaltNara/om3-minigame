/* E147 JPEG Edit string entry. All other strings use the existing lookup. */
.am33_2
.include "m5_trace_macros.inc"
.include "m5_enhance_events.inc"
.text
.global m5_enhance_string,m5_enhance_command,m5_enhance_draw_bar
.global m5_enhance_wizard,m5_enhance_phase
.global m5_enhance_paint,m5_enhance_close_busy,m5_enhance_job
.global m5_enhance_gui_progress
.global m5_enhance_check_edit,m5_enhance_finish_submit
.global m5_enhance_lookup_action,m5_enhance_open_action
.global m5_enhance_group_select,m5_enhance_group_availability
.global m5_enhance_confirm_no
.global m5_enhance_prepare_save,m5_enhance_crop_size,m5_enhance_resize

.equ mailbox,0xa0355000
.equ enhance_action,0x7f0b
.equ active_wizard,0x6037eeec
.equ trim_busy_vtable,0x61649018
.equ layer1_front,0x62b77c74
.equ layer1_back,0x62b77c84
.equ bar_x,300
.equ bar_y,326
.equ bar_w,300
.equ bar_h,14

/* The JPEG Edit group dispatches OK by slot, independently of the strings.
 * This entry runs in the stock dispatcher's already allocated stack frame. */
m5_enhance_group_select:
 movbu (1620,a0),d1
 cmp 3,d1
 bcs .Lgroup_dispatch
 add -1,d1
.Lgroup_dispatch:
 clr d0
 jmp jpeg_select_continue

/* The application already gives each displayed action its own status.
 * Give only the private action the same eligibility as Crop. */
m5_enhance_group_availability:
 add 174,d3
 mov d3,a0
 movhu (4,a0),d1
 movhu d1,(6,a0)
 add 1624,a2
 jmp jpeg_availability_continue

m5_enhance_string:
 cmp 0x7f0a,d0
 bne .Lstock
 m5_trace_save
 mov (4,sp),d1
 mov 4,d0
 clr d2
 call m5_trace,[],4
 m5_trace_restore
 mov .Lname,a0
 ret [d2],8
.Lstock:
.ifdef games_chain
 jmp stock_string
.else
 mov d0,d2
 movbu (0x6036f980),d0
 jmp stock_string_continue
.endif

/* Private play-image command. a2 is the queue-owned request. The stock
 * dispatcher handles the result and returns it to the requesting task. */
m5_enhance_command:
 m5_trace_save
 mov 1,d0
 mov 22,d1
 clr d2
 call m5_trace,[],4
 m5_trace_restore
 mov a2,a0
 call enhance_worker,[d2,d3,a2,a3],160
 jmp image_reply

/* Other edit types select different commands in the stock submit routine.
 * Reject them before allocating a request. Same frame as the crop adapter. */
m5_enhance_check_edit:
 cmp 0,a0
 beq .Linvalid_edit
 cmp 0,a1
 beq .Linvalid_edit
 cmp 0,d1
 beq .Linvalid_edit
 m5_trace_save
 mov d1,a2
 movhu (12,a2),d2
 mov 2,d0
 call m5_trace,[],4
 m5_trace_restore
 mov d1,a2
 movhu (12,a2),d2
 cmp 7,d2
 beq .Lcrop_edit
.Linvalid_edit:
 mov 0x3901,d0
 ret [d2,d3,a2,a3],92
.Lcrop_edit:
 jmp enhance_adapter_body

/* Stock event 443 passes the queue token, issuing API and timeout to
 * this waiter. Zero is success only after a matching completion. */
m5_enhance_finish_submit:
 m5_trace_save
 mov 3,d0
 clr d1
 mov (4,sp),d2
 call m5_trace,[],4
 m5_trace_restore
 mov d0,d1
 and 0xf000ffff,d1
 cmp 0xf0000000,d1
 bne .Linvalid_edit
 mov 0x60431820,a0
 mov -1,d1
 call stock_wait_result,[d2,d3,a2,a3],60
 ret [d2,d3,a2,a3],92

/* The JPEG Edit selection code checks the wizard type before it opens it.
 * Use Crop's type, while preserving the selected action in a3 for the factory. */
m5_enhance_lookup_action:
 m5_trace_save
 mov 8,d0
 mov (4,sp),d1
 clr d2
 call m5_trace,[],4
 m5_trace_restore
 cmp enhance_action,d0
 bne .Llookup_action
 mov 62,d0
.Llookup_action:
 jmp stock_action_type

/* Replay the selection site's virtual call. After the private action has
 * reached the factory, record Crop's ID in the stock wizard history. */
m5_enhance_open_action:
 m5_trace_save
 mov 9,d0
 mov a3,d1
 clr d2
 call m5_trace,[],4
 m5_trace_restore
 mov a3,d0
 mov (a0),a1
 mov (a1),a1
 calls (a1)
 cmp enhance_action,a3
 bne .Lopened_action
 mov 62,a3
.Lopened_action:
 jmp open_action_continue

/* A separate row enters the shared picker. Stock Crop always clears Enhance
 * admission. A cancel or unrelated wizard entry also clears it. */
m5_enhance_wizard:
 m5_trace_save
 mov 10,d0
 mov (4,sp),d1
 mov (8,sp),d2
 call m5_trace,[],4
 m5_trace_restore
 add -4,sp
 mov d1,(sp)
 exthu d0
 cmp enhance_action,d0
 bne .Ladvance
 mov 1,d1
 mov 62,d0
 bra .Lwizard
.Ladvance:
 mov (m5_enhance_phase),d1
 cmp 80,d0
 bne .Lprocess
 cmp 1,d1
 beq .Lnext
 bra .Lunrelated
.Lprocess:
 cmp 81,d0
 bne .Lunrelated
 cmp 2,d1
 bne .Lunrelated
 mov (mailbox+4),d0
 inc d0
 bne .Lremember_job
 inc d0
.Lremember_job:
 mov d0,(m5_enhance_job)
 mov -1,d0
 mov d0,(last_percent)
 mov 81,d0
.Lnext:
 inc d1
 bra .Lwizard
.Lunrelated:
 clr d1
.Lwizard:
 mov d1,(m5_enhance_phase)
 mov (sp),d1
 add 4,sp
 movm [d2,d3,a2],(sp)
 add -8,sp
 jmp wizard_continue

m5_enhance_close_busy:
 m5_trace_save
 mov 13,d0
 clr d1
 clr d2
 call m5_trace,[],4
 m5_trace_restore
 clr d0
 mov d0,(m5_enhance_phase)
 mov d0,(m5_enhance_job)
 /* The next shared paint erases the overlay if it is still present. */
 jmp stock_close_busy

/* The confirmation's OK handler can dismiss No without another factory call. */
m5_enhance_confirm_no:
 movbu (1620,a0),d1
 cmp 0,d1
 beq .Lkeep_wizard
 mov (m5_enhance_phase),d0
 cmp 2,d0
 bne .Lkeep_wizard
 clr d0
 mov d0,(m5_enhance_phase)
 mov d0,(m5_enhance_job)
.Lkeep_wizard:
 jmp stock_confirm_ok

/* Stock iterates its own crop presets. For Enhance, pass over presets
 * whose doubled dimensions exceed the source or the supported pixel pool. */
m5_enhance_crop_size:
 mov (m5_enhance_phase),d1
 cmp 1,d1
 bne .Lstock_crop_size
 cmp d3,d2
 bcs .Lskip_crop_size
 cmp 2592,d2
 bhi .Lskip_crop_size
 cmp 1944,d3
 bhi .Lskip_crop_size
 movhu (a2),d0
 lsr 1,d0
 cmp d0,d2
 bhi .Lskip_crop_size
 movhu (a3),d0
 lsr 1,d0
 cmp d0,d3
 bhi .Lskip_crop_size
.Lstock_crop_size:
 movhu (a2),d0
 cmp d0,d2
 bne .Lcrop_size_next
 jmp stock_crop_size_equal
.Lcrop_size_next:
 jmp stock_crop_size_more
.Lskip_crop_size:
 jmp stock_crop_size_reject

/* The native dial handler has moved the preset index and saved the old one.
 * Native JPEG Trim's source-size table can offer only one size under the SR
 * cap. Use the same dimensions with private Enhance admission so the dial
 * also reaches the smaller sizes. The native handler updates the rectangle. */
m5_enhance_resize:
 call .Lresize_preset,[d2,d3,a2,a3],36
 jmp stock_resize_continue
.Lresize_preset:
 mov (m5_enhance_phase),d1
 cmp 1,d1
 bne .Lnative_resize
 mov a0,a3
 mov (1432,a3),d3
 mov 1,d2
 cmp 1,d0
 beq .Ltry_resize
 mov -1,d2
.Ltry_resize:
 cmp 1,d3
 bcs .Lresize_limit
 cmp 8,d3
 bhi .Lresize_limit
 /* Preset 7 uses a size mode outside the stock JPEG Trim whitelist. */
 cmp 7,d3
 beq .Lnext_resize
 mov d3,d1
 asl 3,d1
 mov stock_crop_presets,a0
 mov d1,a1
 add a1,a0
 movhu (a0),d1
 movhu (1426,a3),d0
 lsr 1,d0
 cmp d0,d1
 bhi .Lnext_resize
 movhu (2,a0),d1
 movhu (1428,a3),d0
 lsr 1,d0
 cmp d0,d1
 bhi .Lnext_resize
 mov d3,(1432,a3)
 movhu (a0),d1
 movhu d1,(1486,a3)
 movhu (2,a0),d1
 movhu d1,(1488,a3)
 clr d0
 ret [d2,d3,a2,a3],36
.Lnext_resize:
 add d2,d3
 bra .Ltry_resize
.Lresize_limit:
 mov 1,d0
 ret [d2,d3,a2,a3],36
.Lnative_resize:
 jmp stock_search_crop_size

/* Confirmed Trim save, just before the encoder asks for the edit handle.
 * The stock guard and its error path still run. a2 points to the width and
 * height of the eventual JPEG request in the stock callback frame. */
m5_enhance_prepare_save:
 call stock_trim_save_guard,[d2,a2],24
 mov (a3),d1
 cmp 0x60f020b0,d1
 bne .Lsave_guard_done
 mov (m5_enhance_phase),d1
 cmp 3,d1
 beq .Lverify_save
 /* Dismissing Busy before the queued Enhance save reaches this callback
  * must not convert the pending transaction into an ordinary crop. */
 mov (enhance_async_active),d1
 cmp 0,d1
 beq .Lsave_guard_done
 mov 0x3901,d0
 jmp trim_save_continue
.Lverify_save:
 cmp 0,d0
 bne .Lsave_guard_rejected
 mov (1512,a3),d1
 cmp 71,d1
 bne .Lwrong_save_state
 m5_trace_save
 mov 14,d0
 movhu (1474,a3),d1
 movhu (1476,a3),d2
 call m5_trace,[],4
 m5_trace_restore
 call .Lrender_confirmed_crop,[d2,d3,a2,a3],104
 m5_trace_save
 mov 15,d0
 mov (4,sp),d1
 clr d2
 call m5_trace,[],4
 m5_trace_restore
 cmp 0,d0
 bne .Ldump_save_failure
.Lsave_guard_done:
 jmp trim_save_continue
.Lwrong_save_state:
 m5_trace_save
 mov 16,d0
 mov (8,sp),d2
 mov 2,d1
 call m5_trace,[],4
 m5_trace_restore
 mov 0x3901,d0
 bra .Ldump_save_failure
.Lsave_guard_rejected:
 m5_trace_save
 mov 16,d0
 mov (4,sp),d2
 mov 1,d1
 call m5_trace,[],4
 m5_trace_restore
.Ldump_save_failure:
 /* This path runs before JPEG recorder submission, outside the GUI task. */
 m5_trace_save
 call dump_trace,[d2,d3,a2,a3],36
 m5_trace_restore
 jmp trim_save_continue

/* The Trim component stores x, y, width, height in sensor coordinates.
 * getTrimmingInfo builds the picker center from this same rectangle.
 * Request a crop on the original image handle and commit to the same edit
 * handle the stock save callback will submit to PlayImage command 144. */
.Lrender_confirmed_crop:
 mov (1032,a3),a0
 mov a0,(56,sp)
 call stock_source_handle,[a2],20
 cmp 0,d0
 beq .Lsave_failed
 mov d0,(24,sp)
 mov (56,sp),a0
 clr d0
 call stock_edit_handle,[d2,d3,a2,a3],28
 cmp 0,d0
 beq .Lsave_failed
 mov (24,sp),d1
 cmp d0,d1
 beq .Lsave_failed
 mov d0,(28,sp)
 movhu (1478,a3),d2
 movhu (1480,a3),d3
 m5_trace_save
 mov 17,d0
 mov d2,d1
 mov d3,d2
 call m5_trace,[],4
 m5_trace_restore
 cmp 0,d2
 beq .Lsave_failed
 cmp 0,d3
 beq .Lsave_failed
 cmp d3,d2
 bcs .Lsave_failed
 cmp 2592,d2
 bhi .Lsave_failed
 cmp 1944,d3
 bhi .Lsave_failed
 movhu d2,(38,sp)
 movhu d3,(40,sp)
 movhu (1474,a3),d0
 movhu d0,(42,sp)
 movhu (1476,a3),d0
 movhu d0,(44,sp)
 movhu d2,(46,sp)
 movhu d3,(48,sp)
 clr d0
 mov d0,(32,sp)
 mov d0,(52,sp)
 movhu d0,(36,sp)
 movhu d0,(50,sp)
 mov d0,(64,sp)
 mov d0,(68,sp)
 mov d0,(72,sp)
 mov 7,d0
 mov d0,(76,sp)

 /* The native save-start check already admitted the doubled size. */
 add d2,d2
 add d3,d3
 mov sp,a0
 add 24,a0
 mov sp,a1
 add 64,a1
 call enhance_submit,[d2,d3,a2,a3],84
 mov d0,d1
 and 0xf000ffff,d1
 cmp 0xf0000000,d1
 bne .Lsave_failed
 mov 0x60431820,a0
 mov -1,d1
 call stock_wait_result,[d2,d3,a2,a3],60
 cmp 0,d0
 bne .Lsave_failed
 movhu d2,(a2)
 movhu d3,(2,a2)
 bra .Lrender_return
.Lsave_failed:
 mov 0x3901,d0
.Lrender_return:
 ret [d2,d3,a2,a3],104

/* The real OXF event starts at sp+396. Its scalar payload is at +12.
 * The receive call does not return that payload in d1. */
m5_enhance_gui_progress:
 cmp enhance_progress_event,d0
 beq .Lenhance_event
 cmp enhance_finished_event,d0
 beq .Lenhance_event
 cmp 0x9abb,d0
 bne .Lstock_message
 /* The stock rejection can dismiss the cached Busy screen without its
  * destructor. Erase our rectangle before the stock transition paints. */
 movm [other],(sp)
 movm [d2,d3,a2,a3],(sp)
 add -16,sp
 mov (m5_enhance_phase),d0
 cmp 3,d0
 bne .Lstock_dismiss_done
 call .Lfinish_bar,[],4
.Lstock_dismiss_done:
 add 16,sp
 movm (sp),[d2,d3,a2,a3]
 movm (sp),[other]
 mov 0x9abb,d0
.Lstock_message:
.ifdef games_chain
 jmp games_gui
.else
 call stock_gui_trace,[],4
 jmp gui_continue
.endif

.Lenhance_event:
 mov (408,sp),d1
 cmp 0,d1
 beq .Levent_consumed
 mov (m5_enhance_job),a0
 cmp a0,d1
 bne .Levent_consumed
 movm [other],(sp)
 movm [d2,d3,a2,a3],(sp)
 add -16,sp
 cmp enhance_finished_event,d0
 bne .Lupdate_bar
 call .Lfinish_bar,[],4
 bra .Levent_done
.Lupdate_bar:
 call .Lactive_trim_busy,[],4
 cmp 0,d0
 beq .Levent_done
 mov (m5_enhance_job),d0
 call enhance_percent,[],4
 cmp 0,d0
 blt .Levent_done
 mov (last_percent),d1
 cmp d1,d0
 beq .Levent_done
 call .Lcommit_bar,[d2],8
.Levent_done:
 add 16,sp
 movm (sp),[d2,d3,a2,a3]
 movm (sp),[other]
.Levent_consumed:
 jmp gui_next

.Lfinish_bar:
 clr d0
 mov d0,(m5_enhance_phase)
 mov d0,(m5_enhance_job)
 mov (last_percent),d0
 cmp 0,d0
 blt .Lfinish_return
 mov -1,d0
 call .Lcommit_bar,[d2],8
.Lfinish_return:
 ret [],4

/* Standalone progress and teardown run outside the stock paint pass. */
.Lcommit_bar:
 mov d0,d2
 call stock_begin_paint,[],4
 mov d2,d0
 call paint_bar_surfaces,[d2],8
 call stock_end_paint,[],4
 clr d0
 call update_display,[d2,a2],92
 ret [d2],8

/* Extend the camera's paint pass before it submits the frame. The two
 * layer-1 records are the existing E147 double-buffered OSD surfaces. */
m5_enhance_paint:
 m5_trace_save
 mov 12,d0
 clr d1
 mov (m5_enhance_phase),d2
 call m5_trace,[],4
 m5_trace_restore
 movm [other],(sp)
 movm [d2,d3,a2,a3],(sp)
 add -16,sp
 call .Lactive_trim_busy,[],4
 cmp 0,d0
 beq .Lpaint_inactive
 mov (m5_enhance_job),d0
 call enhance_percent,[],4
 cmp 0,d0
 bge .Lpaint_value
 clr d0
.Lpaint_value:
 call paint_bar_surfaces,[d2],8
 bra .Lpaint_done
.Lpaint_inactive:
 mov (last_percent),d0
 cmp 0,d0
 blt .Lpaint_done
 mov -1,d0
 call paint_bar_surfaces,[d2],8
.Lpaint_done:
 add 16,sp
 movm (sp),[d2,d3,a2,a3]
 movm (sp),[other]
.ifdef games_chain
 /* The Games paint hook keeps the stock frame and calls the stock paint
  * finale itself, so handing over after our own frame is restored runs both
  * passes exactly once each. */
 jmp games_render
.else
 call stock_end_paint,[],4
 jmp paint_continue
.endif

/* The shared paint callback also runs during shooting and ordinary playback. */
.Lactive_trim_busy:
 mov (m5_enhance_phase),d0
 cmp 3,d0
 bne .Lno_active_trim_busy
 mov (active_wizard),a0
 cmp 0,a0
 beq .Lno_active_trim_busy
 mov (a0),d0
 cmp trim_busy_vtable,d0
 beq .Lactive_trim_busy_return
.Lno_active_trim_busy:
 clr d0
.Lactive_trim_busy_return:
 ret [],4

paint_bar_surfaces:
 mov d0,(last_percent)
 mov d0,d2
 mov layer1_front,a0
 call m5_enhance_draw_bar,[d2,a2],16
 mov d2,d0
 mov layer1_back,a0
 call m5_enhance_draw_bar,[d2,a2],16
 ret [d2],8

/* Called in the Enhance Busy screen's paint pass. a0 is that screen's
 * layer-1 OSD record and d0 is the percent to display. The colours come
 * from its stock palette. The caller commits the screen once. */
m5_enhance_draw_bar:
 cmp 100,d0
 ble .Lvalid_percent
 ret [d2,a2],16
.Lvalid_percent:
 cmp 0,a0
 beq .Ldraw_return
 add -16,sp
 mov a0,a2
 mov d0,d2
 mov 1,d0
 mov d0,(12,sp)
 mov bar_h,d0
 mov d0,(4,sp)
 cmp 0,d2
 bge .Ldraw_frame
 /* Stock playback clears layer 1 with GPI rectangle colour 255. */
 mov 255,d0
 mov d0,(8,sp)
 bra .Loutline
.Ldraw_frame:
 mov 13,d0
 mov d0,(8,sp)
.Loutline:
 mov bar_x,d0
 mov bar_y,d1
 mov bar_w,a1
 call draw_rect,[d2,d3,a2,a3],92
 cmp 0,d2
 blt .Ldraw_done
 mov 10,d0
 mov d0,(4,sp)
 mov 33,d0
 mov d0,(8,sp)
 mov 302,d0
 mov 328,d1
 mov a2,a0
 mov 296,a1
 call draw_rect,[d2,d3,a2,a3],92
 mov 296,d1
 mulu d1,d2
 mov 100,d1
 ext d2
 div d1,d2
 cmp 0,d2
 beq .Ldraw_done
 mov 16,d0
 mov d0,(8,sp)
 mov 302,d0
 mov 328,d1
 mov a2,a0
 mov d2,a1
 call draw_rect,[d2,d3,a2,a3],92
.Ldraw_done:
 add 16,sp
.Ldraw_return:
 ret [d2,a2],16

.balign 2
.Lname:
 .short 'E','n','h','a','n','c','e',' ','2',0x00d7,0
.balign 4
m5_enhance_phase:
 .long 0
m5_enhance_job:
 .long 0
last_percent:
 .long -1
