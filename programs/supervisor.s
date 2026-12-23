; supervisor.s - role-fluid supervisor/worker demo.
;
; Context 0 is the supervisor: it owns the UART command channel, monitors a
; heartbeat published by the worker in shared data memory, and hands control
; back to the UART bootloader if the worker stops responding. Context 1 is the
; worker: it increments the heartbeat counter until the supervisor pauses it.
;
; The bootloader hand-back uses IO_BOOT_REQ (0x4A4E5553). When the supervisor
; writes it, the bootloader pulls boot_hold high, holds both contexts in reset
; and accepts a new image over the same UART pins without an external reset.
; This replaces the whole image (both contexts), not the worker in isolation;
; the board stays powered and no external reset is needed.
;
; UART commands (one character each, CR/LF ignored):
;   S or s   reply "S <two hex digits of heartbeat low byte>\r\n"
;   P or p   set the worker pause flag, reply "P\r\n", then let the watchdog
;            expire and request the bootloader
;   other    ignored
;
; Shared dmem layout:
;   0x000 heartbeat    written by ctx1, read by ctx0
;   0x004 pause        written by ctx0 (1 = stop worker heartbeat)
;   0x008 ready magic  0x4A4E, published by ctx0 after clearing the mailbox
;   0x040 link scratch (saves r15 across nested calls)
;
; Worker heartbeat period is roughly 420 cycles. The supervisor polls UART
; with a 64-cycle timeout and declares a watchdog miss after 64 consecutive
; polls with no heartbeat change (about 6k cycles).

.equ SUP_HB,            0x000
.equ SUP_PAUSE,         0x004
.equ SUP_READY,         0x008
.equ SUP_SCRATCH,       0x040
.equ SUP_READY_MAGIC,   0x4A4E
.equ SUP_TIMEOUT,       64
.equ SUP_POLL_CYCLES,   64

        .org 0
ctx0:   CALL uart_init
        LI   r11, SUP_POLL_CYCLES
        SW   r0, SUP_HB(r0)
        SW   r0, SUP_PAUSE(r0)
        LI   r12, SUP_READY_MAGIC
        SW   r12, SUP_READY(r0)
        LI   r12, 0                  ; last heartbeat seen
        LI   r13, 0                  ; consecutive unchanged polls

sup_loop:
        CALL uart_rx_poll
        BEQ  r5, r0, sup_check_hb    ; timeout
        LI   r6, 1
        BNE  r5, r6, sup_check_hb    ; framing error: ignore
        LI   r6, 'S'
        BEQ  r4, r6, cmd_status
        LI   r6, 's'
        BEQ  r4, r6, cmd_status
        LI   r6, 'P'
        BEQ  r4, r6, cmd_pause
        LI   r6, 'p'
        BEQ  r4, r6, cmd_pause
        JMP  sup_check_hb

cmd_status:
        LI   r4, 'S'
        CALL uart_tx_byte
        LI   r4, ' '
        CALL uart_tx_byte
        LW   r4, SUP_HB(r0)
        ANDI r4, r4, 0xFF
        CALL print_hex_byte
        LI   r4, 13
        CALL uart_tx_byte
        LI   r4, 10
        CALL uart_tx_byte
        JMP  sup_check_hb

cmd_pause:
        LI   r4, 1
        SW   r4, SUP_PAUSE(r0)
        LI   r4, 'P'
        CALL uart_tx_byte
        LI   r4, 13
        CALL uart_tx_byte
        LI   r4, 10
        CALL uart_tx_byte
        JMP  sup_check_hb

sup_check_hb:
        LW   r14, SUP_HB(r0)
        BEQ  r14, r12, sup_same
        MOV  r12, r14
        LI   r13, 0
        JMP  sup_loop

sup_same:
        ADDI r13, r13, 1
        LI   r6, SUP_TIMEOUT
        BLT  r13, r6, sup_loop
        ; Watchdog expired: ask the bootloader to take over. The core is
        ; held in reset while the loader accepts a replacement image.
        LI32 r4, 0x4A4E5553
        SW   r4, IO_BOOT_REQ(r1)
sup_boot_wait:
        JMP  sup_boot_wait

; Print r4 as two uppercase hex digits. Saves the link register in dmem and
; uses r14 to preserve the byte across uart_tx_byte. Clobbers r4, r5, r14.
print_hex_byte:
        SW   r15, SUP_SCRATCH(r0)
        MOV  r14, r4
        SRLI r4, r14, 4
        CALL print_hex_nibble
        ANDI r4, r14, 15
        CALL print_hex_nibble
        LW   r15, SUP_SCRATCH(r0)
        RET

print_hex_nibble:
        LI   r5, 10
        BLT  r4, r5, phn_digit
        ADDI r4, r4, 55              ; 'A' - 10
        JMP  uart_tx_byte
phn_digit:
        ADDI r4, r4, 48              ; '0'
        JMP  uart_tx_byte

; ---- Context 1: supervised worker --------------------------------------
ctx1:   LI   r12, SUP_READY_MAGIC
ctx1_wait_ready:
        LW   r13, SUP_READY(r0)
        BNE  r13, r12, ctx1_wait_ready

ctx1_loop:
        LW   r4, SUP_PAUSE(r0)
        BNE  r4, r0, ctx1_loop       ; paused: stop heartbeating
        LW   r4, SUP_HB(r0)
        ADDI r4, r4, 1
        SW   r4, SUP_HB(r0)
        LI   r5, 100
ctx1_delay:
        ADDI r5, r5, -1
        BNE  r5, r0, ctx1_delay
        JMP  ctx1_loop

        .include "lib/uart.inc"
