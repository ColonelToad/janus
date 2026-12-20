; bridge_uart_spi.s - two-context UART <-> SPI bridge prototype.
;
; Context 0 (even cycles) owns UART on pins 0/8 and moves bytes through two
; single-producer/single-consumer rings in shared data memory.
; Context 1 (odd cycles) owns SPI mode 0 on pins 9/10/11/1 and clocks each
; byte received from UART out to SPI, returning MISO to the second ring.
;
; dmem layout:
;   0x000 uart_to_spi_head   (written by ctx0)
;   0x004 uart_to_spi_tail   (written by ctx1)
;   0x040 uart_to_spi_buf[64]
;   0x100 spi_to_uart_head   (written by ctx1)
;   0x104 spi_to_uart_tail   (written by ctx0)
;   0x140 spi_to_uart_buf[64]
;   0x200 uart_to_spi_overflow count (ctx0)
;   0x204 spi_to_uart_overflow count (ctx1)
;   0x208 init-ready magic (written by ctx0 after the rings are cleared)
;
; Both contexts run independently; no locks are needed because each ring
; index has exactly one writer. Data SRAM is not cleared on reset, so ctx0
; initializes every ring word and publishes READY_MAGIC last; ctx1 waits for
; that magic before touching either ring.

.equ BRIDGE_READY,        0x208
.equ BRIDGE_READY_MAGIC,  0x4A4E

        .org 0
ctx0:   CALL uart_init
        LI   r11, 128                ; RX poll timeout
        SW   r0, 0x000(r0)           ; uart_to_spi_head = 0
        SW   r0, 0x004(r0)           ; uart_to_spi_tail = 0
        SW   r0, 0x100(r0)           ; spi_to_uart_head = 0
        SW   r0, 0x104(r0)           ; spi_to_uart_tail = 0
        SW   r0, 0x200(r0)
        SW   r0, 0x204(r0)
        LI   r12, BRIDGE_READY_MAGIC
        SW   r12, BRIDGE_READY(r0)

ctx0_loop:
        ; ---- drain SPI -> UART ring ----
        LW   r13, 0x100(r0)          ; head
        LW   r14, 0x104(r0)          ; tail
        BEQ  r13, r14, ctx0_rx
        LI   r12, 0x140
        ADD  r12, r12, r14
        LBU  r4, 0(r12)
        ADDI r14, r14, 1
        ANDI r14, r14, 63
        SW   r14, 0x104(r0)
        CALL uart_tx_byte
        JMP  ctx0_loop

ctx0_rx:
        ; ---- poll UART RX and push into UART -> SPI ring ----
        CALL uart_rx_poll
        BEQ  r5, r0, ctx0_loop       ; timeout
        LI   r12, 1
        BNE  r5, r12, ctx0_loop      ; framing error: drop
        LW   r13, 0x000(r0)          ; head (producer write index)
        ADDI r14, r13, 1
        ANDI r14, r14, 63            ; next head
        LW   r12, 0x004(r0)          ; tail
        BEQ  r14, r12, ctx0_overflow
        LI   r12, 0x040
        ADD  r12, r12, r13
        SB   r4, 0(r12)
        SW   r14, 0x000(r0)
        JMP  ctx0_loop

ctx0_overflow:
        LW   r12, 0x200(r0)
        ADDI r12, r12, 1
        SW   r12, 0x200(r0)
        JMP  ctx0_loop

ctx1:   CALL spi_init
        LI   r12, BRIDGE_READY_MAGIC
ctx1_wait_ready:
        LW   r13, BRIDGE_READY(r0)
        BNE  r13, r12, ctx1_wait_ready

ctx1_loop:
        LW   r10, 0x000(r0)          ; uart_to_spi head
        LW   r11, 0x004(r0)          ; uart_to_spi tail
        BEQ  r10, r11, ctx1_loop
        LI   r12, 0x040
        ADD  r12, r12, r11
        LBU  r4, 0(r12)
        ADDI r11, r11, 1
        ANDI r11, r11, 63
        SW   r11, 0x004(r0)
        CALL spi_xfer                ; r5 = MISO byte

        ; ---- push MISO byte into SPI -> UART ring ----
        LW   r10, 0x100(r0)          ; head (producer write index)
        ADDI r13, r10, 1
        ANDI r13, r13, 63            ; next head
        LW   r14, 0x104(r0)          ; tail
        BEQ  r13, r14, ctx1_overflow
        LI   r12, 0x140
        ADD  r12, r12, r10
        SB   r5, 0(r12)
        SW   r13, 0x100(r0)
        JMP  ctx1_loop

ctx1_overflow:
        LW   r12, 0x204(r0)
        ADDI r12, r12, 1
        SW   r12, 0x204(r0)
        JMP  ctx1_loop

        .include "lib/uart.inc"
        .include "lib/spi.inc"
