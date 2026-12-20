; i2c.inc - software I2C master for JANUS (open-drain on uio[0:1]).
;
; Pins: SCL = pin 16 (uio[0]), SDA = pin 17 (uio[1]).
; Both lines are open drain: PIN_OUT bits 16/17 stay 0 and PIN_DIR selects
; whether the chip pulls a line low (1) or releases it to the pull-up (0).
;
; One context issues every other cycle, so an I2C bit period is even. This
; library uses 62 cycles per SCL period (403226 Hz): SCL low for 32 cycles,
; high for 30 cycles, with SDA changing 12 cycles after SCL falls and read
; data sampled 14 cycles after SCL rises.
;
; Register ABI (call i2c_init once, then use the primitives):
;   r1  IO base (0x8000)
;   r2  SCL mask (0x00010000)
;   r3  SDA mask (0x00020000)
;   r4  data byte in/out
;   r5  write_byte: 0 = ACK, 1 = NACK
;       read_byte:  input 1 = ACK this byte, 0 = NACK this byte
;   r6  scratch
;   r7  scratch
;   r8  wait 18   r9  wait 28   r11 wait 12   r12 wait 6
;   r13 wait 20   r14 wait 16   (r10 is left free for the caller)
;   r15 link register
;
; i2c_write_byte sends r4 MSB first and reads the ACK bit.
; i2c_read_byte reads a byte into r4 and sends ACK/NACK from the input r5.
; i2c_start handles both an idle bus and a repeated START.

.include "io.inc"

i2c_init:
    LI   r1, IO_BASE
    LUI  r2, 1                   ; SCL = bit 16
    LUI  r3, 2                   ; SDA = bit 17
    LI   r8, 18
    LI   r9, 28
    LI   r11, 12
    LI   r12, 6
    LI   r13, 20
    LI   r14, 16
    OR   r6, r2, r3
    SW   r6, IO_PIN_CLR(r1)      ; PIN_OUT bits 16/17 stay 0 (open drain)
    SW   r0, IO_PIN_DIR(r1)      ; release both lines (idle high)
    RET

i2c_start:
    SW   r2, IO_PIN_DIR(r1)      ; SCL low, SDA released
    WAITREL r13                  ; 20 cycles low
    SW   r0, IO_PIN_DIR(r1)      ; release SCL (high)
    WAITREL r14                  ; setup time before START
    SW   r3, IO_PIN_DIR(r1)      ; SDA low while SCL high = START
    WAITREL r14                  ; hold time before SCL low
    SW   r2, IO_PIN_DIR(r1)      ; SCL low, SDA released for first bit
    RET

i2c_stop:
    OR   r6, r2, r3
    SW   r6, IO_PIN_DIR(r1)      ; SCL low, SDA low
    WAITREL r13
    SW   r3, IO_PIN_DIR(r1)      ; release SCL (high), SDA still low
    WAITREL r13
    SW   r0, IO_PIN_DIR(r1)      ; release SDA while SCL high = STOP
    WAITREL r13                  ; bus free time
    RET

i2c_write_byte:

    ; ---- bit 7 ----
    SRLI r5, r4, 7
    SLLI r4, r4, 1
    XORI r5, r5, 1
    SLLI r5, r5, 17
    OR   r6, r2, r5
    SW   r6, IO_PIN_DIR(r1)
    WAITREL r8
    SW   r5, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r6, IO_PIN_DIR(r1)

    ; ---- bit 6 ----
    SRLI r5, r4, 7
    SLLI r4, r4, 1
    XORI r5, r5, 1
    SLLI r5, r5, 17
    OR   r6, r2, r5
    SW   r6, IO_PIN_DIR(r1)
    WAITREL r8
    SW   r5, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r6, IO_PIN_DIR(r1)

    ; ---- bit 5 ----
    SRLI r5, r4, 7
    SLLI r4, r4, 1
    XORI r5, r5, 1
    SLLI r5, r5, 17
    OR   r6, r2, r5
    SW   r6, IO_PIN_DIR(r1)
    WAITREL r8
    SW   r5, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r6, IO_PIN_DIR(r1)

    ; ---- bit 4 ----
    SRLI r5, r4, 7
    SLLI r4, r4, 1
    XORI r5, r5, 1
    SLLI r5, r5, 17
    OR   r6, r2, r5
    SW   r6, IO_PIN_DIR(r1)
    WAITREL r8
    SW   r5, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r6, IO_PIN_DIR(r1)

    ; ---- bit 3 ----
    SRLI r5, r4, 7
    SLLI r4, r4, 1
    XORI r5, r5, 1
    SLLI r5, r5, 17
    OR   r6, r2, r5
    SW   r6, IO_PIN_DIR(r1)
    WAITREL r8
    SW   r5, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r6, IO_PIN_DIR(r1)

    ; ---- bit 2 ----
    SRLI r5, r4, 7
    SLLI r4, r4, 1
    XORI r5, r5, 1
    SLLI r5, r5, 17
    OR   r6, r2, r5
    SW   r6, IO_PIN_DIR(r1)
    WAITREL r8
    SW   r5, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r6, IO_PIN_DIR(r1)

    ; ---- bit 1 ----
    SRLI r5, r4, 7
    SLLI r4, r4, 1
    XORI r5, r5, 1
    SLLI r5, r5, 17
    OR   r6, r2, r5
    SW   r6, IO_PIN_DIR(r1)
    WAITREL r8
    SW   r5, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r6, IO_PIN_DIR(r1)

    ; ---- bit 0 ----
    SRLI r5, r4, 7
    SLLI r4, r4, 1
    XORI r5, r5, 1
    SLLI r5, r5, 17
    OR   r6, r2, r5
    SW   r6, IO_PIN_DIR(r1)
    WAITREL r8
    SW   r5, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r6, IO_PIN_DIR(r1)

    ; ---- ACK clock (read SDA: 0 = ACK, 1 = NACK) ----
    SW   r2, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r0, IO_PIN_DIR(r1)
    WAITREL r11
    LW   r6, IO_PIN_IN(r1)
    AND  r6, r6, r3
    SRLI r5, r6, 17
    WAITREL r12
    NOP
    NOP
    SW   r2, IO_PIN_DIR(r1)
    RET


