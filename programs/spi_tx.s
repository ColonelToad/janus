; spi_tx.s - send four fixed bytes over SPI mode 0 and capture MISO.
;
; Expected MOSI bytes: A5 5A 00 FF.
; Received MISO bytes are stored as little-endian words at dmem 0x100..0x10C.

        .org 0
start:  CALL spi_init
        LI   r11, 0x100

        LI   r4, 0xA5
        CALL spi_xfer
        SW   r5, 0(r11)

        LI   r4, 0x5A
        CALL spi_xfer
        SW   r5, 4(r11)

        LI   r4, 0x00
        CALL spi_xfer
        SW   r5, 8(r11)

        LI   r4, 0xFF
        CALL spi_xfer
        SW   r5, 12(r11)
        HALT

        .include "lib/spi.inc"
