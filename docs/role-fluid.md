# Role-fluid modes

JANUS has two hardware contexts and one frozen RTL design. The same pair of contexts is
used three different ways by firmware; none of the role changes touches RTL.

| Mode | Context 0 | Context 1 | What changes at runtime |
|---|---|---|---|
| [Bridge](#bridge) | UART peer | SPI peer | Bytes cross through two shared-memory rings in both directions |
| [Workbench](#workbench) | UART command/control plane | Exact-timing SPI and capture data plane | A host shell drives a timing-critical data plane |
| [Supervisor](#supervisor) | Heartbeat monitor, watchdog and UART commands | Worker heartbeat | A stalled worker makes the supervisor hand back to the bootloader for a new image |

All three demos run on the 25 MHz hardened design (RTL commit `8f7c894`, the GDS/GL-green
build). The context schedule is deterministic: context 0 issues on even cycles and context
1 on odd cycles.

## Bridge

`programs/bridge_uart_spi.s` connects a UART host on pins 0/8 to an SPI mode-0 device on
pins 9/10/11/1. Context 0 owns UART, context 1 owns SPI, and the two transfer bytes through
single-producer/single-consumer rings in shared data memory.

| Address | Meaning |
|---|---|
| `0x000` | `uart_to_spi_head` (written by context 0) |
| `0x004` | `uart_to_spi_tail` (written by context 1) |
| `0x040` | `uart_to_spi_buf[64]` |
| `0x100` | `spi_to_uart_head` (written by context 1) |
| `0x104` | `spi_to_uart_tail` (written by context 0) |
| `0x140` | `spi_to_uart_buf[64]` |
| `0x200` | UART-to-SPI overflow counter |
| `0x204` | SPI-to-UART overflow counter |
| `0x208` | Init-ready magic `0x4A4E`, published by context 0 |

Each ring stores 64 bytes but holds up to 63 entries because `next_head == tail` denotes
full. Each index has exactly one writer, so no locks are needed. On a full ring the byte is
dropped and the matching overflow counter increments. Context 0 clears the pointers and
publishes the ready magic last; context 1 waits for that magic before using the rings,
because data SRAM is not cleared by reset.

Evidence in `test/test_bridge.py` (independent pin-level UART and SPI agents):

- `test_bridge_uart_spi_one_byte`: one byte crosses UART → SPI and the MISO reply returns.
- `test_bridge_uart_spi_multibyte`: four paced bytes each way, with both overflow counters
  still zero.
- `test_bridge_uart_spi_sixteen_bytes`: sixteen paced bytes each way, both directions
  matching and both ring pointers at 16.
- `test_bridge_reset_mid_transfer`: a reset during a UART frame leaves no stale byte; the
  next byte crosses cleanly.
- `test_bridge_uart_to_spi_ring_full`: with context 1 parked and 63 queued bytes, the next
  byte is dropped and the overflow counter increments.

## Workbench

`programs/workbench.s` splits a UART command plane from a timing-critical data plane.
Context 0 reads newline-terminated ASCII commands over UART, parses them and publishes
requests in shared memory. Context 1 executes the time-sensitive work and publishes status.

Commands:

| Command | Reply | Notes |
|---|---|---|
| `PING` | `PONG\r\n` | Control plane only |
| `SPI.W <hex bytes>` | `S <hex MISO bytes>\r\n` | 1–31 bytes, SPI mode 0, MSB first |
| `CAP <n>` | `C <hex samples>\r\n` | 1–256 samples of `PIN_IN` |

Capture samples every 10 cycles, a 2.5 Msps sample rate at 25 MHz; the full 256-sample
buffer covers 102.4 µs. The timing is uniform because the capture loop fills the context's
two-cycle issue slot. In `test/test_workbench.py`, `test_workbench_capture` toggles an
external pin every 20 cycles and checks an eight-sample dump against both the expected
square wave and the raw data-memory words. The test also verifies the recorded stride is
exactly 10 cycles and the start cycle was recorded.

`test_workbench_ping_and_spi` checks the command plane (`PING` → `PONG`) and a two-byte
`SPI.W` transfer against an independent SPI slave agent, including MISO return.

The role-level capture claim is also a finite-scenario certificate,
`programs/workbench.timing.yaml`. It fixes entry `ctx0`/`ctx1`, a 13,600-cycle horizon and
63 input transitions (`CAP 8\r` on `ui_in[0]` at 218 cycles/bit from cycle 200, then
`ui_in[2]` toggling every 20 cycles from cycle 13,000). Its single `write_cadence`
constraint claims eight context-1 stores to `dmem[0x100+4*i]` every 10 cycles. The ISS
records those stores at cycles 13,351..13,421 with values `[1,1,5,5,1,1,5,5]`;
`test_workbench_capture` also monitors the RTL data-memory write port and asserts the same
eight addresses, raw values and 10-cycle cadence. See [timing.md](timing.md) for the
certificate format and scope.

Shared data memory:

| Address | Meaning |
|---|---|
| `0x000` | request command (0 idle, 1 SPI transfer, 2 capture) |
| `0x004` | argument: byte count or sample count |
| `0x008` | status (0 busy, 1 done, 2 unknown command) |
| `0x00C` | ready magic `0x4A4E` |
| `0x010`, `0x014` | capture start cycle, capture stride (10) |
| `0x020`, `0x040` | SPI transmit and receive buffers |
| `0x0A0` | link scratch |
| `0x100` | 256-word capture buffer |
| `0x500` | 64-byte line buffer |

## Supervisor

`programs/supervisor.s` turns the contexts into a supervisor and a worker. Context 0
services UART commands, monitors a heartbeat in shared memory and runs a software watchdog.
Context 1 increments the heartbeat while running.

Commands are single characters:

| Command | Replies | Effect |
|---|---|---|
| `S` or `s` | `S <heartbeat low byte hex>\r\n` | Read the current heartbeat |
| `P` or `p` | `P\r\n` | Set the pause flag, then let the watchdog expire |

The worker writes the heartbeat at `0x000`; the supervisor polls UART with a 64-cycle
timeout and counts unchanged-heartbeat polls at `0x004`/ready magic `0x008`. After 64
unchanged polls (64-cycle poll timeout each) it writes `0x4A4E5553` to `IO_BOOT_REQ`
(`0x8024`). The bootloader raises `boot_hold`, takes both SRAM ports and accepts a
replacement image over the same UART pins. No external reset is applied and the board
stays powered.

Evidence in `test/test_supervisor.py`:

- `test_supervisor_watchdog_image_replacement`: heartbeat advances between status queries;
  `P` pauses the worker; the supervisor replies then writes `BOOT_REQ`; the test waits for
  the loader to take hold and returns to idle; a replacement image is sent over UART,
  acknowledged with `K`, started at its entry points, writes `0x5A` to data memory and
  halts. Measured pause-response-to-handoff latency is **6,571 cycles** (about 263 µs at
  25 MHz); the test asserts an upper bound of 10,000 cycles.

Limitations, stated explicitly:

- The bootloader replaces the **whole image**, including both contexts. This is
  supervisor-triggered image replacement over UART without an external reset, not an
  isolated context-1 hot-swap.
- The watchdog is firmware, not a hardware block; it lives in context 0 and therefore
  verifies context 1's progress, not context 0's own liveness.
- For test speed the test preloads the supervisor image and puts the bootloader FSM in
  `S_RUN`, matching the state after a normal boot. The ordinary reset-to-bootloader path
  and the firmware `BOOT_REQ` re-entry path are covered by `test/test_boot.py`
  (`test_boot_loads_and_runs`, `test_boot_reentry`).

## Running the demos

```sh
cd test
make WAVES=0 COCOTB_TEST_MODULES=test_bridge
make WAVES=0 COCOTB_TEST_MODULES=test_workbench
make WAVES=0 COCOTB_TEST_MODULES=test_supervisor
```

The full RTL suite runs all modules via `make WAVES=0`. `test/Makefile` includes
`test_bridge`, `test_workbench` and `test_supervisor` alongside the core, bootloader and
protocol modules.