i2c_read_byte:
    MOV  r7, r5                  ; 1 = ACK this byte, 0 = NACK
    LI   r4, 0

    ; ---- bit 7 ----
    SW   r2, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r0, IO_PIN_DIR(r1)
    WAITREL r11
    LW   r6, IO_PIN_IN(r1)
    AND  r6, r6, r3
    SRLI r6, r6, 17
    SLLI r4, r4, 1
    OR   r4, r4, r6
    WAITREL r12
    SW   r2, IO_PIN_DIR(r1)

    ; ---- bit 6 ----
    SW   r2, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r0, IO_PIN_DIR(r1)
    WAITREL r11
    LW   r6, IO_PIN_IN(r1)
    AND  r6, r6, r3
    SRLI r6, r6, 17
    SLLI r4, r4, 1
    OR   r4, r4, r6
    WAITREL r12
    SW   r2, IO_PIN_DIR(r1)

    ; ---- bit 5 ----
    SW   r2, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r0, IO_PIN_DIR(r1)
    WAITREL r11
    LW   r6, IO_PIN_IN(r1)
    AND  r6, r6, r3
    SRLI r6, r6, 17
    SLLI r4, r4, 1
    OR   r4, r4, r6
    WAITREL r12
    SW   r2, IO_PIN_DIR(r1)

    ; ---- bit 4 ----
    SW   r2, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r0, IO_PIN_DIR(r1)
    WAITREL r11
    LW   r6, IO_PIN_IN(r1)
    AND  r6, r6, r3
    SRLI r6, r6, 17
    SLLI r4, r4, 1
    OR   r4, r4, r6
    WAITREL r12
    SW   r2, IO_PIN_DIR(r1)

    ; ---- bit 3 ----
    SW   r2, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r0, IO_PIN_DIR(r1)
    WAITREL r11
    LW   r6, IO_PIN_IN(r1)
    AND  r6, r6, r3
    SRLI r6, r6, 17
    SLLI r4, r4, 1
    OR   r4, r4, r6
    WAITREL r12
    SW   r2, IO_PIN_DIR(r1)

    ; ---- bit 2 ----
    SW   r2, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r0, IO_PIN_DIR(r1)
    WAITREL r11
    LW   r6, IO_PIN_IN(r1)
    AND  r6, r6, r3
    SRLI r6, r6, 17
    SLLI r4, r4, 1
    OR   r4, r4, r6
    WAITREL r12
    SW   r2, IO_PIN_DIR(r1)

    ; ---- bit 1 ----
    SW   r2, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r0, IO_PIN_DIR(r1)
    WAITREL r11
    LW   r6, IO_PIN_IN(r1)
    AND  r6, r6, r3
    SRLI r6, r6, 17
    SLLI r4, r4, 1
    OR   r4, r4, r6
    WAITREL r12
    SW   r2, IO_PIN_DIR(r1)

    ; ---- bit 0 ----
    SW   r2, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r0, IO_PIN_DIR(r1)
    WAITREL r11
    LW   r6, IO_PIN_IN(r1)
    AND  r6, r6, r3
    SRLI r6, r6, 17
    SLLI r4, r4, 1
    OR   r4, r4, r6
    WAITREL r12
    SW   r2, IO_PIN_DIR(r1)

    ; ---- master ACK/NACK clock (r7=1 -> drive SDA low) ----
    SLLI r5, r7, 17
    OR   r6, r2, r5
    SW   r6, IO_PIN_DIR(r1)
    NOP
    NOP
    NOP
    WAITREL r8
    SW   r5, IO_PIN_DIR(r1)
    WAITREL r9
    SW   r6, IO_PIN_DIR(r1)
    RET
