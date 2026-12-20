# JANUS

A reprogrammable 32-bit protocol engine for the
[Jane Street protocol emulator ASIC competition](https://blog.janestreet.com/protocol-emulator-asic-competition/).

JANUS is a small custom processor designed for cycle-accurate pin timing. Instead of fixed
UART/SPI/I2C blocks, firmware drives the chip's 24 digital pins directly, so new protocols can
be added after fabrication.

> **Status:** ISA v0.1, assembler, cycle-accurate ISS, two-context RTL core, SRAM memories,
> pin block and the UART bootloader with its host image/flash tooling are in place.
> Lockstep simulation and the bootloader tests are green, and the first hardened 25 MHz
> build meets timing. The UART, SPI and I2C protocol firmware library is implemented and
> verified against independent pin-level cocotb agents, and a two-context UART <-> SPI
> bridge prototype moves bytes in both directions. Firmware can be loaded after reset over
> UART on `ui[0]`/`uo[0]`; see [docs/boot.md](docs/boot.md) for the packet format and host
> commands and [programs/README.md](programs/README.md) for the protocol pin/timing matrix.

## Target

| | |
|---|---|
| Process | IHP SG13CMOS5L via Tiny Tapeout |
| Area | 8x4 tiles (~1.0 mm²) |
| Clock | 25 MHz for the first hardened build (50 MHz needs a decode stage; see below) |
| I/O | 8 inputs, 8 outputs, 8 bidirectional |
| Top module | `tt_um_coloneltoad_janus` |
| License | Apache-2.0 |

## Architecture

- Custom 32-bit ISA, 16 registers, 1024x32-bit instruction SRAM (IHP macro)
- 512x32-bit data SRAM (IHP macro), 2048 bytes of byte-addressable data memory
- Two hardware contexts, barrel-interleaved, for concurrent protocols
- 32-bit cycle counter with `WAITREL`, `WAITABS` and `WAITPIN` instructions
- Per-pin direction control, 2-FF synchronizers and sticky edge detection
- UART bootloader on `ui[0]`/`uo[0]` at 115200 baud: loads code and data into both SRAMs,
  checks a CRC-32, and can be re-entered from firmware via `BOOT_REQ`
- Protocols are bit-banged in firmware, so no fixed protocol blocks are needed; UART, SPI
  and I2C libraries and examples live in [`programs/`](programs/)

Protocol targets: UART, SPI (modes 0-3), I2C (controller and target), PS/2, JTAG/SWD.
Stretch goals: low-speed USB and 10BASE-T.

The ISA is defined once in [`isa/isa.yaml`](isa/isa.yaml) and drives the assembler, the ISS,
the RTL package and the reference documentation. See
[docs/architecture.md](docs/architecture.md), [docs/isa.md](docs/isa.md) and
[docs/boot.md](docs/boot.md).

## Toolchain

The assembler and instruction-set simulator are written in Python so they integrate
directly with cocotb and run anywhere. Usage, from the repository root:

```sh
export PYTHONPATH=sw
python -m janus asm programs/hello.s --hex
python -m janus run programs/hello.s
python -m janus run programs/two_contexts.s --entry1 ctx1 --cycles 200
python -m janus disasm hello.bin
python -m janus image programs/hello.s -o hello.img
python -m janus flash programs/hello.s --port /dev/ttyUSB0   # needs pyserial
```

Run the toolchain tests with `python -m pytest sw/tests`. Generated RTL constants and the
ISA reference are refreshed with `python tools/gen_isa.py`; CI checks that they are current.

## Repository layout

| Path | Contents |
|---|---|
| `src/` | SystemVerilog RTL (Tiny Tapeout entry point) |
| `test/` | cocotb core, lockstep and bootloader tests plus Tiny Tapeout harness |
| `isa/` | Single-source ISA definition |
| `sw/` | Python assembler, ISS, boot-image tooling and toolchain tests |
| `sim/` | Formal, gate-level and protocol verification |
| `tools/` | Build-time code generation |
| `programs/` | Example firmware |
| `docs/` | Architecture, ISA and verification documentation |

## Getting started

Prerequisites: Python 3.11+, `cocotb`, and a supported simulator (Icarus Verilog or
Verilator).

```sh
cd test
make                 # Icarus Verilog: core, lockstep and bootloader tests
make WAVES=0         # same, without writing tb.fst (faster iteration)
make SIM=verilator   # needs cocotb's supported Verilator version
```

The cocotb suite drives the core, both SRAMs, the pin block, the bootloader and the
protocol firmware through the real top-level pins: the boot tests send complete images on
`ui_in[0]` and receive the loader's responses on `uo_out[0]`, while the protocol tests use
independent UART, SPI and I2C pin-level agents and a two-context UART <-> SPI bridge test. The toolchain tests do not need a simulator. Gate-level
simulation is run by the `gds` workflow, which builds the netlist, then boots a smoke image
over the same pins (`test/test_gl.py`).

## Continuous integration

The `test` workflow runs on every push. The `gds` and `docs` workflows are manual
(`workflow_dispatch`) so that hardening runs happen deliberately at milestones rather than
on every commit.

## Links

- [Competition announcement](https://blog.janestreet.com/protocol-emulator-asic-competition/)
- [Tiny Tapeout](https://tinytapeout.com/)
- [Tiny Tapeout Verilog template](https://github.com/TinyTapeout/ttihp-verilog-template)

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
