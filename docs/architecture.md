# JANUS architecture

Status: ISA v0.1, the host toolchain and the UART bootloader are implemented. The
two-context RTL core, both SRAMs, the pin block and the loader are in place, the bootloader
tests and lockstep simulation are green, and the 25 MHz hardened build passed GDS,
gate-level simulation and precheck (`c0979b7`). The UART, SPI and I2C firmware library is
verified with independent pin-level agents. The same two contexts run as a UART <-> SPI
bridge, a control/data workbench, a live shell/data role handoff and a supervisor/worker
pair, and `janus timing` emits machine-checkable timing certificates whose edge lists match
the RTL, including role-level finite-scenario store-cadence claims for the workbench
capture loop and the live role handoff.

Target: 8x4 tiles (1.225 mm² die bbox in the `c0979b7` run) on IHP SG13CMOS5L, using Tiny
Tapeout's `ttihp27a` flow.

## Goals

1. **Reprogrammable after fabrication.** No fixed protocol blocks; protocols live in
   firmware.
2. **Cycle-accurate timing.** Firmware can place pin transitions on exact cycles.
3. **Concurrency that composes.** Two hardware contexts can run independent protocols and
   combine into roles: bridge peers, control/data split, live shell/data swap, or
   supervisor/worker.
4. **Verifiable.** RTL, assembler and simulator share one ISA definition, a lockstep
   test harness and checkable timing evidence.

## Block sketch

```
                 +---------------------------------------------+
  host UART ---->| bootloader FSM ---> instruction SRAM        |
                 |        |          \-> data SRAM             |
  pins <-------->| GPIO / edge detect <--- core (2 contexts)   |
                 |        ^                    |               |
                 |        |                    v               |
                 |   cycle counter         data paths          |
                 +---------------------------------------------+
```

## Core

- 32-bit fixed-width instructions, 16 registers per context (`r0` is hardwired zero,
  `r15` is the conventional link register).
- Two hardware contexts. Context 0 issues on even cycles and context 1 on odd cycles. A
  stalled context keeps its slot idle rather than handing it to the other context, so the
  issue cycle of every instruction is predictable.
- Per-context state: PC, register file, wait state and deadline, halted flag.
- Shared state: ALU, decoder, instruction memory, data memory, pin registers, cycle
  counter.
- Instruction memory: IHP `RM_IHPSG13_1P_1024x32` SRAM (1024 words, 4 KB). It is
  written only by the bootloader and read by the fetch stage.
