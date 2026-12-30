; glitch_inject.s - fused-only 40 ns glitch injector (two contexts, one image).
;
; Context 0 is a small UART command shell. Context 1 is the fused partner.
; The host sends:
;
;   G <position> <width>     position >= 0 even, width >= 1 odd
;
; The shell reads IO_CYCLE (an even value on context 0's even slot), arms the
; shared absolute deadline T = CYCLE + 256 + position, and publishes both
; context deadlines through shared data memory:
;
;   context 0 WAITABS deadline: T            (even when position is even)
;   context 1 WAITABS deadline: T + width - 1 (even)
;
; On an even T, context 0's first slot at or after T is T, so it toggles pin 9
; at T. Context 1's first slot at or after T + width - 1 is T + width (odd),
; so it toggles the same pin again width cycles later. For width = 1 the two
; toggles are 40 ns apart (one 25 MHz cycle), inside an 80 ns window. A single
; context only issues every second cycle, so it cannot produce two toggles
; less than 80 ns apart.
;
; An odd position makes both WAITABS deadlines odd: context 1 fires first at
; T and context 0 fires at T + 1, flipping the firing order. The timing
; contract requires even WAITABS deadlines and rejects that case.
;
; Shared dmem layout (contexts own disjoint roles; one command in flight):
;   0x000 GM_CMD      0 idle, 1 glitch request
;   0x004 GM_POS      last position argument
;   0x008 GM_WIDTH    last width argument
;   0x00C GM_STATUS   0 idle, 2 context 1 fired
;   0x010 GM_READY    0x4A4E magic published by context 0
;   0x014 GM_DEAD0    context 0 absolute deadline T
;   0x018 GM_DEAD1    context 1 absolute deadline T + width - 1
;   0x0A0 GM_LINK     link scratch
;   0x500 GM_LINE[64] command line

.equ GM_CMD,          0x000
.equ GM_POS,          0x004
.equ GM_WIDTH,        0x008
.equ GM_STATUS,       0x00C
.equ GM_READY,        0x010
.equ GM_DEAD0,        0x014
.equ GM_DEAD1,        0x018
.equ GM_LINK,         0x0A0
.equ GM_LINE,         0x500
.equ GM_READY_MAGIC,  0x4A4E
.equ GM_MARGIN,       256
.equ GM_GLITCH_MASK,  0x0200        ; pin 9 (uo_out[1])

        .org 0
ctx0:   CALL uart_init
        SW   r0, GM_CMD(r0)
        SW   r0, GM_POS(r0)
        SW   r0, GM_WIDTH(r0)
        SW   r0, GM_STATUS(r0)
        SW   r0, GM_DEAD0(r0)
        SW   r0, GM_DEAD1(r0)
        LI   r6, GM_GLITCH_MASK
        SW   r6, IO_PIN_CLR(r1)      ; start low
        LI   r5, GM_READY_MAGIC
        SW   r5, GM_READY(r0)

read_line:
        LI   r13, 0                  ; line length
        LI   r14, GM_LINE
read_char:
        CALL uart_rx_byte            ; r4 = byte, r5 = 0 ok / 1 framing
        BNE  r5, r0, read_char
        LI   r5, 13
        BEQ  r4, r5, line_end
        LI   r5, 10
        BEQ  r4, r5, line_end
        LI   r5, 63
        BGE  r13, r5, read_char      ; ignore overflow characters
        ADD  r5, r14, r13
        SB   r4, 0(r5)
        ADDI r13, r13, 1
        JMP  read_char

line_end:
        BEQ  r13, r0, read_line      ; ignore the LF of a CRLF pair
        ADD  r5, r14, r13
        SB   r0, 0(r5)               ; NUL terminate

process_line:
        LI   r14, GM_LINE
skip_lead:
        LBU  r4, 0(r14)
        LI   r5, 32
        BNE  r4, r5, dispatch
        ADDI r14, r14, 1
        JMP  skip_lead

dispatch:
        BEQ  r4, r0, read_line
        LI   r5, 'G'
        BEQ  r4, r5, cmd_g
        LI   r5, 'g'
        BEQ  r4, r5, cmd_g
        JMP  cmd_error

cmd_error:
        LI   r4, 'E'
        CALL uart_tx_byte
        LI   r4, 'R'
        CALL uart_tx_byte
        LI   r4, 'R'
        CALL uart_tx_byte
        JMP  print_crlf

; ---- G <position> <width> ----------------------------------------------
cmd_g:
skip_g_token:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cmd_error
        LI   r5, 32
        BEQ  r4, r5, g_after_token
        ADDI r14, r14, 1
        JMP  skip_g_token

g_after_token:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cmd_error
        LI   r5, 32
        BNE  r4, r5, g_parse_pos_init
        ADDI r14, r14, 1
        JMP  g_after_token

g_parse_pos_init:
        LI   r11, 0                  ; position
g_parse_pos_loop:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cmd_error       ; missing width
        ADDI r5, r4, -48
        LI   r4, 10
        BLT  r5, r0, g_parse_pos_end
        BGE  r5, r4, g_parse_pos_end
        SLLI r4, r11, 3
        SLLI r6, r11, 1
        ADD  r11, r4, r6
        ADD  r11, r11, r5
        ADDI r14, r14, 1
        JMP  g_parse_pos_loop

g_parse_pos_end:
        LBU  r4, 0(r14)
        LI   r5, 32
        BNE  r4, r5, cmd_error
        ADDI r14, r14, 1

g_skip_width_space:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cmd_error
        LI   r5, 32
        BNE  r4, r5, g_parse_w_init
        ADDI r14, r14, 1
        JMP  g_skip_width_space

g_parse_w_init:
        LI   r12, 0                  ; width
g_parse_w_loop:
        LBU  r4, 0(r14)
        BEQ  r4, r0, g_parse_w_end
        ADDI r5, r4, -48
        LI   r6, 10
        BLT  r5, r0, g_parse_w_end
        BGE  r5, r6, g_parse_w_end
        SLLI r4, r12, 3
        SLLI r6, r12, 1
        ADD  r12, r4, r6
        ADD  r12, r12, r5
        ADDI r14, r14, 1
        JMP  g_parse_w_loop

g_parse_w_end:
        BEQ  r12, r0, cmd_error      ; width must be positive
        ANDI r5, r12, 1
        BEQ  r5, r0, cmd_error       ; width must be odd for the fused pair

        SW   r11, GM_POS(r0)
        SW   r12, GM_WIDTH(r0)
        LW   r13, IO_CYCLE(r1)       ; even value: context 0's slot
        ADDI r13, r13, GM_MARGIN     ; even margin
        ADD  r13, r13, r11           ; T = CYCLE + MARGIN + position
        SW   r13, GM_DEAD0(r0)
        ADD  r14, r13, r12
        ADDI r14, r14, -1            ; T + width - 1 (even for odd width)
        SW   r14, GM_DEAD1(r0)
        LI   r5, 1
        SW   r5, GM_CMD(r0)          ; release context 1
        LI   r11, GM_GLITCH_MASK
        WAITABS r13
        SW   r11, IO_PIN_XOR(r1)     ; first edge at T (context 0)
        LI   r4, 2
g_wait_done:
        LW   r5, GM_STATUS(r0)
        BNE  r5, r4, g_wait_done
        SW   r0, GM_STATUS(r0)
        LI   r4, 'O'
        CALL uart_tx_byte
        LI   r4, 'K'
        CALL uart_tx_byte
print_crlf:
        LI   r4, 13
        CALL uart_tx_byte
        LI   r4, 10
        CALL uart_tx_byte
        JMP  read_line

; ---- Context 1: fused partner ------------------------------------------
ctx1:   LI   r1, IO_BASE
        LI   r14, GM_READY_MAGIC
ctx1_wait_ready:
        LW   r5, GM_READY(r0)
        BNE  r5, r14, ctx1_wait_ready

ctx1_poll:
        LW   r4, GM_CMD(r0)
        BEQ  r4, r0, ctx1_poll
        LW   r6, GM_DEAD1(r0)        ; context 1 wake deadline
        LI   r11, GM_GLITCH_MASK
        WAITABS r6
        SW   r11, IO_PIN_XOR(r1)     ; second edge at T + width (context 1)
        LI   r5, 2
        SW   r5, GM_STATUS(r0)
        SW   r0, GM_CMD(r0)
        JMP  ctx1_poll

        .include "lib/uart.inc"
