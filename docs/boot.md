# JANUS UART bootloader

JANUS has a small hardware bootloader in `src/janus_boot.sv` so a host can load a
firmware image into both SRAMs without JTAG, a debug probe, or a testbench preload.
After reset the core is held in reset, the bootloader owns both SRAM ports, and the
chip listens for a framed UART image on dedicated pins.

## Wiring and serial settings

| Signal | Chip pin | TT pin | Direction |
|---|---|---|---|
| Host TX to chip RX | `ui_in[0]` | `ui[0]` | host → chip |
| Chip TX to host RX | `uo_out[0]` | `uo[0]` | chip → host |
| Ground | — | — | common |

The link is 8N1, LSB first, idle high, with no flow control. The RTL parameter
`DIV` is the number of 25 MHz clock cycles per bit. The default `DIV = 217`
gives 115,207 baud, which is within 0.01% of 115200 and works with the host
tooling's default. Each byte takes `10 * DIV = 2170` cycles, or about 87 µs.
A USB-UART adapter must hold the chip's `ui_in[0]` high while idle.

## Reset, hold and release

- `rst_n` low resets the core, the bootloader and the UART blocks. After reset the
  loader asserts `boot_hold`, which holds the core in reset via
  `core_rst_n = rst_n && !boot_hold` and muxes both SRAM ports to the loader.
- While `boot_hold` is high, the pin block clears `PIN_OUT`, `PIN_DIR` and `PIN_EDGE`,
  and the top level masks `uo_out[7:1]`, `uio_out` and `uio_oe` to zero. `uo_out[0]` is
  driven by the loader's UART TX. After release, all pins return to firmware control and
  start from the cleared state.
- A valid image is acknowledged with `'K'`. The loader releases the core on the
  first odd cycle after the ACK frame completes, so context 0 owns the first even
  issue slot. The core starts at the image's `entry0` and `entry1` word addresses;
  nothing is cleared aside from what the image overwrites, so an image may rely
  only on the words it supplies and on the libraries it includes.

## Packet format

All multi-byte fields are little endian. The packet is a 19-byte header, a
32-bit CRC field (4 bytes), and then the payload:

| Offset | Size | Field | Notes |
|---:|---:|---|---|
| 0 | 5 | magic | bytes `4A 41 4E 55 53`, i.e. ASCII `"JANUS"` in this order |
| 5 | 1 | version | must be `1` |
| 6 | 1 | flags | bit 1 = verify only; bits 2–7 must be 0; bit 0 reserved |
| 7 | 4 | entry0 | context 0 reset PC, word address (0–1023) |
| 11 | 4 | entry1 | context 1 reset PC, word address (0–1023) |
| 15 | 2 | code_words | number of instruction words, 0–1024 |
| 17 | 2 | data_words | number of data words, 0–512 |
| 19 | 4 | crc32 | CRC-32/ISO-HDLC of bytes 0–18 and the payload |
| 23 | `4 * code_words` | code | little-endian instruction words |
| 23 + `4 * code_words` | `4 * data_words` | data | little-endian data words |

The payload is a sequence of 32-bit words, each transmitted least-significant byte
first. The first `code_words` words are written to instruction SRAM addresses
`0 .. code_words-1`; the remaining `data_words` words are written to data SRAM
word addresses `0 .. data_words-1` (byte address `4 * index`). The final word's
CRC is checked after the last byte arrives; if it matches, the loader sends `'K'`
and releases the core.

The CRC covers the bytes beginning with the magic `4A` and ending with the last
payload byte, excluding the CRC field itself. It is the standard CRC-32 used by
Ethernet, PNG and `zlib.crc32`: reflected polynomial `0xEDB88320`, initial value
`0xFFFFFFFF`, final XOR `0xFFFFFFFF`. The result is transmitted least-significant
byte first. Both the assembler tooling and the RTL use this definition.

`flags[1]` requests a verify-only pass: the loader still receives the payload and
checks the CRC, sends `'K'`, and returns to idle without writing either memory or
releasing the core. This lets a host validate an image before a real load.

The header's entry points are 32-bit word addresses. The host tooling rejects
values outside instruction memory (0–1023). When a source has no explicit entry
for context 1, `program_to_image` appends a `HALT` word and points `entry1` there,
so the second context halts instead of re-running the program.

## Responses and error handling

After a successful image the loader replies with the single byte `'K'` (`0x4B`).
If the header or CRC check fails it replies with `'N'` (`0x4E`) followed by one
error code byte:

| Code | Meaning |
|---:|---|
| 2 | unsupported version (only version 1 is accepted) |
| 3 | `code_words > 1024` or `data_words > 512` |
| 4 | CRC mismatch |
| 6 | reserved flag bits set |

Two failures are handled without a NAK, by design:

- **Stray bytes before the magic** are ignored. The loader keeps a sliding five-byte
  window and matches all five bytes of `JANUS`, so false prefixes and overlapping partial
  magics (for example `JJANUS`) still reach the real packet. When a complete magic matches,
  the CRC state restarts from the value after absorbing those five bytes. This lets a host
  start sending a packet before the loader is comfortably idle without needing a
  resynchronisation handshake.
- **An interrupted packet** is abandoned silently. The loader resets its packet
  state if no byte arrives for `TIMEOUT = 250_000` cycles (10 ms at 25 MHz), then
  returns to idle and waits for a new magic. It does not send a NAK in that case,
  because a late NAK could collide with a host that resumes sending.

Bad-magic sequences are never reported on the wire, so error code 1 is not used.

## Re-entering the bootloader from firmware

Firmware can hand the chip back to the loader without an external reset by
writing the magic value `0x4A4E5553` to the memory-mapped `BOOT_REQ` register:

```asm
        LI32 r1, 0x8000       ; I/O window
        LI32 r2, 0x4A4E5553   ; BOOT_REQ magic
        SW   r2, 0x24(r1)     ; 0x8024 = IO_BOOT_REQ
```

The write sets a sticky request in the pin block. The bootloader sees it, raises
`boot_hold`, takes both SRAM ports, clears the request and returns to its idle
listener with the UART TX line high. Raising `boot_hold` also clears the pin registers
and masks `uo_out`, `uio_out` and `uio_oe` on the top-level pins. The core is then held
in reset until the next valid image is loaded. Because the host has no explicit ready pin, allow a short
delay (or wait for `uo_out[0]` to go high) after firmware requests the loader
before starting the new packet. The memories are not cleared by the request; the
new image overwrites the words it supplies.

## Host tooling

`sw/janus/flash.py` builds packets in Python and sends them over a serial port;
the `janus` CLI exposes both steps:

```sh
# Build a packet to a file without touching a serial port
PYTHONPATH=sw python -m janus image programs/hello.s -o hello.img

# Build and upload to a board (requires pyserial)
PYTHONPATH=sw python -m janus flash programs/hello.s --port /dev/ttyUSB0
```

`image` and `flash` accept `.s`, `.bin` and `.hex` sources. Options:

- `--entry0 LABEL_OR_ADDR` — context 0 entry point (default 0; labels from `.s`
  files are accepted).
- `--entry1 LABEL_OR_ADDR` — context 1 entry point; if omitted from a `.s` file,
  or when assembling `.bin`/`.hex` sources, the tool appends a `HALT` and starts
  context 1 there.
- `--data FILE` — raw bytes appended as the data-memory payload (must be a
  multiple of 4 bytes, up to 512 words).
- `--verify-only` — set the verify-only flag.
- `--baud` — host serial baud rate (default 115200; the RTL `DIV` parameter is
  fixed at synthesis).

From Python, use `build_image`/`program_to_image` to get an `Image` with a raw
`.blob`, or `send_image(image, "/dev/ttyUSB0")` to upload. The sender writes the
whole packet, flushes, and waits for `'K'` or `'N'` plus an error code; it raises
`FlashError` on a NAK, timeout or port error.

Example with `pyserial` directly:

```python
import serial
from janus.flash import program_to_image
from janus.assembler import assemble_file
from janus.isa import default_isa

image = program_to_image(assemble_file("programs/hello.s", default_isa()), default_isa())
with serial.Serial("/dev/ttyUSB0", 115200, timeout=10) as link:
    link.write(image.blob)
    reply = link.read(1)
    assert reply == b"K", (reply, link.read(1))
```

## Verification

- `test/test_boot.py` exercises the loader through the top-level pins: valid
  image load and run, bad CRC (error 4), garbage before the magic, overlapping
  magic resync, bad version (error 2), data-memory initialization, and
  `BOOT_REQ` reentry with a second image and masked pins during boot.
- `test/test_gl.py` boots a smoke image over the same UART pins on the
  post-layout netlist and checks that the program drives the output pins.
- `test/uart_host.py` is a pin-level cocotb UART host used by both the RTL and
  gate-level tests.
