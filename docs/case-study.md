# JANUS: two contexts, fluid roles, one programmable chip

JANUS is a programmable 32-bit protocol emulator for the Jane Street / Tiny Tapeout
competition. Most protocol-emulator designs scale by adding engines or protocol blocks.
JANUS asks a different question: **how much behavior can the same two contexts express by
changing roles?** The answer is a UART ↔ SPI bridge, a shell-driven SPI/capture workbench,
a live role handoff that swaps the shell and data roles mid-capture, and a supervisor/worker
pair that reflashes the chip over UART without an external reset — all in firmware on one
unchanged RTL design.

| | |
|---|---|
| Target | IHP SG13CMOS5L via Tiny Tapeout, March 2027 shuttle |
| Area / clock | 8x4 tiles; 1.225 mm² die; 25 MHz (40 ns) |
| RTL | SystemVerilog, top `tt_um_coloneltoad_janus`, commit [`c0979b7`](https://github.com/ColonelToad/janus/commit/c0979b7760131855bce04fcf53e17276feef4935) |
| Memory | 1024x32 instruction SRAM (4 KB) + 512x32 data SRAM (2 KB), both IHP macros |
| Implementation | 21,049 placed standard cells + 2 SRAM macros; 43.2% placed utilization |
| Sign-off | GDS, precheck **10/10**, and gate-level boot smoke **pass** ([run 52146817464](https://github.com/ColonelToad/janus/actions/runs/52146817464), [evidence](evidence/gds-c0979b7.md)) |
| Tests | **78** Python tests, **39/39** RTL cocotb tests, **5/5** timing certificates verified ([test CI workflow](https://github.com/ColonelToad/janus/actions/workflows/test.yaml)) |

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
- The design was hardened at 25 MHz. The latest GDS run reports +11.36 ns setup slack at
  the slow corner, 0 setup/hold violations and a 38.57 MHz slow-corner Fmax estimate.

The result is a chip with very little protocol-specific hardware but enough timing control
to make UART, SPI, I2C and new firmware-defined protocols practical.

## One pair of contexts, fluid roles

```
bridge      context 0: UART peer  <== two shared-memory rings ==>  SPI peer :context 1
workbench   context 0: UART shell <== request/status mailbox ==>  SPI + capture :context 1
handoff     context 1: data half -> live swap -> context 0: data half (then roles exchanged)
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
words. The recorded stride is exactly 10 cycles and the start cycle is recorded. This mode
also has a **role-level finite-scenario certificate**: fixed entry points and 63 explicit
input transitions drive `CAP 8\r` and validate that context 1 stores the eight captured
words to `dmem[0x100+4*i]` every 10 cycles; the RTL test separately monitors the
data-memory write port for the same eight stores.

### 3. Live role handoff — `programs/role_handoff.s`

Both contexts contain the same shell and data-role code. Context 0 starts as the UART shell
and context 1 as the capture data plane. `WHO` reads the hardware `IO_CTX_ID` (`I 0` or
`I 1`). `CAPM 8` captures eight samples while migrating the work between contexts: the old
data context stores samples 0–3, the contexts swap roles mid-capture, and the old shell
stores samples 4–7; the old data context then becomes the shell and prints the response.
A second `CAPM` swaps the roles back, with no reset, reflash or new image.

The shell publishes an absolute start cycle `S = CYCLE + 401`; the odd constant flips
issue-slot parity so `S` belongs to the data context. Store offsets for `CAPM 8` are
exactly `[0, 10, 20, 30, 41, 51, 61, 71]`, owned by contexts `[1, 1, 1, 1, 0, 0, 0, 0]`.
Each half keeps the 10-cycle stride; the 41-cycle handoff is a deterministic **+1 cycle
parity step** because `S+40` belongs to the old data context. `test_role_handoff.py`
verifies `WHO`, the response against data memory, the RTL data-memory write port and
issuing context for the exact offsets, a normal `CAP 4` after the swap, a second `CAPM 8`
with contexts `[0,0,0,0,1,1,1,1]`, and `WHO` again. A matching finite-scenario certificate
binds the per-store contexts and offsets at tolerance 0.

### 4. Supervisor — `programs/supervisor.s`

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
three-part artifact for each protocol example and for the workbench and live role-handoff
capture claims:

- **Contract** — declarative cycle constraints (grid, period, pulse width, offset, frame,
  and `write_cadence` for ordered data-memory stores) in YAML, embedded canonically in the
  certificate.
- **Witness** — ISA/image digests, simulated cycle count, cycle-stamped pin edges, the
  instruction issue trace and data-memory store records from the cycle-accurate ISS,
  optionally plus the resolved finite scenario (entry points, horizon and explicit input
  changes).
- **Checker** — `janus timing --verify` re-evaluates the embedded contract against the
  witness **without rerunning the ISS**, validates edge structure, scenario inputs and
  store records, rejects changed checks/verdicts/slacks, and optionally binds the
  certificate to the assembled source image. Stored verdicts are never trusted.

| Program | Timing contract | Checks | Simulated cycles | Result |
|---|---|---|---:|---|
| `uart_tx.s` | 218 cycles/bit (114,678 baud, −0.45% vs 115,200), 7 frames | grid + frame | 15,283 | PASS, slack 0 |
| `spi_tx.s` | 26 cycles/bit (961,538 Hz), high 12 / low 14, CS setup | period, pulse widths, offset | 1,057 | PASS, slack 0 |
| `i2c_write.s` | 64 cycles/bit (390,625 Hz), SCL low 34 / high 30, 72-cycle byte boundary, 36-cycle START setup | period + boundary, pulse width | 2,543 | PASS, slack 0 |
| `workbench.s` | `CAP 8` scenario: 8 stores to `dmem[0x100+4*i]` every 10 cycles, context 1 | `write_cadence` | 13,600 | PASS, slack 0 |
| `role_handoff.s` | `CAPM 8` scenario: 8 stores across a live swap, contexts `[1,1,1,1,0,0,0,0]`, offsets `[0,10,20,30,41,51,61,71]` | `write_cadence` with per-store contexts and offsets | 16,100 | PASS, slack 0 |

```sh
export PYTHONPATH=sw
python -m janus timing programs/uart_tx.s --check
python -m janus timing programs/uart_tx.s --format json -o /tmp/uart.cert.json
python -m janus timing --verify /tmp/uart.cert.json --source programs/uart_tx.s --quiet
python -m janus timing programs/workbench.s --check
python -m janus timing programs/role_handoff.s --check
```

The certificate is **finite-trace evidence, not a formal proof**. It shows that for the
recorded execution scenario, the witness satisfies the declared contract, and that the
output is self-consistent. The checker does not rerun firmware or replay scenario inputs:
it trusts the witness producer's execution while validating scenario/input structure,
store records against the recorded store instructions, and every constraint. Separately,
`test_timing_certificates_match_rtl` captures top-level RTL pins and asserts that every
signal's edge list matches the ISS certificate after normalizing the initial edge; the
workbench RTL test observes the data-memory write port and asserts the eight capture stores
are exactly 10 cycles apart, while the role-handoff RTL test asserts the per-store issuing
contexts and offsets across two live swaps. Tests also cover a deliberately broken UART
timing constant and a broken workbench cadence: their failing certificates are valid and
verify as failing claims, returning non-zero. See [timing.md](timing.md) for the schema, verification rules
and scope.

## Verification summary

| Layer | What it checks | Result |
|---|---|---|
| Toolchain tests | Assembler, ISA generation, ISS semantics, waits, timing checks, scenario/cadence, per-store contexts/offsets and certificate tamper cases | **78 passed** (`pytest sw/tests`) |
| RTL cocotb | 10 core, 7 bootloader, 13 protocol/lockstep/cert-RTL, 9 role-fluid tests on top-level pins | **39/39 passed** (`make WAVES=0`) |
| Timing certificates | 5 specs checked, generated and verified; changed scenario/store/context/offset/edge/witness/verdict/contract/source rejected | **5/5 verified**, tamper tests pass |
| Gate-level | Hardened netlist boots a smoke image over UART and drives expected pins | **1 passed** |
| GDS / precheck | Sanctioned Tiny Tapeout `ttihp27a` flow on commit `c0979b7` | **3/3 jobs success**, precheck **10/10** |
| Static/STA | Slow-corner setup/hold WNS; residual max-slew/cap/fanout counts disclosed | **+11.36 ns / +0.66 ns**, 0 setup/hold violations |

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
- **Live role handoff is a firmware role swap.** Both contexts are already running the same
  image; `CAPM` exchanges which context owns the shell and data roles. It is not hardware
  context reconfiguration, context reset or per-context image loading.
- **Finite protocol coverage.** UART 8N1 TX/echo, SPI mode 0 MSB-first, I2C 7-bit
  controller read/write with ACK/NACK. This is not a full conformance suite, and the timing
  certificates for protocol edges plus workbench and live handoff cadence are finite-trace
  checks rather than formal proofs. The checker validates
  witness consistency against the embedded contract and does not rerun firmware or replay
  scenario inputs, and it does not prove RTL equivalence; the RTL links are separate cocotb
  tests.
- **Sanctioned-flow sign-off only.** GDS, precheck and the gate-level smoke pass; the STA
  metrics still report nonzero max-slew/cap/fanout counts, so no independent custom
  sign-off is claimed.
- **Where the evidence lives.** The [project site](https://coloneltoad.github.io/janus/),
  [GDS viewer](https://coloneltoad.github.io/janus/viewer/),
  [GDS evidence and checksums](evidence/gds-c0979b7.md),
  [role-fluid modes](role-fluid.md), [timing certificates](timing.md),
  [bootloader protocol](boot.md), and [architecture](architecture.md).

## AI-tool disclosure

AI coding assistants were used for implementation, documentation and test scaffolding.
Correctness claims do not rest on generated text: the single-source ISA generator, RTL/ISS
lockstep comparisons, independent pin-level agents, tamper-tested certificate verifier and
hosted GDS/precheck/gate-level run are all executable checks at the submitted commit.
