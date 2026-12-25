<!---

This file is used to generate your project datasheet. Please fill in the information below and delete any unused
sections.

You can also include images in this folder and reference them in the markdown. Each image must be less than
512 kb in size, and the combined size of all images must be less than 1 MB.
-->

# JANUS: Programmable Protocol Emulator

A reprogrammable 32-bit protocol engine for UART, SPI, I2C and beyond, designed for the
[Jane Street protocol emulator ASIC competition](https://blog.janestreet.com/protocol-emulator-asic-competition/).

## How it works

JANUS is a small custom processor built for cycle-accurate pin timing. Firmware drives the
24 digital I/O pins directly, so new protocols can be added after fabrication instead of
being baked into fixed UART/SPI/I2C blocks.

- 32-bit custom ISA, 16 registers per context, 1024x32-bit instruction and 512x32-bit
  data memory
- Two hardware contexts issued on alternating cycles for concurrent protocol engines
- Global 32-bit cycle counter with `WAITREL`, `WAITABS` and `WAITPIN` instructions
- Per-pin direction control and sticky edge detection
- UART bootloader on `ui[0]` (host TX) and `uo[0]` (chip TX): loads code and data
  into both SRAMs at 115200 baud, checks a CRC-32, and can be re-entered from
  firmware through `BOOT_REQ` without an external reset

The ISA is defined once in [`isa/isa.yaml`](../isa/isa.yaml) and drives the assembler, the
instruction-set simulator, the RTL constants and the [ISA reference](isa.md). See
[architecture.md](architecture.md) for the design and timing model,
[role-fluid.md](role-fluid.md) for the bridge, workbench, live handoff and supervisor demos,
[case-study.md](case-study.md) for the one-page overview and evidence summary,
[boot.md](boot.md) for the loader packet format, error codes and host commands, and
[timing.md](timing.md) for the checkable timing certificates, contract/witness/checker
model and verification command.

## How to test

Run the cocotb suite (core, lockstep, bootloader, protocol and role-fluid tests):

```sh
cd test
make
```

The bootloader tests send framed images on `ui_in[0]` and read the `'K'`/`'N'` responses
on `uo_out[0]`. The protocol tests drive UART on pins 0/8, SPI on pins 1/9/10/11 and I2C on
`uio[0:1]` with independent pin-level agents. The same two contexts are also tested as a
UART <-> SPI bridge, a UART command workbench with SPI/capture, a live role-handoff capture
that swaps shell and data roles mid-capture, and a supervisor/worker pair that returns to
the bootloader and replaces the image over UART without an external reset. See
[`programs/README.md`](../programs/README.md) for the firmware matrix and
[`role-fluid.md`](role-fluid.md) for the four demos. To send an image to real hardware over a USB-UART adapter at 115200 8N1
(adapter TX to `ui[0]`, adapter RX to `uo[0]`, common ground):

```sh
PYTHONPATH=sw python -m janus flash programs/hello.s --port /dev/ttyUSB0
```

Run the assembler, ISS and timing-certificate tests:

```sh
pip install -r sw/requirements.txt
python -m pytest sw/tests
```

Generate a timing certificate for the UART, SPI, I2C, workbench or role-handoff example
and verify it:

```sh
export PYTHONPATH=sw
python -m janus timing programs/uart_tx.s --check
python -m janus timing programs/spi_tx.s --check
python -m janus timing programs/i2c_write.s --check
python -m janus timing programs/workbench.s --check
python -m janus timing programs/role_handoff.s --check
python -m janus timing programs/uart_tx.s --format json -o /tmp/uart.cert.json
python -m janus timing --verify /tmp/uart.cert.json --source programs/uart_tx.s --quiet
```

Assemble and run an example:

```sh
export PYTHONPATH=sw
python -m janus run programs/hello.s
python -m janus run programs/two_contexts.s --entry1 ctx1 --cycles 200
```

## External hardware

None required for the core design. Application firmware is loaded over a 3.3 V USB-UART
adapter on `ui[0]`/`uo[0]` or from the Tiny Tapeout demo board. I2C demos may use a Pmod
for pull-ups.
