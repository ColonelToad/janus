; spi.inc - software SPI master for JANUS (mode 0, MSB first).
;
; Pins: SCLK = pin 9 (uo_out[1]), MOSI = pin 10 (uo_out[2]),
;       CS = pin 11 (uo_out[3]), MISO = pin 1 (ui_in[1]).
;
; One context issues every other cycle, so an SPI bit period is even.
; This library uses 26 cycles per bit (961538 Hz) with SCLK high for 12
; cycles and low for 14 cycles: high and low edges are exact multiples of
; the bit period, and 26 is the closest even period to the nominal 25
; cycles (1 MHz) at 25 MHz.
;
; Register ABI (call spi_init once, then spi_xfer per byte):
;   r1  IO base (0x8000)
;   r2  SCLK mask (0x0200)
;   r3  MOSI mask (0x0400)
;   r7  CS mask (0x0800)
;   r8  MISO mask (0x0002)
;   r9  alignment wait (12)
;   r4  TX byte in (shifted out, clobbered)
;   r5  RX byte out (initialised to 0)
;   r6  scratch
;   r15 link register
;
; spi_xfer drives CS low, clocks eight bits, then drives CS high. MISO is
; sampled at the SCLK rising edge (the 2FF pin synchroniser and registered
; I/O read make an LW two cycles after the edge sample the edge cycle).

.include "io.inc"

.equ SPI_SCLK_MASK,       0x0200
.equ SPI_MOSI_MASK,       0x0400
.equ SPI_CS_MASK,         0x0800
.equ SPI_MISO_MASK,       0x0002
.equ SPI_WAIT,            12

spi_init:
    LI   r1, IO_BASE
    LI   r2, SPI_SCLK_MASK
    LI   r3, SPI_MOSI_MASK
    LI   r7, SPI_CS_MASK
    LI   r8, SPI_MISO_MASK
    LI   r9, SPI_WAIT
    SW   r2, IO_PIN_CLR(r1)      ; SCLK idles low (mode 0)
    SW   r3, IO_PIN_CLR(r1)      ; MOSI idles low
    SW   r7, IO_PIN_SET(r1)      ; CS idles high
    RET

spi_xfer:
    LI   r5, 0                   ; clear RX accumulator
    SW   r7, IO_PIN_CLR(r1)      ; assert CS (active low)
    SLLI r6, r4, 3               ; bit 7 -> MOSI mask bit 10
    ANDI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_SET(r1)
    XORI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_CLR(r1)
    SLLI r4, r4, 1
    WAITREL r9                   ; first SCLK rising edge 26 cycles after CS
    ; ---- bit 7: SCLK high, sample MISO, SCLK low ----
    SW   r2, IO_PIN_SET(r1)
    LW   r6, IO_PIN_IN(r1)
    ANDI r6, r6, SPI_MISO_MASK
    SRLI r6, r6, 1
    SLLI r5, r5, 1
    OR   r5, r5, r6
    SW   r2, IO_PIN_CLR(r1)
    ; ---- low phase: present next MOSI bit ----
    SLLI r6, r4, 3
    ANDI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_SET(r1)
    XORI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_CLR(r1)
    SLLI r4, r4, 1
    ; ---- bit 6: SCLK high, sample MISO, SCLK low ----
    SW   r2, IO_PIN_SET(r1)
    LW   r6, IO_PIN_IN(r1)
    ANDI r6, r6, SPI_MISO_MASK
    SRLI r6, r6, 1
    SLLI r5, r5, 1
    OR   r5, r5, r6
    SW   r2, IO_PIN_CLR(r1)
    ; ---- low phase: present next MOSI bit ----
    SLLI r6, r4, 3
    ANDI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_SET(r1)
    XORI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_CLR(r1)
    SLLI r4, r4, 1
    ; ---- bit 5: SCLK high, sample MISO, SCLK low ----
    SW   r2, IO_PIN_SET(r1)
    LW   r6, IO_PIN_IN(r1)
    ANDI r6, r6, SPI_MISO_MASK
    SRLI r6, r6, 1
    SLLI r5, r5, 1
    OR   r5, r5, r6
    SW   r2, IO_PIN_CLR(r1)
    ; ---- low phase: present next MOSI bit ----
    SLLI r6, r4, 3
    ANDI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_SET(r1)
    XORI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_CLR(r1)
    SLLI r4, r4, 1
    ; ---- bit 4: SCLK high, sample MISO, SCLK low ----
    SW   r2, IO_PIN_SET(r1)
    LW   r6, IO_PIN_IN(r1)
    ANDI r6, r6, SPI_MISO_MASK
    SRLI r6, r6, 1
    SLLI r5, r5, 1
    OR   r5, r5, r6
    SW   r2, IO_PIN_CLR(r1)
    ; ---- low phase: present next MOSI bit ----
    SLLI r6, r4, 3
    ANDI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_SET(r1)
    XORI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_CLR(r1)
    SLLI r4, r4, 1
    ; ---- bit 3: SCLK high, sample MISO, SCLK low ----
    SW   r2, IO_PIN_SET(r1)
    LW   r6, IO_PIN_IN(r1)
    ANDI r6, r6, SPI_MISO_MASK
    SRLI r6, r6, 1
    SLLI r5, r5, 1
    OR   r5, r5, r6
    SW   r2, IO_PIN_CLR(r1)
    ; ---- low phase: present next MOSI bit ----
    SLLI r6, r4, 3
    ANDI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_SET(r1)
    XORI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_CLR(r1)
    SLLI r4, r4, 1
    ; ---- bit 2: SCLK high, sample MISO, SCLK low ----
    SW   r2, IO_PIN_SET(r1)
    LW   r6, IO_PIN_IN(r1)
    ANDI r6, r6, SPI_MISO_MASK
    SRLI r6, r6, 1
    SLLI r5, r5, 1
    OR   r5, r5, r6
    SW   r2, IO_PIN_CLR(r1)
    ; ---- low phase: present next MOSI bit ----
    SLLI r6, r4, 3
    ANDI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_SET(r1)
    XORI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_CLR(r1)
    SLLI r4, r4, 1
    ; ---- bit 1: SCLK high, sample MISO, SCLK low ----
    SW   r2, IO_PIN_SET(r1)
    LW   r6, IO_PIN_IN(r1)
    ANDI r6, r6, SPI_MISO_MASK
    SRLI r6, r6, 1
    SLLI r5, r5, 1
    OR   r5, r5, r6
    SW   r2, IO_PIN_CLR(r1)
    ; ---- low phase: present next MOSI bit ----
    SLLI r6, r4, 3
    ANDI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_SET(r1)
    XORI r6, r6, SPI_MOSI_MASK
    SW   r6, IO_PIN_CLR(r1)
    SLLI r4, r4, 1
    ; ---- bit 0: SCLK high, sample MISO, SCLK low ----
    SW   r2, IO_PIN_SET(r1)
    LW   r6, IO_PIN_IN(r1)
    ANDI r6, r6, SPI_MISO_MASK
    SRLI r6, r6, 1
    SLLI r5, r5, 1
    OR   r5, r5, r6
    SW   r2, IO_PIN_CLR(r1)
    ; ---- release CS and leave at least 14 cycles high ----
    WAITREL r9
    SW   r7, IO_PIN_SET(r1)
    WAITREL r9
    RET
