# SPDX-FileCopyrightText: © 2026 Christopher Onyiuke
# SPDX-License-Identifier: Apache-2.0

"""Gate-level smoke test.

The post-layout netlist has no simulation-only debug port, so this test drives
the chip the way a user does: an image is sent over the UART boot pins, the
loader writes both SRAMs and releases the core, and a short program drives the
output pins. That proves the bootloader's SRAM write ports, the core fetch and
decode, the pin block and HALT all work on the fabricated netlist.
"""

import sys
from pathlib import Path

import cocotb
from cocotb.triggers import ClockCycles

sys.path.insert(0, str(Path(__file__).resolve().parent))

import janus_harness as H  # noqa: E402
import uart_host  # noqa: E402
from janus.flash import program_to_image  # noqa: E402

SMOKE_SRC = """
        LI32 r1, 0x8000
        LI32 r2, 0x00FF0000
        SW   r2, 0x0C(r1)
        LI32 r2, 0x005AA500
        SW   r2, 0x08(r1)
        HALT
"""


@cocotb.test()
async def test_gate_level_boot_pins(dut):
    """Boot a smoke image over UART and check the resulting pin outputs."""
    image = program_to_image(H.assemble(SMOKE_SRC, H.ISA), H.ISA)

    H.start_clock(dut)
    dut.ena.value = 1
    dut.ui_in.value = 0x01  # host UART TX idles high
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 4)
    dut.rst_n.value = 1

    host = uart_host.UartHost(dut)
    await host.idle()
    await host.send(image.blob, wait_last=False)
    await host.expect(ord("K"))

    # The loader releases the core when the ACK stop bit ends. Give the smoke
    # program time to run and drive the pins.
    for _ in range(5000):
        if int(dut.uo_out.value) == 0xA5:
            break
        await ClockCycles(dut.clk, 1)
    else:
        raise AssertionError(
            f"smoke program did not drive uo_out: got {int(dut.uo_out.value):#04x}"
        )

    assert int(dut.uio_out.value) == 0x5A
    assert int(dut.uio_oe.value) == 0xFF
