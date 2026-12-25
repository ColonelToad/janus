; role_handoff.s - live, symmetric role handoff in one loaded image.
;
; Both contexts contain the same shell and data roles. Initially context 0 is
; the UART command shell and context 1 is the timing-critical capture data
; plane. A CAPM <n> command captures n samples with a migration after n/2:
; the old data context stores the first half, then the old shell stores the
; second half, after which the two contexts have swapped roles. A second CAPM
; swaps them back, all without reset, reflash or a new image.
;
; Commands (terminated by CR or LF):
;   PING                 -> "PONG\r\n"
;   WHO                  -> "I 0\r\n" or "I 1\r\n" (hardware IO_CTX_ID)
;   CAP <n>              -> "C <hex pin samples>\r\n" (1 <= n <= 256)
;   CAPM <n>             -> "C <hex pin samples>\r\n" (even 2 <= n <= 256)
;                           captures n/2 samples, swaps roles, n/2 more
;
; Shared dmem layout:
;   0x000 cmd         0 = idle, 2 = CAP, 3 = CAPM
;   0x004 arg         sample count n
;   0x008 status      0 = busy, 1 = done
;   0x00C ready magic 0x4A4E (published by ctx0 at boot)
;   0x010 start       first sample-cycle target S for CAPM (or last CAP start)
;   0x014 stride      10 cycles between samples
;   0x018 split       n/2 for CAPM
;   0x0A0 link scratch (used by print_hex_byte)
;   0x100 cap_buf[256] words (32-bit PIN_IN snapshots)
;   0x500 line_buf[64] bytes
;
; Timeline for CAPM <n>, with S the target cycle for the initial data
; context's first LW PIN_IN:
;   * Shell reads IO_CYCLE = C and publishes S = C + 401. The odd constant
;     flips parity, so S is on the data context's issue slot. The margin lets
;     both contexts arm their WAITABS with no effect on parity.
;   * Data context captures samples 0..split-1 at S, S+10, ... storing at
;     S+2, S+12, ... (the five-instruction loop occupies 10 cycles).
;   * Shell captures samples split..n-1 starting at S+41, storing at
;     S+43, S+53, ... The +41 is one cycle after the nominal S+40 because
;     S+40 belongs to the old data context; the context switch costs a
;     deterministic +1 cycle phase step. Store offsets from the first store
;     are [0,10,20,30,41,51,61,71] for n=8.
;   * Old data context then re-initializes UART, waits for status=1, prints
;     the full response and enters the shell loop. Old shell context sets
;     status=1, clears cmd and enters the data loop.

.equ RH_CMD,          0x000
.equ RH_ARG,          0x004
.equ RH_STATUS,       0x008
.equ RH_READY,        0x00C
.equ RH_START,        0x010
.equ RH_STRIDE,       0x014
.equ RH_SPLIT,        0x018
.equ RH_LINK_SCRATCH, 0x0A0
.equ RH_CAP_BUF,      0x100
.equ RH_LINE,         0x500
.equ RH_READY_MAGIC,  0x4A4E
.equ RH_HANDOFF_MARGIN, 401

        .org 0
ctx0:   CALL uart_init
        SW   r0, RH_CMD(r0)
        SW   r0, RH_ARG(r0)
        SW   r0, RH_STATUS(r0)
        SW   r0, RH_START(r0)
        SW   r0, RH_SPLIT(r0)
        LI   r5, 10
        SW   r5, RH_STRIDE(r0)
        LI   r5, RH_READY_MAGIC
        SW   r5, RH_READY(r0)

read_line:
        LI   r13, 0                  ; line length
        LI   r14, RH_LINE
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
        LI   r14, RH_LINE
skip_lead:
        LBU  r4, 0(r14)
        LI   r5, 32
        BNE  r4, r5, dispatch
        ADDI r14, r14, 1
        JMP  skip_lead

dispatch:
        BEQ  r4, r0, read_line
        LI   r5, 'P'
        BEQ  r4, r5, cmd_ping
        LI   r5, 'p'
        BEQ  r4, r5, cmd_ping
        LI   r5, 'W'
        BEQ  r4, r5, cmd_who
        LI   r5, 'w'
        BEQ  r4, r5, cmd_who
        LI   r5, 'C'
        BEQ  r4, r5, cmd_c
        LI   r5, 'c'
        BEQ  r4, r5, cmd_c
        JMP  cmd_error

