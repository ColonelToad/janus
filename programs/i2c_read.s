; i2c_read.s - read two bytes from slave 0x50 register 0x10.
;
; The first byte is ACKed and the second NACKed. The bytes are stored at
; dmem 0x100 and 0x104; the address ACK statuses are at 0x108 and 0x10C.

        .org 0
start:  CALL i2c_init
        LI   r10, 0x100
        CALL i2c_start

        LI   r4, 0xA0
        CALL i2c_write_byte
        SW   r5, 8(r10)

        LI   r4, 0x10
        CALL i2c_write_byte
        SW   r5, 12(r10)

        CALL i2c_start              ; repeated START
        LI   r4, 0xA1
        CALL i2c_write_byte
        SW   r5, 16(r10)

        LI   r5, 1                  ; ACK first byte
        CALL i2c_read_byte
        SW   r4, 0(r10)

        LI   r5, 0                  ; NACK last byte
        CALL i2c_read_byte
        SW   r4, 4(r10)

        CALL i2c_stop
        HALT

        .include "lib/i2c.inc"
