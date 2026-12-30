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
| UART | RX = pin 0 (`ui_in[0]`), TX = pin 8 (`uo_out[0]`) | 8N1, LSB first | 218 cycles/bit = 114,678 baud (-0.45% vs 115,200); 10-bit frame 2180 cycles | `uart_tx.s`, `uart_echo.s` | `test_uart_tx_banner`, `test_uart_echo`, `test_uart_tx_bit_timing`, `test_uart_echo_baud_tolerance` |
| SPI | SCLK = pin 9 (`uo_out[1]`), MOSI = pin 10 (`uo_out[2]`), CS = pin 11 (`uo_out[3]`), MISO = pin 1 (`ui_in[1]`) | Mode 0 (CPOL=0, CPHA=0), MSB first | 26 cycles/bit = 961,538 Hz; SCLK high 12, low 14; CS setup 26 cycles | `spi_tx.s` | `test_spi_tx_and_rx`, `test_spi_bit_timing` |
| I2C | SCL = pin 16 (`uio[0]`), SDA = pin 17 (`uio[1]`) | 7-bit address, controller write/read, repeated START, ACK/NACK | 64 cycles/bit = 390,625 Hz (Fast-mode); SCL low 34, high 30; 72-cycle byte boundaries; 36-cycle START setup; SDA changes 22 cycles before SCL rises, read data sampled 18 cycles after it rises | `i2c_write.s`, `i2c_read.s` | `test_i2c_write`, `test_i2c_read`, `test_i2c_write_nack`, `test_i2c_bit_timing`, `test_i2c_read_repeated_start_timing` |
| UART <-> SPI bridge | UART pins plus SPI pins | Two contexts, shared-memory rings | UART 218 cycles/bit; SPI 26 cycles/bit | `bridge_uart_spi.s` | `test_bridge_uart_spi_one_byte`, `test_bridge_uart_spi_multibyte`, `test_bridge_uart_spi_sixteen_bytes`, `test_bridge_reset_mid_transfer`, `test_bridge_uart_to_spi_ring_full` |
| Workbench | UART pins plus SPI pins and capture input | Control context + timing-critical data context | UART 218 cycles/bit; SPI 26 cycles/bit; capture every 10 cycles (2.5 Msps) | `workbench.s` | `test_workbench_ping_and_spi`, `test_workbench_capture` |
| Role handoff | UART pins plus capture input | Two contexts each run both shell and data roles | UART 218 cycles/bit; capture every 10 cycles, with a deterministic +1 cycle phase step at the mid-capture handoff | `role_handoff.s` | `test_role_handoff_live_swap_and_back` |
| Supervisor | UART pins plus shared `dmem` heartbeat | Supervisor/watchdog + worker contexts | Watchdog handoff measured at 6,571 cycles (~263 µs) | `supervisor.s` | `test_supervisor_watchdog_image_replacement` |
| Fused glitch injector | UART shell on pins 0/8; glitch output pin 9 | Two contexts arm the same even `WAITABS` deadline and XOR the same pin | Context 0 toggles at `T`, context 1 at `T + width`; sweeps position and odd width, `width = 1` gives one 40 ns high pulse | `glitch_inject.s` | `test_glitch_inject_sweep`, `test_glitch_inject_odd_deadline_flips_order`, `test_single_context_cannot_make_1_cycle_pulse`; `glitch_inject.timing.yaml` |

I2C is open-drain: `PIN_OUT` bits 16/17 stay zero, `PIN_DIR` bit = 1 pulls the
line low and bit = 0 releases it to the external pull-ups. Direction changes use the
atomic `PIN_DIR_SET`/`PIN_DIR_CLR` registers so one line or context does not clobber
direction bits owned by another.

Timing certificates live next to the examples (`*.timing.yaml`). Generate one
with `python -m janus timing programs/uart_tx.s --check`; to get a portable artifact,
write JSON with `--format json -o uart.cert.json` and verify it with
`python -m janus timing --verify uart.cert.json --source programs/uart_tx.s --quiet`.
The certificate embeds a contract, finite witness trace, data-memory write records and,
for a scenario spec such as `workbench.timing.yaml` or `role_handoff.timing.yaml`, the
resolved input schedule bound by digest. The verifier recomputes every check without
rerunning the ISS; see [`docs/timing.md`](../docs/timing.md) for the schema, verification
rules and scope. CI both checks and verifies every spec, and
`test_timing_certificates_match_rtl` asserts that the RTL pin edges match the ISS
certificate. For the workbench capture certificate, `test_workbench_capture` separately
asserts the 8-store, 10-cycle cadence observed on the RTL data-memory write port; for the
role-handoff certificate, `test_role_handoff_live_swap_and_back` asserts the per-store
issuer contexts and offsets on the same port.

The glitch-injector specification uses the `wait_deadline` constraint: both contexts must
arm `WAITABS` on even deadlines. An odd position flips which context fires first; the
certificate still shows a one-cycle pulse but the parity contract rejects it. The
width-1 certificate also requires the two deadlines to be equal; width 3 has two even
deadlines two cycles apart and is covered by the cocotb sweep and timing tests.

