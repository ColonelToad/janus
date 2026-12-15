# JANUS architecture

Status: ISA v0.1 and the host toolchain are implemented. The two-context RTL core, both
SRAMs and the pin block are in place, and the 25 MHz hardened build meets timing. The UART
bootloader and the protocol firmware library are the next milestones.

Target: 8x4 tiles (~1.0 mm²) on IHP SG13CMOS5L, using Tiny Tapeout's `ttihp27a` flow.

## Goals

1. **Reprogrammable after fabrication.** No fixed protocol blocks; protocols live in
   firmware.
2. **Cycle-accurate timing.** Firmware can place pin transitions on exact cycles.
3. **Concurrency.** Two protocol engines can run at once.
4. **Verifiable.** RTL, assembler and simulator share one ISA definition and a lockstep
   test harness.

## Block sketch

```
                 +---------------------------------------------+
  host UART ---->| bootloader FSM ---> instruction SRAM        |
                 |                                             |
  pins <-------->| GPIO / edge detect <--- core (2 contexts)   |
                 |        ^                    |               |
                 |        |                    v               |
                 |   cycle counter         data SRAM           |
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
- The two macros cost about 220k µm² of the ~1.0 mm² tile, leaving most of the area for
  logic. They follow Tiny Tapeout's official
  [`ttihp-cmos5l-sram-example`](https://github.com/TinyTapeout/ttihp-cmos5l-sram-example)
  integration (black-box declaration, behavioural simulation model, macro placement and
  the `ExtendPowerStripes` PDN step).
- No caches and no interrupts in the MVP. Polling and timed waits are enough for UART,
  SPI and I2C.

The SRAMs are single-port with registered reads. Instruction fetch is therefore a
two-stage pipeline per context: a context presents its next PC on its slot, and executes
the instruction fetched two cycles earlier on its next slot. That still yields one issued
instruction per context per two cycles (1 IPC across both contexts). Load data arrives one
cycle after the address, which is hidden by the same slot spacing with a forwarding path
to the next instruction. The ISS models the architectural result, and the lockstep harness
accounts for the startup bubbles.

The bootloader owns both SRAM ports while the core is held. It loads code and initial data,
sets both context PCs, and releases the core.

The first core will be a simple multi-cycle machine that issues at most one instruction
per context slot. This keeps the ISS model exact: one instruction per slot, memory access
in the same slot, and no pipeline hazards to model.

## Timing model

`CYCLE` is a free-running 32-bit counter at the core clock. It wraps about every 172
seconds at 25 MHz, which is far longer than any protocol transaction.

- `WAITREL rs` stalls the issuing context until `CYCLE >= issue_cycle + rs`.
- `WAITABS rs` stalls until `CYCLE >= rs`.
- `WAITPIN rs1, rs2` stalls until an edge appears on any pin selected by `rs1`, or until
  `CYCLE >= rs2` when `rs2` is non-zero. Edge flags are sticky and cleared by writing one
  to `PIN_EDGE`.

Because a context resumes on its next own slot, a wait of `n` cycles from an even slot
returns on the next even cycle at or after the deadline. Firmware examples and the ISS
account for this explicitly; the assembler does not hide it.

## I/O

24 pins:

- pins 0-7 are `ui_in[0:7]`, input only
- pins 8-15 are `uo_out[0:7]`, output only
- pins 16-23 are `uio[0:7]`, bidirectional

`PIN_OUT`, `PIN_DIR`, `PIN_SET`, `PIN_CLR` and `PIN_XOR` control the output level and
direction. `PIN_IN` returns the synchronized input levels. `PIN_EDGE` records a one-bit
sticky flag per input-capable pin whenever the synchronized value changes.

No shift engines or CRC assist in the MVP. Bit-banging at 25 MIPS per context is enough
for UART, SPI and I2C, and software keeps the RTL small and the write-up simple.

## Boot flow (planned; not yet in the RTL)

On reset the core is held while a small hardware bootloader listens on `uio[0]` and
`uio[1]` at a fixed baud rate. The host sends a little-endian image introduced by the
magic value `0x4A414E5553` ("JANUS"). The image header carries the entry point for each
context and the code length; the bootloader writes the code into instruction memory,
checks the image and releases the core.

Firmware can write `0x4A4E5553` to `BOOT_REQ` to hand the pins back to the bootloader and
load a new image without resetting the chip. That is the reprogrammability demo.

The host is expected to be the Tiny Tapeout demo-board MCU, but the packet format is
documented so any host can load a program.

## Toolchain

- `isa/isa.yaml` — single source of truth for encodings, semantics, aliases, memory map
  and pin map.
- `tools/gen_isa.py` — generates `src/isa_pkg.sv` and `docs/isa.md`; CI verifies they are
  current.
- `sw/janus/assembler.py` — two-pass assembler with labels, expressions, directives and
  aliases.
- `sw/janus/iss.py` — cycle-accurate two-context ISS, used as the reference model for
  RTL/ISS lockstep.
- `sw/janus/__main__.py` — `asm`, `run`, `disasm` and `isa` commands.
- `programs/` — example firmware, starting with `hello.s` and `two_contexts.s`.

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
   independent models.
5. **Gate-level simulation** — rerun the protocol tests on the hardened netlist.
6. **Tiny Tapeout precheck and GDS** — the sanctioned flow in GitHub Actions.

Formal properties are optional and not on the critical path.

## Timing

The first hardened attempt used a 20 ns period (50 MHz). Post-route static timing analysis at
the `nom_slow_1p08V_125C` corner reported WNS -7.6 ns and TNS -7.3 us over 1277 endpoints,
while `nom_typ_1p20V_25C` closed at +2.4 ns and `nom_fast_1p32V_m40C` at +7.1 ns. Every
violating path started at the same instruction-register bit and ended in the fetch address or
register-file write data, so the bottleneck is the single-cycle path through decode, the
register-file read mux, the ALU/branch logic and the PC adder.

The hardened build therefore runs at 40 ns (25 MHz), which leaves about 12 ns of margin at the
slow corner and is still two orders of magnitude faster than the protocol bit rates in the
MVP (115200 baud UART, 1 MHz SPI, 400 kHz I2C). Reaching 50 MHz needs a decode pipeline stage,
which also brings load-use forwarding back into the ISS model; that is a post-MVP change.

## Open decisions

- Final data-memory size and whether it is flop-based or an SRAM macro.
- Bootloader baud rate and packet layout.
- Pin assignment conventions for each protocol demo.
- Second-context go/no-go after the first protocol demos work.