cmd_ping:
        LI   r4, 'P'
        CALL uart_tx_byte
        LI   r4, 'O'
        CALL uart_tx_byte
        LI   r4, 'N'
        CALL uart_tx_byte
        LI   r4, 'G'
        CALL uart_tx_byte
        JMP  print_crlf

cmd_who:
        LI   r4, 'I'
        CALL uart_tx_byte
        LI   r4, ' '
        CALL uart_tx_byte
        LW   r4, IO_CTX_ID(r1)
        ADDI r4, r4, 48              ; '0' + context id
        CALL uart_tx_byte
        JMP  print_crlf

cmd_error:
        LI   r4, 'E'
        CALL uart_tx_byte
        LI   r4, 'R'
        CALL uart_tx_byte
        LI   r4, 'R'
        CALL uart_tx_byte
        JMP  print_crlf

cmd_c:
        LBU  r4, 3(r14)              ; 'C' + 'A' + 'P' + ('M' for CAPM)
        LI   r5, 'M'
        BEQ  r4, r5, cmd_capm
        LI   r5, 'm'
        BEQ  r4, r5, cmd_capm
        JMP  cmd_cap

; ---- CAP <n> -----------------------------------------------------------
cmd_cap:
skip_cap_token:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cmd_error
        LI   r5, 32
        BEQ  r4, r5, cap_after_token
        ADDI r14, r14, 1
        JMP  skip_cap_token

cap_after_token:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cmd_error
        LI   r5, 32
        BNE  r4, r5, cap_parse_init
        ADDI r14, r14, 1
        JMP  cap_after_token

cap_parse_init:
        LI   r13, 0
cap_parse_loop:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cap_parse_end
        ADDI r5, r4, -48
        LI   r4, 10
        BGE  r5, r4, cap_parse_end   ; stop at first non-digit (e.g. space)
        SLLI r4, r13, 3              ; count * 10 = (count<<3) + (count<<1)
        SLLI r6, r13, 1
        ADD  r13, r4, r6
        ADD  r13, r13, r5
        ADDI r14, r14, 1
        JMP  cap_parse_loop
cap_parse_end:
        BEQ  r13, r0, cmd_error
        LI   r4, 256
        BLT  r4, r13, cmd_error      ; n > 256
        SW   r13, RH_ARG(r0)
        SW   r0, RH_STATUS(r0)
        LI   r4, 2
        SW   r4, RH_CMD(r0)
wait_cap:
        LW   r4, RH_STATUS(r0)
        BEQ  r4, r0, wait_cap
        JMP  print_cap_response

; ---- CAPM <n> ----------------------------------------------------------
cmd_capm:
skip_capm_token:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cmd_error
        LI   r5, 32
        BEQ  r4, r5, capm_after_token
        ADDI r14, r14, 1
        JMP  skip_capm_token

capm_after_token:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cmd_error
        LI   r5, 32
        BNE  r4, r5, capm_parse_init
        ADDI r14, r14, 1
        JMP  capm_after_token

capm_parse_init:
        LI   r13, 0
capm_parse_loop:
        LBU  r4, 0(r14)
        BEQ  r4, r0, capm_parse_end
        ADDI r5, r4, -48
        LI   r4, 10
        BGE  r5, r4, capm_parse_end
        SLLI r4, r13, 3
        SLLI r6, r13, 1
        ADD  r13, r4, r6
        ADD  r13, r13, r5
        ADDI r14, r14, 1
        JMP  capm_parse_loop
capm_parse_end:
        BEQ  r13, r0, cmd_error
        LI   r4, 256
        BLT  r4, r13, cmd_error
        ANDI r5, r13, 1
        BNE  r5, r0, cmd_error       ; CAPM requires an even count
        SRLI r6, r13, 1              ; split = n / 2
        SW   r13, RH_ARG(r0)
        SW   r6, RH_SPLIT(r0)
        LW   r13, IO_CYCLE(r1)       ; C on this shell context's slot
        ADDI r13, r13, RH_HANDOFF_MARGIN
        SW   r13, RH_START(r0)       ; S on the data context's slot
        SW   r0, RH_STATUS(r0)
        LI   r5, 3
        SW   r5, RH_CMD(r0)
        ; Prepare this (old shell) context's second half of the capture.
        LI   r11, RH_CAP_BUF
        SLLI r5, r6, 2
        ADD  r11, r11, r5            ; buffer + 4*split
        MOV  r12, r6                 ; count = split
        ADDI r14, r13, 41            ; first sample at S+41 (+1 parity step)
        WAITABS r14
