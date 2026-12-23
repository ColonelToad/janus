; workbench.s - role-fluid workbench demo (context 0 control, context 1 data).
;
; Context 0 is the command plane: it reads line-based ASCII commands over UART
; (pins 0/8), parses them, and writes requests into shared data memory.
; Context 1 is the timing-critical data plane: it waits for requests, executes
; software SPI transfers or captures PIN_IN samples, and publishes results.
;
; Commands (terminated by CR or LF):
;   PING                 -> "PONG\r\n"
;   SPI.W <hex bytes>    -> "S <hex MISO bytes>\r\n" (also accepts SPI)
;   CAP <n>              -> "C <hex pin samples>\r\n" (1 <= n <= 256)
;
; Shared dmem layout:
;   0x000 cmd         0 = idle, 1 = SPI transfer, 2 = capture
;   0x004 arg0        byte count for SPI or sample count for CAP
;   0x008 status      0 = busy, 1 = done, 2 = unknown command
;   0x00C ready magic 0x4A4E (published by ctx0 after mailbox init)
;   0x010 cap_start   cycle counter read just before the capture loop
;   0x014 cap_stride  cycles between samples (10)
;   0x020 spi_tx[32]
;   0x040 spi_rx[32]
;   0x0A0 link scratch (used by print_hex_byte)
;   0x100 cap_buf[256] words (32-bit PIN_IN snapshots)
;   0x500 line_buf[64] bytes
;
; Capture samples every 10 cycles (2.5 Msps at 25 MHz, uniform because the
; loop is five instructions on one context's two-cycle issue slot). 256
; samples therefore cover 102.4 us, enough for a full UART frame or several
; SPI/I2C bytes.  The sample stored is the raw PIN_IN value; sample i was
; issued at cap_start + 4 + 10*i on the ISS and sees the RTL input two cycles
; earlier through the input synchroniser.

.equ WB_CMD,         0x000
.equ WB_ARG,         0x004
.equ WB_STATUS,      0x008
.equ WB_READY,       0x00C
.equ WB_CAP_START,   0x010
.equ WB_CAP_STRIDE,  0x014
.equ WB_SPI_TX,      0x020
.equ WB_SPI_RX,      0x040
.equ WB_LINK_SCRATCH, 0x0A0
.equ WB_CAP_BUF,     0x100
.equ WB_LINE,        0x500
.equ WB_READY_MAGIC, 0x4A4E

        .org 0
ctx0:   CALL uart_init
        SW   r0, WB_CMD(r0)
        SW   r0, WB_ARG(r0)
        SW   r0, WB_STATUS(r0)
        SW   r0, WB_CAP_START(r0)
        SW   r0, WB_CAP_STRIDE(r0)
        LI   r12, WB_READY_MAGIC
        SW   r12, WB_READY(r0)

read_line:
        LI   r13, 0                  ; line length
        LI   r14, WB_LINE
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
        LI   r14, WB_LINE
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
        LI   r5, 'S'
        BEQ  r4, r5, cmd_spi
        LI   r5, 's'
        BEQ  r4, r5, cmd_spi
        LI   r5, 'C'
        BEQ  r4, r5, cmd_cap
        LI   r5, 'c'
        BEQ  r4, r5, cmd_cap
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

cmd_error:
        LI   r4, 'E'
        CALL uart_tx_byte
        LI   r4, 'R'
        CALL uart_tx_byte
        LI   r4, 'R'
        CALL uart_tx_byte
        JMP  print_crlf

; ---- SPI.W <hex bytes> -------------------------------------------------
cmd_spi:
skip_spi_token:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cmd_error
        LI   r5, 32
        BEQ  r4, r5, spi_after_token
        ADDI r14, r14, 1
        JMP  skip_spi_token

spi_after_token:
        LBU  r4, 0(r14)
        BEQ  r4, r0, cmd_error
        LI   r5, 32
        BNE  r4, r5, spi_parse_init
        ADDI r14, r14, 1
        JMP  spi_after_token

spi_parse_init:
        LI   r12, WB_SPI_TX          ; tx pointer
        LI   r13, 0                  ; byte count
        LI   r6, 0                   ; 0 = high nibble, 1 = low nibble
        LI   r11, 0                  ; accumulator

spi_parse_loop:
        LBU  r4, 0(r14)
        BEQ  r4, r0, spi_parse_end
        LI   r5, 32
        BEQ  r4, r5, spi_parse_skip
        ; Convert an ASCII hex digit in r4 to a nibble in r5.
        ADDI r5, r4, -48             ; '0' -> 0
        LI   r4, 10
        BLT  r5, r4, hex_ok
        LBU  r4, 0(r14)
        ADDI r5, r4, -55             ; 'A' -> 10
        LI   r4, 16
        BLT  r5, r4, hex_ok
        LBU  r4, 0(r14)
        ADDI r5, r4, -87             ; 'a' -> 10
        ; Values outside 0..15 are rejected at the odd-nibble/end check only
        ; loosely; valid command lines are expected here.
hex_ok:
        BNE  r6, r0, hex_second
        MOV  r11, r5
        LI   r6, 1
        JMP  spi_parse_next
hex_second:
        SLLI r11, r11, 4
        OR   r11, r11, r5
        SB   r11, 0(r12)
        ADDI r12, r12, 1
        ADDI r13, r13, 1
        LI   r6, 0
spi_parse_next:
        ADDI r14, r14, 1
        JMP  spi_parse_loop
spi_parse_skip:
        ADDI r14, r14, 1
        JMP  spi_parse_loop
spi_parse_end:
        BNE  r6, r0, cmd_error       ; odd number of hex digits
        BEQ  r13, r0, cmd_error
        LI   r4, 32
        BGE  r13, r4, cmd_error      ; buffer holds at most 31 bytes
        SW   r13, WB_ARG(r0)
        SW   r0, WB_STATUS(r0)
        LI   r4, 1
        SW   r4, WB_CMD(r0)
wait_spi:
        LW   r4, WB_STATUS(r0)
        BEQ  r4, r0, wait_spi
        LI   r4, 'S'
        CALL uart_tx_byte
        LI   r4, 32
        CALL uart_tx_byte
        LI   r11, WB_SPI_RX
        MOV  r14, r13
print_spi_loop:
        BEQ  r14, r0, print_crlf
        LBU  r4, 0(r11)
        CALL print_hex_byte
        ADDI r11, r11, 1
        ADDI r14, r14, -1
        JMP  print_spi_loop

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
        SW   r13, WB_ARG(r0)
        SW   r0, WB_STATUS(r0)
        LI   r4, 2
        SW   r4, WB_CMD(r0)
wait_cap:
        LW   r4, WB_STATUS(r0)
        BEQ  r4, r0, wait_cap
        LI   r4, 'C'
        CALL uart_tx_byte
        LI   r4, 32
        CALL uart_tx_byte
        LI   r11, WB_CAP_BUF
        MOV  r14, r13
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

; Print r4 as two uppercase hex characters. Clobbers r4, r5, r6, r12 and r13;
; preserves r11 and r14 (the print loops keep their pointer and count there).
print_hex_byte:
        SW   r15, WB_LINK_SCRATCH(r0)
        MOV  r12, r4
        SRLI r4, r12, 4
        CALL print_hex_nibble
        ANDI r4, r12, 15
        CALL print_hex_nibble
        LW   r15, WB_LINK_SCRATCH(r0)
        RET

print_hex_nibble:
        LI   r5, 10
        BLT  r4, r5, phn_digit
        ADDI r4, r4, 55              ; 'A' - 10
        JMP  uart_tx_byte
phn_digit:
        ADDI r4, r4, 48              ; '0'
        JMP  uart_tx_byte

; ---- Context 1: timing-critical data plane -----------------------------
ctx1:   CALL spi_init
        LI   r12, WB_READY_MAGIC
ctx1_wait_ready:
        LW   r13, WB_READY(r0)
        BNE  r13, r12, ctx1_wait_ready

ctx1_loop:
        LW   r4, WB_CMD(r0)
        BEQ  r4, r0, ctx1_loop
        LI   r5, 1
        BEQ  r4, r5, do_spi
        LI   r5, 2
        BEQ  r4, r5, do_cap
        LI   r5, 2                   ; unknown command status
        SW   r5, WB_STATUS(r0)
        SW   r0, WB_CMD(r0)
        JMP  ctx1_loop

do_spi:
        LW   r12, WB_ARG(r0)
        LI   r10, WB_SPI_TX
        LI   r11, WB_SPI_RX
spi_xfer_loop:
        BEQ  r12, r0, spi_done
        LBU  r4, 0(r10)
        CALL spi_xfer                ; r5 = MISO byte
        SB   r5, 0(r11)
        ADDI r10, r10, 1
        ADDI r11, r11, 1
        ADDI r12, r12, -1
        JMP  spi_xfer_loop
spi_done:
        LI   r5, 1
        SW   r5, WB_STATUS(r0)
        SW   r0, WB_CMD(r0)
        JMP  ctx1_loop

do_cap:
        LW   r12, WB_ARG(r0)
        LI   r10, WB_CAP_BUF
        LI   r14, 10
        SW   r14, WB_CAP_STRIDE(r0)
        LW   r13, IO_CYCLE(r1)
        SW   r13, WB_CAP_START(r0)
cap_loop:
        LW   r5, IO_PIN_IN(r1)
        SW   r5, 0(r10)
        ADDI r10, r10, 4
        ADDI r12, r12, -1
        BNE  r12, r0, cap_loop
        LI   r5, 1
        SW   r5, WB_STATUS(r0)
        SW   r0, WB_CMD(r0)
        JMP  ctx1_loop

        .include "lib/uart.inc"
        .include "lib/spi.inc"
