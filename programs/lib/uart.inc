; uart.inc - software UART for JANUS (8N1, 115200 baud at 25 MHz).
;
; Pins: RX = pin 0 (ui_in[0]), TX = pin 8 (uo_out[0]).
;
; One context issues every other cycle, so every WAITREL from one context has
; an even effective duration. A nominal 217-cycle bit cannot be produced by a
; single context; this library uses 218 cycles (114678 baud, -0.45% error),
; which is well inside the +/-2% UART tolerance.
;
; Register ABI:
;   r1  IO base (0x8000)
;   r2  TX pin mask (0x0100)
;   r3  TX data-bit wait (206 -> 218 cycles per bit with 12 cycles of code)
;   r7  TX start/stop wait (210; start path adds one NOP to align bit 0)
;   r8  RX pin mask (0x0001)
;   r9  RX start alignment wait (326)
;   r10 RX data-bit wait (208 -> 218 cycles per bit with 10 cycles of code)
;   r11 RX poll timeout in cycles (used by uart_rx_poll)
;   r4  byte in/out
;   r5  scratch / RX status (0 = ok, 1 = stop bit low)
;   r6  scratch
;   r15 link register
;
; Call uart_init once at program start. uart_tx_byte sends r4. uart_rx_byte
; blocks until a byte arrives on RX and returns it in r4. uart_rx_poll waits
; up to r11 cycles for a start edge, then returns r5 = 0 (no byte),
; 1 (byte ok) or 2 (framing error) with the byte in r4.

.include "io.inc"

.equ UART_TX_MASK,        0x0100
.equ UART_RX_MASK,        0x0001
.equ UART_TX_BIT_WAIT,    206
.equ UART_TX_EDGE_WAIT,   210
.equ UART_RX_START_WAIT,  326
.equ UART_RX_BIT_WAIT,    208

uart_init:
    LI   r1, IO_BASE
    LI   r2, UART_TX_MASK
    LI   r3, UART_TX_BIT_WAIT
    LI   r7, UART_TX_EDGE_WAIT
    LI   r8, UART_RX_MASK
    LI   r9, UART_RX_START_WAIT
    LI   r10, UART_RX_BIT_WAIT
    SW   r2, IO_PIN_SET(r1)      ; TX idles high
    SW   r8, IO_PIN_EDGE(r1)     ; drop stale RX edge flags
    RET

; Send one byte in r4, LSB first, 8N1. Clobbers r4, r5, r6.
; Start bit at t0, data bit i at t0 + 218*(i+1), stop at t0 + 9*218.
; Every pin transition is a single PIN_XOR write at a fixed offset inside
; its bit cell, so rising and falling edges have identical timing. If the
; caller invokes uart_tx_byte again immediately, the next start bit lands
; exactly 218 cycles after the stop bit begins (10-bit frame = 2180).
uart_tx_byte:
    SW   r2, IO_PIN_CLR(r1)      ; start bit (low) at t0
    WAITREL r7                   ; t0+212
    ANDI r6, r4, 1               ; bit 0 (previous level is 0)
    SLLI r6, r6, 8
    NOP
    SW   r6, IO_PIN_XOR(r1)      ; bit 0 event at t0+218
    ; ---- bit 1 ----
    ANDI r5, r4, 1
    SRLI r4, r4, 1
    WAITREL r3
    ANDI r6, r4, 1
    XOR  r6, r6, r5
    SLLI r6, r6, 8
    SW   r6, IO_PIN_XOR(r1)
    ; ---- bit 2 ----
    ANDI r5, r4, 1
    SRLI r4, r4, 1
    WAITREL r3
    ANDI r6, r4, 1
    XOR  r6, r6, r5
    SLLI r6, r6, 8
    SW   r6, IO_PIN_XOR(r1)
    ; ---- bit 3 ----
    ANDI r5, r4, 1
    SRLI r4, r4, 1
    WAITREL r3
    ANDI r6, r4, 1
    XOR  r6, r6, r5
    SLLI r6, r6, 8
    SW   r6, IO_PIN_XOR(r1)
    ; ---- bit 4 ----
    ANDI r5, r4, 1
    SRLI r4, r4, 1
    WAITREL r3
    ANDI r6, r4, 1
    XOR  r6, r6, r5
    SLLI r6, r6, 8
    SW   r6, IO_PIN_XOR(r1)
    ; ---- bit 5 ----
    ANDI r5, r4, 1
    SRLI r4, r4, 1
    WAITREL r3
    ANDI r6, r4, 1
    XOR  r6, r6, r5
    SLLI r6, r6, 8
    SW   r6, IO_PIN_XOR(r1)
    ; ---- bit 6 ----
    ANDI r5, r4, 1
    SRLI r4, r4, 1
    WAITREL r3
    ANDI r6, r4, 1
    XOR  r6, r6, r5
    SLLI r6, r6, 8
    SW   r6, IO_PIN_XOR(r1)
    ; ---- bit 7 ----
    ANDI r5, r4, 1
    SRLI r4, r4, 1
    WAITREL r3
    ANDI r6, r4, 1
    XOR  r6, r6, r5
    SLLI r6, r6, 8
    SW   r6, IO_PIN_XOR(r1)
    ; ---- stop bit ----
    ANDI r5, r4, 1
    XORI r5, r5, 1               ; toggle to high if last data bit was 0
    SLLI r5, r5, 8
    WAITREL r3
    NOP
    NOP
    SW   r5, IO_PIN_XOR(r1)      ; stop event at t0 + 9*218
    WAITREL r7
    RET

