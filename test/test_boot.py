# SPDX-FileCopyrightText: © 2026 Christopher Onyiuke
# SPDX-License-Identifier: Apache-2.0

"""Cocotb tests for the UART bootloader.

Every test drives only the top-level pins: the host model sends bytes on
``ui_in[0]`` and the loader answers on ``uo_out[0]``. The boot loader's own
timeout and CRC are exercised by the negative tests.
"""

import sys
from pathlib import Path

import cocotb
from cocotb.triggers import ClockCycles

sys.path.insert(0, str(Path(__file__).resolve().parent))

import janus_harness as H  # noqa: E402
from agents.uart import UartAgent  # noqa: E402
from janus.flash import MAGIC, build_image, program_to_image  # noqa: E402

# Three instructions; program_to_image appends a HALT and points context 1 at it.
PROGRAM_SRC = """
        LI   r1, 0x100
        LI   r2, 0x5A
        SW   r2, 0(r1)
"""


async def _start(dut):
    H.start_clock(dut)
    dut.ena.value = 1
    dut.ui_in.value = 0x01  # RX idle high
    dut.uio_in.value = 0
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 4)
    dut.rst_n.value = 1
    host = UartAgent(dut)
    await host.idle()
    return host


@cocotb.test()
async def test_boot_loads_and_runs(dut):
    """A valid image is acknowledged, loaded and executed."""
    program = H.assemble(PROGRAM_SRC, H.ISA)
    image = program_to_image(program, H.ISA)
    host = await _start(dut)

    await host.send(image.blob, wait_last=False)
    await host.expect(ord("K"))

    # The loader releases the core after the ACK frame finishes, then the
    # program needs a few issue slots.
    await ClockCycles(dut.clk, 500)
    state = H.rtl_state(dut)
    assert state["halted"][0] == 1, "context 0 did not reach HALT"
    assert state["halted"][1] == 1, "context 1 did not reach HALT"
    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0x40].value) == 0x5A


@cocotb.test()
async def test_boot_rejects_bad_crc(dut):
    """A corrupted payload is NAKed with error 4 and the core stays held."""
    program = H.assemble(PROGRAM_SRC, H.ISA)
    image = program_to_image(program, H.ISA)
    blob = bytearray(image.blob)
    blob[-1] ^= 0xFF

    host = await _start(dut)
    await host.send(bytes(blob), wait_last=False)
    await host.expect(ord("N"))
    assert await host.recv_byte() == 4

    assert int(dut.user_project.u_boot.boot_hold_q.value) == 1
    state = H.rtl_state(dut)
    assert state["halted"] == [0, 0]


@cocotb.test()
async def test_boot_ignores_garbage_before_magic(dut):
    """Bytes before the magic are ignored; a later valid image still loads."""
    program = H.assemble(PROGRAM_SRC, H.ISA)
    image = program_to_image(program, H.ISA)
    host = await _start(dut)

    # A false magic prefix followed by a valid image.
    await host.send(b"\x4a\x00\x00\x00\x00" + image.blob, wait_last=False)
    await host.expect(ord("K"))

    await ClockCycles(dut.clk, 500)
    state = H.rtl_state(dut)
    assert state["halted"][0] == 1
    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0x40].value) == 0x5A


@cocotb.test()
async def test_boot_resyncs_overlapping_magic(dut):
    """A partial magic overlapping a real magic still finds the image."""
    program = H.assemble(PROGRAM_SRC, H.ISA)
    image = program_to_image(program, H.ISA)
    host = await _start(dut)

    # "JAN" is a prefix of the magic. The next five bytes are the real JANUS,
    # so the loader must not drop the overlapping window or its CRC state.
    await host.send(b"JAN" + image.blob, wait_last=False)
    await host.expect(ord("K"))

    await ClockCycles(dut.clk, 500)
    state = H.rtl_state(dut)
    assert state["halted"][0] == 1
    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0x40].value) == 0x5A


@cocotb.test()
async def test_boot_rejects_bad_version(dut):
    """A correct magic with the wrong version returns error 2."""
    program = H.assemble(PROGRAM_SRC, H.ISA)
    image = program_to_image(program, H.ISA)
    blob = bytearray(image.blob)
    blob[len(MAGIC)] = 2

    host = await _start(dut)
    # The version is the sixth byte; the loader NAKs before the rest of the
    # packet arrives, so send only the prefix and listen.
    await host.send(bytes(blob[: len(MAGIC) + 1]), wait_last=False)
    await host.expect(ord("N"))
    assert await host.recv_byte() == 2
    assert int(dut.user_project.u_boot.boot_hold_q.value) == 1


@cocotb.test()
async def test_boot_initializes_data_memory(dut):
    """Data words in the payload land in dmem before the core is released."""
    program = H.assemble("        HALT\n", H.ISA)
    data = b"".join(word.to_bytes(4, "little") for word in (0x11111111, 0x22222222, 0x33333333))
    image = program_to_image(program, H.ISA, data=data)

    host = await _start(dut)
    await host.send(image.blob, wait_last=False)
    await host.expect(ord("K"))
    await ClockCycles(dut.clk, 500)

    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0].value) == 0x11111111
    assert int(dmem[1].value) == 0x22222222
    assert int(dmem[2].value) == 0x33333333
    state = H.rtl_state(dut)
    assert state["halted"] == [1, 1]


@cocotb.test()
async def test_boot_reentry(dut):
    """Firmware can hand back via BOOT_REQ and its pins are released."""
    first_src = """
        LI32 r1, 0x8000
        LI32 r2, 0x00FF0000
        SW   r2, 0x0C(r1)        ; drive all uio pins
        LI32 r2, 0x005A0000
        SW   r2, 0x08(r1)        ; drive 0x5A on uio
        LI   r3, 40
        WAITREL r3
        LI32 r2, 0x4A4E5553
        SW   r2, 0x24(r1)
        HALT
    """
    first = program_to_image(H.assemble(first_src, H.ISA), H.ISA)
    second = program_to_image(H.assemble(PROGRAM_SRC, H.ISA), H.ISA)

    host = await _start(dut)
    await host.send(first.blob, wait_last=False)
    await host.expect(ord("K"))

    # Observe the firmware driving its pins before it asks for the loader.
    for _ in range(500):
        if int(dut.uio_oe.value) == 0xFF and int(dut.uio_out.value) == 0x5A:
            break
        await ClockCycles(dut.clk, 1)
    else:
        raise AssertionError("first image did not drive the uio pins")

    # Wait for the loader to take the request and return to its idle state.
    for _ in range(200):
        if int(dut.user_project.u_boot.boot_hold_q.value) == 1 and int(
            dut.user_project.u_boot.state.value
        ) == 0:
            break
        await ClockCycles(dut.clk, 1)
    else:
        raise AssertionError("loader did not take BOOT_REQ")

    # The bootloader owns uo_out[0] for UART TX; all other pins must be released.
    assert int(dut.uio_oe.value) == 0, "uio pins stayed driven during boot"
    assert int(dut.uio_out.value) == 0
    assert (int(dut.uo_out.value) & 0xFE) == 0, "uo_out not masked during boot"

    await host.send(second.blob, wait_last=False)
    await host.expect(ord("K"))
    await ClockCycles(dut.clk, 500)

    state = H.rtl_state(dut)
    assert state["halted"][0] == 1
    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0x40].value) == 0x5A