- Data memory: IHP `RM_IHPSG13_1P_512x32` SRAM (512 words, 2 KB).
- The two macros cost about 220k µm² of the 1.225 mm² die bbox, leaving most of the area
  for logic. They follow Tiny Tapeout's official
  [`ttihp-cmos5l-sram-example`](https://github.com/TinyTapeout/ttihp-cmos5l-sram-example)
  integration (black-box declaration, behavioural simulation model, macro placement and
  the `ExtendPowerStripes` PDN step).
- No caches and no interrupts in the MVP. Polling and timed waits are enough for UART,
  SPI and I2C.

The SRAMs are single-port with registered reads. Instruction fetch is therefore a
two-stage pipeline per context: a context presents its next PC on its slot, and executes
the instruction fetched two cycles earlier on its next slot. That still yields one issued
instruction per context per two cycles (1 IPC across both contexts). Load data writes the
register file one cycle after issue, while the other context owns the slot; the destination
context does not execute again until its next slot, so load-use hazards disappear without
interlocks or forwarding. The ISS models the architectural result, and the lockstep harness
accounts for the startup bubbles.

The bootloader owns both SRAM ports while the core is held. It loads code and initial data,
sets both context PCs, and releases the core.

## Timing model

`CYCLE` is a free-running 32-bit counter at the core clock. It wraps about every 172
seconds at 25 MHz, which is far longer than any protocol transaction.

- `WAITREL rs` stalls the issuing context until the counter reaches `issue_cycle + rs`.
- `WAITABS rs` stalls until the counter reaches `rs`.
- `WAITPIN rs1, rs2` stalls until an edge appears on any pin selected by `rs1`, or until
  `rs2` cycles have elapsed from issue when `rs2` is non-zero. Edge flags are sticky and
  cleared by writing one to `PIN_EDGE`.

All three timer comparisons use wrap-safe modular arithmetic: a deadline has passed when
the 32-bit difference `CYCLE - deadline` is zero or positive (sign bit clear). Deadlines and
delays are therefore valid up to `2^31 - 1` cycles away, including across counter wrap.

Because a context resumes on its next own slot, a wait of `n` cycles from an even slot
returns on the next even cycle at or after the deadline. Firmware examples and the ISS
account for this explicitly; the assembler does not hide it. Handing a timing-critical role
from one context to the other therefore incurs a deterministic +1 cycle parity step, which
the live role-handoff capture certifies per store.

## I/O

24 pins:

- pins 0-7 are `ui_in[0:7]`, input only
- pins 8-15 are `uo_out[0:7]`, output only
- pins 16-23 are `uio[0:7]`, bidirectional

`PIN_OUT`, `PIN_DIR`, `PIN_SET`, `PIN_CLR` and `PIN_XOR` control the output level and
direction; `PIN_DIR_SET` and `PIN_DIR_CLR` update direction bits atomically so firmware
changing one pin does not clobber others. `PIN_IN` returns the synchronized input levels.
`PIN_EDGE` records a one-bit sticky flag per input-capable pin whenever the synchronized
value changes.

No shift engines or CRC assist in the MVP. Bit-banging at one instruction every two cycles
per context (12.5 MIPS per context, 25 MIPS aggregate at 25 MHz) is enough for UART, SPI
and I2C, and software keeps the RTL small and the write-up simple.

## Boot flow

On reset the bootloader raises `boot_hold`: the core is held in reset
(`core_rst_n = rst_n && !boot_hold`) and the loader owns both SRAM ports. It listens on
`ui_in[0]` (pin 0, host TX to chip RX) at a fixed 115200 8N1 and answers on `uo_out[0]`
(pin 8, chip TX to host RX). While `boot_hold` is high the pin block clears its output,
direction and edge registers, and the top level masks `uo_out`, `uio_out` and `uio_oe`
(except the loader's UART TX on `uo_out[0]`).

The host sends a little-endian image consisting of a 19-byte header and 4-byte CRC-32
followed by the payload. The header starts with the five magic bytes `"JANUS"`
(`4A 41 4E 55 53` on the wire), a version byte, flags, both context entry word addresses,
and `code_words`/`data_words` counts. The loader writes code words into instruction SRAM
and data words into data SRAM as they arrive, checks the CRC-32 over the header and
payload, and replies `'K'` or `'N'` plus an error code. After a valid image it releases
the core on an odd cycle, so context 0 owns the first even issue slot. A sliding five-byte
window finds the magic even after stray bytes or overlapping partial prefixes, restarting
the CRC state when a complete `JANUS` match is found. A partial packet times out silently
after 10 ms of inter-byte silence.

Firmware can write `0x4A4E5553` to `BOOT_REQ` to hand the chip back to the loader and load
a new image without an external reset. That is the reprogrammability demo. The complete
wire format, error codes and host commands are in [`docs/boot.md`](boot.md).

The host is expected to be the Tiny Tapeout demo-board MCU or a USB-UART adapter, but the
packet format is documented so any host can load a program.

## Role-fluid firmware modes

The two contexts have separate PCs and register files but share data memory and a
deterministic alternating issue slot. That makes the pair composable without new RTL. The
four demonstrated compositions are documented with their memory layouts and measurements in
[`role-fluid.md`](role-fluid.md):

| Mode | Context 0 | Context 1 | Mechanism |
|---|---|---|---|
| Bridge | UART peer | SPI peer | Two lock-free shared-memory rings; overflow counters on full |
| Workbench | UART command/control plane | exact-timing SPI/capture data plane | Request/status mailbox; capture every 10 cycles |
| Live role handoff | UART shell, then data plane | data plane, then UART shell | Mid-capture swap via shared mailbox; deterministic +1 cycle handoff parity step |
| Supervisor | heartbeat monitor, watchdog, UART | worker heartbeat | Watchdog writes `BOOT_REQ`; bootloader replaces the image over UART with no external reset |

All four are firmware-only. In supervisor mode the whole image (both contexts) is replaced
through the bootloader, not context 1 in isolation. The watchdog is firmware in context 0,
not a hardware block. Live role handoff swaps which already-running context owns the shell
and data roles; it is not a hardware context reset or per-context image load.

## Toolchain

- `isa/isa.yaml` — single source of truth for encodings, semantics, aliases, memory map
  and pin map.
- `tools/gen_isa.py` — generates `src/isa_pkg.sv` and `docs/isa.md`; CI verifies they are
  current.
- `sw/janus/assembler.py` — two-pass assembler with labels, expressions, directives and
  aliases.
- `sw/janus/iss.py` — cycle-accurate two-context ISS, used as the reference model for
  RTL/ISS lockstep.
- `sw/janus/flash.py` — boot image builder and serial uploader (`pyserial` optional, only
  needed for uploads).
- `sw/janus/timing.py` — timing-spec loader, edge/write extraction, constraint checker,
  optional finite-scenario runner and Markdown/JSON certificate generator/verifier; see
  [`docs/timing.md`](timing.md).
- `sw/janus/__main__.py` — `asm`, `run`, `disasm`, `isa`, `image`, `flash` and `timing`
  commands.
- `programs/` — example firmware and protocol libraries (`programs/lib/`), including the
  bridge, workbench, role-handoff and supervisor demos, documented in
  [`programs/README.md`](../programs/README.md) and [`role-fluid.md`](role-fluid.md).

Python is used where iteration speed and cocotb integration dominate. C++ or Rust will
only be introduced if a specific tool needs the performance or an existing library makes
it the right choice.

## Verification strategy

1. **Toolchain tests** — assembler encodings, directives, error handling, ISS semantics,
   wait behaviour and context interleaving (`sw/tests`).
2. **RTL/ISS lockstep** — run the same firmware on the RTL and the ISS, compare
   architectural state and pin transitions every cycle.
3. **Constrained-random firmware** — generate valid instruction sequences and compare
   RTL and ISS over long runs.
4. **Protocol agents** — cocotb UART/SPI/I2C masters and slaves check the firmware against
   independent models; the bootloader already has a pin-level UART host model.
5. **Role-fluid tests** — bridge, workbench, live role handoff and supervisor demos
   exercise the same two contexts in four compositions on RTL, including reset recovery,
   overflow, a mid-capture role swap and an image-replacement hand-back over UART. The
   workbench capture test monitors the RTL data-memory write port for the certificate's
   eight-store, 10-cycle cadence; the role-handoff test checks per-store issuing contexts
   and offsets across two live swaps.
6. **Checkable timing certificates** — `janus timing` embeds a declarative contract and
   finite witness trace (edges, instructions, data-memory stores, and optionally a resolved
   input scenario); `janus timing --verify` re-evaluates the contract from the witness
   without rerunning the ISS, validates scenario/store records, rejects tampering, binds
   the assembled image digest and is exercised in CI. The RTL edge-list comparison test
   matches the protocol certificates against simulation pins; the workbench and
   role-handoff cadences are matched by the RTL write-port monitors.
7. **Gate-level simulation** — boot a smoke image over the UART pins on the hardened
   netlist and check its pin outputs. Protocol and role tests run at RTL; the gate-level
   flow is a boot smoke test, not a full protocol rerun.
8. **Tiny Tapeout precheck and GDS** — the sanctioned flow in GitHub Actions.

Formal properties are optional and not on the critical path.

## Timing

The first hardened attempt used a 20 ns period (50 MHz). Post-route static timing analysis at
the `nom_slow_1p08V_125C` corner reported WNS -7.6 ns and TNS -7.3 us over 1277 endpoints,
while `nom_typ_1p20V_25C` closed at +2.4 ns and `nom_fast_1p32V_m40C` at +7.1 ns. Every
violating path started at the same instruction-register bit and ended in the fetch address or
register-file write data, so the bottleneck is the single-cycle path through decode, the
register-file read mux, the ALU/branch logic and the PC adder.

The hardened build therefore runs at 40 ns (25 MHz). In the latest GDS run (`c0979b7`) the
slow corner reports +11.36 ns setup slack and +0.66 ns hold slack with no setup or hold
violations, and the slow-corner Fmax estimate is 38.57 MHz. The MVP firmware uses 218
cycles per UART bit, 26 per SPI bit and 64 per I2C bit (about 115 kbaud, 0.96 MHz and
0.39 MHz respectively). Reaching 50 MHz would need a decode pipeline stage, which changes
the instruction timing model and would require updating the ISS and lockstep tests; that is
a post-MVP change.

## Open items

- Submission packaging and archival of the hardening artifacts by the January 2027 deadline.
- Further protocol firmware can be added without touching RTL. Any RTL change requires a
  new GDS, precheck and gate-level pass before it is claimed as verified.