capm_second_loop:
        LW   r5, IO_PIN_IN(r1)
        SW   r5, 0(r11)
        ADDI r11, r11, 4
        ADDI r12, r12, -1
        BNE  r12, r0, capm_second_loop
        ; Old shell is now the data role.
        LI   r5, 1
        SW   r5, RH_STATUS(r0)
        SW   r0, RH_CMD(r0)
        JMP  data_loop

print_cap_response:
        LI   r4, 'C'
        CALL uart_tx_byte
        LI   r4, ' '
        CALL uart_tx_byte
        LW   r14, RH_ARG(r0)
        LI   r11, RH_CAP_BUF
print_cap_loop:
        BEQ  r14, r0, print_crlf
        LW   r4, 0(r11)
        ANDI r4, r4, 0xFF
        CALL print_hex_byte
        ADDI r11, r11, 4
        ADDI r14, r14, -1
        JMP  print_cap_loop

print_crlf:
        LI   r4, 13
        CALL uart_tx_byte
        LI   r4, 10
        CALL uart_tx_byte
        JMP  read_line

; Print r4 as two uppercase hex characters. Clobbers r4, r5, r6 and r12;
; preserves r11 and r14 (the print loops keep their pointer and count there).
print_hex_byte:
        SW   r15, RH_LINK_SCRATCH(r0)
        MOV  r12, r4
        SRLI r4, r12, 4
        CALL print_hex_nibble
        ANDI r4, r12, 15
        CALL print_hex_nibble
        LW   r15, RH_LINK_SCRATCH(r0)
        RET

print_hex_nibble:
        LI   r5, 10
        BLT  r4, r5, phn_digit
        ADDI r4, r4, 55              ; 'A' - 10
        JMP  uart_tx_byte
phn_digit:
        ADDI r4, r4, 48              ; '0'
        JMP  uart_tx_byte

; ---- Data role (initial context 1, later whichever context lost shell) ---
ctx1:   LI   r1, IO_BASE
        LI   r4, RH_READY_MAGIC
ctx1_wait_ready:
        LW   r5, RH_READY(r0)
        BNE  r5, r4, ctx1_wait_ready

data_loop:
        LW   r4, RH_CMD(r0)
        BEQ  r4, r0, data_loop
        LI   r5, 2
        BEQ  r4, r5, do_cap
        LI   r5, 3
        BEQ  r4, r5, do_capm_data
        LI   r5, 2
        SW   r5, RH_STATUS(r0)
        SW   r0, RH_CMD(r0)
        JMP  data_loop

do_cap:
        LW   r12, RH_ARG(r0)
        LI   r10, RH_CAP_BUF
        LW   r13, IO_CYCLE(r1)
        SW   r13, RH_START(r0)
cap_loop:
        LW   r5, IO_PIN_IN(r1)
        SW   r5, 0(r10)
        ADDI r10, r10, 4
        ADDI r12, r12, -1
        BNE  r12, r0, cap_loop
        LI   r5, 1
        SW   r5, RH_STATUS(r0)
        SW   r0, RH_CMD(r0)
        JMP  data_loop

do_capm_data:
        LW   r6, RH_SPLIT(r0)
        LW   r13, RH_START(r0)
        LI   r10, RH_CAP_BUF
        MOV  r12, r6
        WAITABS r13
capm_first_loop:
        LW   r5, IO_PIN_IN(r1)
        SW   r5, 0(r10)
        ADDI r10, r10, 4
        ADDI r12, r12, -1
        BNE  r12, r0, capm_first_loop
        ; Old data becomes the shell: initialize UART, wait for the second
        ; half, then print the response and enter the command loop.
        CALL uart_init
wait_capm_done:
        LW   r4, RH_STATUS(r0)
        BEQ  r4, r0, wait_capm_done
        JMP  print_cap_response

        .include "lib/uart.inc"
