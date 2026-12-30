# Role-fluid modes

JANUS has two hardware contexts and one unchanged RTL design. The same pair of contexts is
composed four ways by firmware; none of the role changes touches RTL.

| Mode | Context 0 | Context 1 | What changes at runtime |
|---|---|---|---|
| [Bridge](#bridge) | UART peer | SPI peer | Bytes cross through two shared-memory rings in both directions |
| [Workbench](#workbench) | UART command/control plane | Exact-timing SPI and capture data plane | A host shell drives a timing-critical data plane |
| [Live role handoff](#live-role-handoff) | UART shell, then data plane | Data plane, then UART shell | Both contexts swap shell and data roles mid-capture, then can swap back |
| [Supervisor](#supervisor) | Heartbeat monitor, watchdog and UART commands | Worker heartbeat | A stalled worker makes the supervisor hand back to the bootloader for a new image |

A fifth, **fused-only** demo uses both contexts together on one signal:

| Mode | Context 0 | Context 1 | What changes at runtime |
|---|---|---|---|
| [Glitch injector](#fused-glitch-injector) | UART command shell and first edge | Fused partner and second edge | Both arm one absolute even deadline; together they place two edges 40 ns apart |

All demos run on the 25 MHz hardened design (RTL commit `c0979b7`, the latest
GDS/GL-green build). The context schedule is deterministic: context 0 issues on even cycles and context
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

## Live role handoff

`programs/role_handoff.s` puts the same shell and data-role code in both contexts. Context 0
starts as the UART shell and context 1 as the capture data plane; a `CAPM <n>` command
migrates a live capture between them and swaps roles, and a second `CAPM` swaps back, with
no reset, reflash or new image.

Commands:

| Command | Reply | Notes |
|---|---|---|
| `PING` | `PONG\r\n` | Control-plane round trip |
| `WHO` | `I 0\r\n` or `I 1\r\n` | Reads the hardware `IO_CTX_ID` of the shell context |
| `CAP <n>` | `C <hex samples>\r\n` | 1–256 samples in the current data context |
| `CAPM <n>` | `C <hex samples>\r\n` | Even `2 <= n <= 256`; captures `n/2`, swaps roles, captures `n/2` |

For a capture the shell publishes an absolute target `S = CYCLE + 401` in shared memory.
The odd constant flips issue-slot parity so `S` lands on the data context's slot. The data
context stores samples at `S+2, S+12, ...` every 10 cycles. The old shell takes over the
second half at `S+43`: the nominal `S+40` belongs to the old data context, so live handoff
costs a deterministic **+1 cycle phase step**. For `CAPM 8`, the eight store offsets from
the first store are `[0, 10, 20, 30, 41, 51, 61, 71]`, owned by contexts
`[1, 1, 1, 1, 0, 0, 0, 0]`. After the capture, the old data context re-initializes UART,
waits for status, prints the full response and becomes the shell; the old shell becomes
the data role.

Shared mailbox:

| Address | Meaning |
|---|---|
| `0x000` | command (`0` idle, `2` CAP, `3` CAPM) |
| `0x004` | sample count |
| `0x008` | status (`0` busy, `1` done) |
| `0x00C` | ready magic `0x4A4E` |
| `0x010` | start cycle `S` |
| `0x014` | capture stride (10) |
| `0x018` | split `n/2` |
| `0x100` | 256-word capture buffer |
| `0x500` | 64-byte line buffer |

Evidence in `test/test_role_handoff.py`:

- `test_role_handoff_live_swap_and_back`: `WHO` reports `I 0`; `CAPM 8` while `ui_in[2]`
  toggles returns eight samples matching data memory; a monitor on the RTL data-memory
  write port asserts the eight store addresses, raw values and issuing contexts exactly
  `[1,1,1,1,0,0,0,0]` at offsets `[0,10,20,30,41,51,61,71]`; `WHO` then reports `I 1`; a
  normal `CAP 4` is owned entirely by context 0 every 10 cycles; a second `CAPM 8` swaps
  the roles back with contexts `[0,0,0,0,1,1,1,1]`; and final `WHO` reports `I 0`.
- `programs/role_handoff.timing.yaml` is the matching finite-scenario certificate: 16,100
  cycles, 55 explicit input transitions, and one `write_cadence` check declaring the
  per-store contexts and offsets at tolerance 0. The ISS witness has stores at cycles
  `15,929..16,000` with values `[5,5,1,1,5,5,1,1]`.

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

## Fused glitch injector

`programs/glitch_inject.s` is a fused-only companion to the four split-mode demos. Context
0 is a UART command shell; context 1 waits for commands in shared memory. A host sends
`G <position> <width>`, where `position >= 0` is even and `width >= 1` is odd. The shell
reads `IO_CYCLE` on its even slot, sets an absolute base deadline `T = CYCLE + 256 +
position`, and publishes two deadlines: `T` for context 0 and `T + width - 1` for context
1. Both contexts execute `WAITABS`.

Because context 0 issues on even cycles and context 1 on odd cycles, an even `T` makes
context 0 toggle pin 9 with a `PIN_XOR` at `T` and context 1 toggle it at `T + width` (for
`width = 1`, the deadline `T + 1 - 1` is even, so context 1's first slot at or after it is
the odd cycle `T + 1`). The result is one high pulse of `width` cycles: `width = 1` is a
single 40 ns pulse from two writes inside 80 ns. A single context issues only every other
cycle, so its closest two writes are 80 ns apart.

An odd `position` makes both deadlines odd: context 1 fires first at `T` and context 0
second at `T + 1`. The pulse width is unchanged but the order flips. The timing contract
`programs/glitch_inject.timing.yaml` requires even `WAITABS` deadlines for both contexts;
the odd case is a negative contract test. `test/test_glitch_inject.py` sweeps positions `0` and `4` at width `1` and
position `0` at width `3`, checks the issuing context of each write, checks the odd-deadline
order flip, and confirms a single-context program cannot produce a one-cycle pulse.
`programs/glitch_inject.timing.yaml` is the matching 18,000-cycle certificate: deadlines
`[13592, 13592]` and pin edges at `13592` and `13593`.

## Running the demos

```sh
cd test
make WAVES=0 COCOTB_TEST_MODULES=test_bridge
make WAVES=0 COCOTB_TEST_MODULES=test_workbench
make WAVES=0 COCOTB_TEST_MODULES=test_role_handoff
make WAVES=0 COCOTB_TEST_MODULES=test_supervisor
make WAVES=0 COCOTB_TEST_MODULES=test_glitch_inject
```

The full RTL suite runs all modules via `make WAVES=0`. `test/Makefile` includes
`test_bridge`, `test_workbench`, `test_role_handoff`, `test_supervisor` and
`test_glitch_inject` alongside the core, bootloader and protocol modules.