`test_protocol_programs_lockstep` also runs `uart_tx.s`, `spi_tx.s` and
`i2c_write.s` on the RTL and the Python ISS cycle-for-cycle and compares both
architectural state and data memory.

## Role-fluid demos

The same two contexts are composed four ways without RTL changes. Full memory layouts,
command sets and evidence are in [`docs/role-fluid.md`](../docs/role-fluid.md).

### Bridge — `bridge_uart_spi.s`

Context 0 is a UART peer and context 1 is an SPI master. Bytes move through two
single-producer/single-consumer rings in data memory:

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
matching counter increments. The tests cover 1, 4 and 16 paced bytes each way,
reset mid-transfer, and a ring-full drop.

### Workbench — `workbench.s`

Context 0 parses line-based UART commands and publishes requests in shared
memory; context 1 performs SPI transfers and pin capture. Commands are:

```
PING                 -> PONG
SPI.W <hex bytes>    -> S <hex MISO bytes>
CAP <n>              -> C <hex PIN_IN samples>
```

`CAP` samples `PIN_IN` every 10 cycles (2.5 Msps at 25 MHz) into a 256-word
buffer, covering 102.4 µs. `SPI.W` accepts 1–31 hex bytes on SPI mode 0 and
returns the MISO bytes. The tests check PING, a two-byte SPI transfer with an
independent SPI slave, and an eight-sample capture against both the expected
waveform and data memory.

### Live role handoff — `role_handoff.s`

Both contexts contain the same shell and data-role code. Initially context 0 is the UART
shell and context 1 is the capture data plane. Commands are:

```
PING                 -> PONG
WHO                  -> I 0 or I 1 (reads IO_CTX_ID)
CAP <n>              -> C <hex PIN_IN samples>    (1 <= n <= 256)
CAPM <n>             -> C <hex PIN_IN samples>    (even 2 <= n <= 256)
```

`CAPM` splits the capture in half: the current data context stores the first half, then
the two contexts swap roles mid-capture and the old shell stores the second half, after
which the old data context becomes the shell and prints the response. A second `CAPM`
swaps the roles back, with no reset, reflash or new image. The shell publishes an absolute
start cycle `S = CYCLE + 401`; the odd constant flips issue-slot parity so `S` belongs to
the data context. The first half stores at `S+2, S+12, ...`; the second starts at `S+43`
because `S+40` belongs to the old data context, giving a deterministic **+1 cycle parity
step** at the handoff (`[0,10,20,30,41,51,61,71]` for `CAPM 8`). Each half keeps the
10-cycle capture stride.

Shared mailbox: `0x000` command (2 CAP, 3 CAPM), `0x004` argument, `0x008` status, `0x00C`
ready magic `0x4A4E`, `0x010` start cycle, `0x014` stride 10, `0x018` split, `0x100`
capture buffer, `0x500` line buffer. `test_role_handoff_live_swap_and_back` sends `WHO`
and `CAPM 8`, verifies the UART response against data memory, monitors the RTL write port
for the eight stores and their issuing contexts, then checks `WHO`, a normal `CAP 4` in
the new shell context, a second `CAPM 8` with swapped contexts, and `WHO` again.
`programs/role_handoff.timing.yaml` certifies the first handoff's per-store contexts and
offsets.

### Supervisor — `supervisor.s`

Context 0 services single-character UART commands (`S` status, `P` pause) and
watches context 1's heartbeat in shared memory. If the worker stops
heartbeating, 64 unchanged polls make the supervisor write `0x4A4E5553` to
`BOOT_REQ`; the bootloader takes over, and a replacement image can be loaded
over the same UART pins without an external reset. In the test the measured
pause-to-handoff latency is 6,571 cycles (~263 µs). This replaces the whole
image (both contexts), not context 1 in isolation; the watchdog is firmware in
context 0, not a hardware block.

### Fused glitch injector — `glitch_inject.s`

One image runs a UART command shell in context 0 and a fused partner in context 1. The host
sends `G <position> <width>`, where `position` is an even offset and `width` is a positive
odd pulse width. Both contexts arm absolute `WAITABS` deadlines derived from the same even
base cycle; context 0 toggles pin 9 at `T` and context 1 toggles it again at `T + width`.
For `width = 1` the two writes are one 25 MHz cycle (40 ns) apart, inside an 80 ns window;
one context alone issues only every second cycle and cannot make that pulse. The shell
replies `OK`. An odd position makes both deadlines odd and flips which context fires first;
`programs/glitch_inject.timing.yaml` requires even deadlines and rejects that case. Details
and the RTL tests are in [`docs/role-fluid.md`](../docs/role-fluid.md).

## Other examples

- `hello.s` — writes a counting sequence into data memory and halts
- `two_contexts.s` — two independent timed loops toggling output pins
