; uart_echo.s - echo every byte received on pin 0 back out on pin 8.
;
; 115200 8N1. Runs forever; useful as a first end-to-end protocol test.

        .org 0
start:  CALL uart_init
loop:   CALL uart_rx_byte
        CALL uart_tx_byte
        JMP  loop

        .include "lib/uart.inc"
