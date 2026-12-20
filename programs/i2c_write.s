; i2c_write.s - write a register address and two bytes to slave 0x50.
;
; ACK status for each written byte is stored at dmem 0x100..0x10C
; (0 = ACK, 1 = NACK).

        .org 0
start:  CALL i2c_init
        LI   r10, 0x100
        CALL i2c_start

        LI   r4, 0xA0
        CALL i2c_write_byte
        SW   r5, 0(r10)

        LI   r4, 0x10
        CALL i2c_write_byte
        SW   r5, 4(r10)

        LI   r4, 0xA5
        CALL i2c_write_byte
        SW   r5, 8(r10)

        LI   r4, 0x5A
        CALL i2c_write_byte
        SW   r5, 12(r10)

        CALL i2c_stop
        HALT

        .include "lib/i2c.inc"