; Receive one 8N1 byte. Returns the byte in r4 and status in r5
; (0 = stop bit high, 1 = framing error). Blocks until a falling edge.
; Clobbers r4, r5.
uart_rx_byte:
    LI   r4, 0
    SW   r8, IO_PIN_EDGE(r1)     ; clear stale RX edge flags
    WAITPIN r8, r0               ; wait for the start-bit edge
    WAITREL r9                   ; move to the centre of data bit 0
    ; ---- bit 0 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 1 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 2 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 3 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 4 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 5 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 6 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 7 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- stop bit ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    XORI r5, r5, 1
    RET

; Non-blocking receive: wait up to r11 cycles for a start-bit edge. Returns
; r4 = byte, r5 = 0 timeout, 1 ok, 2 framing error. Clobbers r4, r5.
; If an edge arrives in the short gap between polls, the low level check
; still starts a frame; the resulting sample offset is still inside bit 0.
uart_rx_poll:
    LI   r4, 0
    LW   r5, IO_PIN_EDGE(r1)
    ANDI r5, r5, UART_RX_MASK
    BNE  r5, r0, uart_rx_poll_edge
    SW   r8, IO_PIN_EDGE(r1)
    WAITPIN r8, r11
    LW   r5, IO_PIN_EDGE(r1)
    ANDI r5, r5, UART_RX_MASK
    BEQ  r5, r0, uart_rx_poll_level
uart_rx_poll_edge:
    SW   r8, IO_PIN_EDGE(r1)
    WAITREL r9
    JMP  uart_rx_poll_sample
uart_rx_poll_level:
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    BNE  r5, r0, uart_rx_poll_none
    WAITREL r9
uart_rx_poll_sample:
    ; ---- bit 0 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 1 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 2 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 3 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 4 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 5 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 6 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- bit 7 ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    SRLI r4, r4, 1
    SLLI r5, r5, 7
    OR   r4, r4, r5
    WAITREL r10
    ; ---- stop bit ----
    LW   r5, IO_PIN_IN(r1)
    ANDI r5, r5, UART_RX_MASK
    XORI r5, r5, 1               ; 0 = stop high, 1 = framing error
    ADDI r5, r5, 1               ; 1 = ok, 2 = framing error
    SW   r8, IO_PIN_EDGE(r1)     ; drop edges seen during this frame
    RET
uart_rx_poll_none:
    LI   r5, 0
    RET
