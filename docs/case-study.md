# JANUS: two contexts, three roles, one frozen chip

JANUS is a programmable 32-bit protocol emulator for the Jane Street / Tiny Tapeout
competition. Most protocol-emulator designs scale by adding engines or protocol blocks.
JANUS asks a different question: **how much behavior can the same two contexts express by
changing roles?** The answer is a UART ↔ SPI bridge, a shell-driven SPI/capture workbench,
and a supervisor/worker pair that reflashes the chip over UART without an external reset —
all in firmware on one unchanged RTL design.

| | |
|---|---|
| Target | IHP SG13CMOS5L via Tiny Tapeout, March 2027 shuttle |
| Area / clock | 8x4 tiles; 1.225 mm² die; 25 MHz (40 ns) |
| RTL | SystemVerilog, top `tt_um_coloneltoad_janus`, commit [`8f7c894`](https://github.com/ColonelToad/janus/commit/8f7c894145ed52ad34e217fbd8ef1d32d48e66ce) |
| Memory | 1024x32 instruction SRAM (4 KB) + 512x32 data SRAM (2 KB), both IHP macros |
| Implementation | 21,275 placed standard cells + 2 SRAM macros; 43.4% placed utilization |
| Sign-off | GDS, precheck **10/10**, and gate-level boot smoke **pass** ([run 50667495627](https://github.com/ColonelToad/janus/actions/runs/50667495627), [evidence](evidence/gds-8f7c894.md)) |
| Tests | **58** Python tests, **32/32** RTL cocotb tests, **3/3** timing certificates verified ([CI 51395908207](https://github.com/ColonelToad/janus/actions/runs/51395908207)) |

## Architecture in one minute

JANUS is a small custom processor built for cycle-accurate pin timing. Firmware drives all
24 digital pins directly, so protocols live in programs rather than fixed silicon blocks.

- Fixed-width 32-bit ISA; 16 registers per context (`r0` zero, `r15` link); one assembly
  source in [`isa/isa.yaml`](../isa/isa.yaml) generates the RTL constants and
  [ISA reference](isa.md).
- **Two hardware contexts** share instruction memory, data memory and the pin block, with
  separate PCs, register files and wait states. Context 0 issues on even cycles and
  context 1 on odd cycles. A stalled context leaves its own slot idle; it never steals the
  other context's slot, so issue timing is deterministic.
- A free-running 32-bit `CYCLE` counter plus `WAITREL`, `WAITABS` and `WAITPIN` give
  firmware exact cycle waits and pin-edge wakeups. Per-pin direction control and sticky
  edge flags let firmware bit-bang protocols without shift or CRC accelerators.
- A UART bootloader on `ui[0]`/`uo[0]` loads code and initial data into both SRAMs,
  checks a 4-byte CRC-32, and starts both contexts. Firmware can write `BOOT_REQ` to hand
  back to the loader and accept a new image with no external reset.
- The design was hardened at 25 MHz. The accepted GDS run reports +9.11 ns setup slack at
  the slow corner, 0 setup/hold violations and a 40.78 MHz slow-corner Fmax estimate.

The result is a chip with very little protocol-specific hardware but enough timing control
to make UART, SPI, I2C and new firmware-defined protocols practical.

## One pair of contexts, three roles

```
bridge      context 0: UART peer  <== two shared-memory rings ==>  SPI peer :context 1
workbench   context 0: UART shell <== request/status mailbox ==>  SPI + capture :context 1
supervisor  context 0: heartbeat/watchdog/UART --BOOT_REQ--> bootloader (whole image)
```

Shared data memory and the fixed alternating slots make composition cheap: each mailbox or
ring has one writer per index, so the examples use no locks. Full layouts, commands and test
details are in [role-fluid.md](role-fluid.md) and [programs/README.md](../programs/README.md).

### 1. Bridge — `programs/bridge_uart_spi.s`

Context 0 is a UART peer on pins 0/8; context 1 is an SPI mode-0 master on pins 9/10/11/1.
Two 64-byte single-producer/single-consumer rings carry bytes in both directions; each ring
holds 63 entries because `next_head == tail` means full. A full ring drops the byte and
increments its overflow counter. Tests with independent pin-level UART and SPI agents prove:

- 1, 4 and 16 paced bytes cross each way, with the MISO reply returning over UART and both
  overflow counters at zero.
- A reset in the middle of a UART frame leaves no stale byte; the next byte crosses cleanly.
- With context 1 parked and 63 bytes queued, the next byte is dropped and the overflow
  counter increments.

### 2. Workbench — `programs/workbench.s`

Context 0 is a line-oriented UART command plane; context 1 is the time-critical SPI and
capture engine. A request/status mailbox couples them.

| Command | Reply | Behavior |
|---|---|---|
| `PING` | `PONG` | Control-plane round trip |
| `SPI.W <hex>` | `S <hex MISO>` | 1–31 bytes, SPI mode 0, MSB first |
| `CAP <n>` | `C <hex samples>` | 1–256 `PIN_IN` samples |

`CAP` samples every **10 cycles** — 2.5 Msps at 25 MHz — so its 256-word buffer spans
102.4 µs. Tests check `PING`, a two-byte `SPI.W` against an independent SPI slave, and an
eight-sample capture against both an externally toggled square wave and the raw data-memory
words. The recorded stride is exactly 10 cycles and the start cycle is recorded.

### 3. Supervisor — `programs/supervisor.s`

Context 0 services UART commands (`S` status, `P` pause), watches a shared-memory heartbeat
and runs a firmware watchdog. Context 1 increments the heartbeat. After 64 unchanged polls
(64-cycle poll timeout each), the supervisor writes `0x4A4E5553` to `BOOT_REQ`; the
bootloader takes over, accepts a replacement image over the same UART pins and starts it.
In `test_supervisor_watchdog_image_replacement` the measured pause-reply-to-loader-handoff
latency is **6,571 cycles** (about 263 µs), asserted below 10,000 cycles. The replacement
writes `0x5A` to data memory and halts without an external reset.

This is supervisor-triggered **whole-image replacement**, not per-context hot-swap, and the
watchdog is firmware in context 0 watching context 1. These limits are stated everywhere
the mode is described.

## Checkable timing certificates

A timing claim should come with something a consumer can check. `janus timing` emits a
three-part artifact for each protocol example:

- **Contract** — declarative cycle constraints (grid, period, pulse width, offset, frame)
  in YAML, embedded canonically in the certificate.
- **Witness** — ISA/image digests, simulated cycle count, cycle-stamped pin edges and the
  instruction issue trace from the cycle-accurate ISS.
- **Checker** — `janus timing --verify` re-evaluates the embedded contract against the
  witness **without rerunning the ISS**, validates edge structure and digests, rejects
  changed edges/verdicts/checks/slacks, and optionally binds the certificate to the
  assembled source image. Stored verdicts are never trusted.

| Program | Timing contract | Checks | Simulated cycles | Result |
|---|---|---|---:|---|
| `uart_tx.s` | 218 cycles/bit (114,678 baud, −0.45% vs 115,200), 7 frames | grid + frame | 15,283 | PASS, slack 0 |
| `spi_tx.s` | 26 cycles/bit (961,538 Hz), high 12 / low 14, CS setup | period, pulse widths, offset | 1,057 | PASS, slack 0 |
| `i2c_write.s` | 62 cycles/bit (403,226 Hz), SCL high 30, START setup | period + boundary, pulse width | 2,431 | PASS, slack 0 |

```sh
export PYTHONPATH=sw
python -m janus timing programs/uart_tx.s --check
python -m janus timing programs/uart_tx.s --format json -o /tmp/uart.cert.json
python -m janus timing --verify /tmp/uart.cert.json --source programs/uart_tx.s --quiet
```

The certificate is **finite-trace evidence, not a formal proof**. It shows that for the
recorded execution, the witness satisfies the declared contract, and that the output is
self-consistent. Separately, `test_timing_certificates_match_rtl` captures top-level RTL
pins and asserts that every signal's edge list matches the ISS certificate after
normalizing the initial edge. Tests also cover a deliberately broken UART timing constant:
its failing certificate is valid and verifies as a failing claim, returning non-zero. See
[timing.md](timing.md) for the schema, verification rules and scope.

## Verification summary

| Layer | What it checks | Result |
|---|---|---|
| Toolchain tests | Assembler, ISA generation, ISS semantics, waits, timing checks, certificate tamper cases | **58 passed** (`pytest sw/tests`) |
| RTL cocotb | 6 core, 6 bootloader, 12 protocol/lockstep/cert-RTL, 8 role-fluid tests on top-level pins | **32/32 passed** (`make WAVES=0`) |
| Timing certificates | 3 specs checked, generated and verified; changed witness/verdict/contract/source rejected | **3/3 verified**, tamper tests pass |
| Gate-level | Hardened netlist boots a smoke image over UART and drives expected pins | **1 passed** |
| GDS / precheck | Sanctioned Tiny Tapeout `ttihp27a` flow on commit `8f7c894` | **4/4 jobs success**, precheck **10/10** |
| Static/STA | Slow-corner setup/hold WNS | **+9.11 ns / +0.64 ns**, 0 violations |

Protocol tests use independent pin-level UART, SPI and I2C agents rather than checking
firmware internals. `test_protocol_programs_lockstep` runs the same UART/SPI/I2C images on
RTL and the Python ISS cycle-for-cycle, comparing architectural state and data memory.
Constrained-random instruction streams extend the lockstep check. Reproduce everything
from the repository root:

```sh
python -m pytest sw/tests -q
( cd test && make WAVES=0 )
PYTHONPATH=sw python -m janus timing programs/uart_tx.s --check
```

## What is not claimed

- **No silicon or FPGA validation.** Evidence is RTL simulation, one gate-level boot smoke
  test, and the hosted GDS/precheck flow. The chip has not been fabricated.
- **25 MHz, not 60 MHz.** The 50 MHz attempt failed setup at the slow corner; closing it
  needs a decode pipeline and an ISS update, which we deliberately left out of the MVP.
- **Supervisor mode replaces both contexts.** It is whole-image reflash over UART without
  an external reset, not isolated per-context replacement; the watchdog is firmware in
  context 0. The supervisor demo test preloads its image and starts the loader in `S_RUN`
  for speed, while ordinary reset-to-boot and re-entry paths are covered by boot tests.
- **Finite protocol coverage.** UART 8N1 TX/echo, SPI mode 0 MSB-first, I2C 7-bit
  controller read/write with ACK/NACK. This is not a full conformance suite, and the timing
  certificates are finite-trace checks rather than formal proofs.
- **Sanctioned-flow sign-off only.** GDS, precheck and the gate-level smoke pass; the STA
  metrics still report nonzero max-slew/cap/fanout counts, so no independent custom
  sign-off is claimed.
- **Where the evidence lives.** [GDS evidence and checksums](evidence/gds-8f7c894.md),
  [role-fluid modes](role-fluid.md), [timing certificates](timing.md),
  [bootloader protocol](boot.md), [architecture](architecture.md), and the
  [GDS viewer](https://coloneltoad.github.io/janus/).

## AI-tool disclosure

AI coding assistants were used for implementation, documentation and test scaffolding.
Correctness claims do not rest on generated text: the single-source ISA generator, RTL/ISS
lockstep comparisons, independent pin-level agents, tamper-tested certificate verifier and
hosted GDS/precheck/gate-level run are all executable checks at the submitted commit.
