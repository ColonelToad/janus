# `programs/`

Example JANUS firmware, assembled by `python -m janus asm` and run by
`python -m janus run`. Protocol firmware includes the shared headers in
`programs/lib/`.

## Protocol library

| File | Contents |
|---|---|
| `lib/io.inc` | Memory-mapped I/O register offsets (`IO_BASE`, `PIN_*`, `CTX_ID`, `BOOT_REQ`) |
| `lib/uart.inc` | `uart_init`, `uart_tx_byte`, `uart_rx_byte`, `uart_rx_poll` (8N1) |
| `lib/spi.inc` | `spi_init`, `spi_xfer` (mode 0, MSB first) |
| `lib/i2c.inc` | `i2c_init`, `i2c_start`, `i2c_stop`, `i2c_write_byte`, `i2c_read_byte` |

`.include` paths are resolved relative to the including file and each file is
included at most once, so headers can include `io.inc` without duplicate
symbol errors.

## Protocol / pin / timing / evidence matrix

All rates assume the hardened 25 MHz clock (40 ns period). One context issues
every other cycle, so every `WAITREL` from a single context has an even
effective duration; the libraries choose even cycle counts and the timing
tests measure the resulting waveforms.

| Protocol | Pins | Format / mode | Firmware timing | Example | Evidence |
|---|---|---|---|---|---|
| UART | RX = pin 0 (`ui_in[0]`), TX = pin 8 (`uo_out[0]`) | 8N1, LSB first | 218 cycles/bit = 114,678 baud (+0.42% vs 115,200); 10-bit frame 2180 cycles | `uart_tx.s`, `uart_echo.s` | `test_uart_tx_banner`, `test_uart_echo`, `test_uart_tx_bit_timing`, `test_uart_echo_baud_tolerance` |
| SPI | SCLK = pin 9 (`uo_out[1]`), MOSI = pin 10 (`uo_out[2]`), CS = pin 11 (`uo_out[3]`), MISO = pin 1 (`ui_in[1]`) | Mode 0 (CPOL=0, CPHA=0), MSB first | 26 cycles/bit = 961,538 Hz; SCLK high 12, low 14; CS setup 26 cycles | `spi_tx.s` | `test_spi_tx_and_rx`, `test_spi_bit_timing` |
| I2C | SCL = pin 16 (`uio[0]`), SDA = pin 17 (`uio[1]`) | 7-bit address, controller write/read, repeated START, ACK/NACK | 62 cycles/bit = 403,226 Hz; SCL low 32, high 30; SDA changes 12 cycles after SCL falls, sampled 14 after it rises | `i2c_write.s`, `i2c_read.s` | `test_i2c_write`, `test_i2c_read`, `test_i2c_write_nack`, `test_i2c_bit_timing` |
| UART <-> SPI bridge | UART pins plus SPI pins | Two contexts, shared-memory rings | UART 218 cycles/bit; SPI 26 cycles/bit | `bridge_uart_spi.s` | `test_bridge_uart_spi_one_byte`, `test_bridge_uart_spi_multibyte` |

I2C is open-drain: `PIN_OUT` bits 16/17 stay zero, `PIN_DIR` bit = 1 pulls the
line low and bit = 0 releases it to the external pull-ups.

Timing certificates live next to the examples (`*.timing.yaml`). Generate one
with `python -m janus timing programs/uart_tx.s --check`; see
[`docs/timing.md`](../docs/timing.md) for the schema and the full constraint
list. CI runs `--check` for every spec, and `test_timing_certificates_match_rtl`
asserts that the RTL pin edges match the ISS certificate.

`test_protocol_programs_lockstep` also runs `uart_tx.s`, `spi_tx.s` and
`i2c_write.s` on the RTL and the Python ISS cycle-for-cycle and compares both
architectural state and data memory.

## Bridge prototype

`bridge_uart_spi.s` runs context 0 as a UART peer and context 1 as an SPI
master. Bytes move through two single-producer/single-consumer rings in data
memory:

| Address | Meaning |
|---|---|
| `0x000` | `uart_to_spi_head` (written by context 0) |
| `0x004` | `uart_to_spi_tail` (written by context 1) |
| `0x040` | `uart_to_spi_buf[64]` |
| `0x100` | `spi_to_uart_head` (written by context 1) |
| `0x104` | `spi_to_uart_tail` (written by context 0) |
| `0x140` | `spi_to_uart_buf[64]` |
| `0x200` | UART-to-SPI overflow count |
| `0x204` | SPI-to-UART overflow count |
| `0x208` | Init-ready magic (context 0 publishes it after clearing the rings) |

The ready magic is needed because data SRAM is not cleared on reset; context 1
waits for it before touching either ring. Each ring index has exactly one
writer, so no locks are required. On overflow the byte is dropped and the
matching counter increments.

## Other examples

- `hello.s` — writes a counting sequence into data memory and halts
- `two_contexts.s` — two independent timed loops toggling output pins
