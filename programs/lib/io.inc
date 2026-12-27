; io.inc - shared memory-mapped I/O register offsets.

.equ IO_BASE,             0x8000
.equ IO_CYCLE,            0x00
.equ IO_PIN_IN,           0x04
.equ IO_PIN_OUT,          0x08
.equ IO_PIN_DIR,          0x0C
.equ IO_PIN_SET,          0x10
.equ IO_PIN_CLR,          0x14
.equ IO_PIN_XOR,          0x18
.equ IO_PIN_EDGE,         0x1C
.equ IO_CTX_ID,           0x20
.equ IO_BOOT_REQ,         0x24
.equ IO_PIN_DIR_SET,      0x28
.equ IO_PIN_DIR_CLR,      0x2C
