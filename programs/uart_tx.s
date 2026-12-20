; uart_tx.s - transmit a fixed banner at 115200 8N1 on pin 8.
;
; Expected on the TX pin: "JANUS\r\n".

        .org 0
start:  CALL uart_init

        LI   r4, 'J'
        CALL uart_tx_byte
        LI   r4, 'A'
        CALL uart_tx_byte
        LI   r4, 'N'
        CALL uart_tx_byte
        LI   r4, 'U'
        CALL uart_tx_byte
        LI   r4, 'S'
        CALL uart_tx_byte
        LI   r4, 13
        CALL uart_tx_byte
        LI   r4, 10
        CALL uart_tx_byte
        HALT

        .include "lib/uart.inc"
