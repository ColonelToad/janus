"""Two-context UART <-> SPI bridge tests (W2/G2 prototype)."""

import sys
from pathlib import Path

import cocotb
from cocotb.triggers import ClockCycles

sys.path.insert(0, str(Path(__file__).resolve().parent))

import janus_harness as H  # noqa: E402
from agents.spi import SpiAgent  # noqa: E402
from agents.uart import UartAgent  # noqa: E402
from janus.assembler import assemble_file  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


def _program(name: str):
    return assemble_file(REPO / "programs" / name, H.ISA)


@cocotb.test()
async def test_bridge_uart_spi_one_byte(dut):
    """A UART byte crosses to SPI and the MISO reply returns over UART."""
    program = _program("bridge_uart_spi.s")
    await H.start_program(
        dut,
        program,
        entry1=program.symbols["ctx1"],
        ui_in=0x01,
    )
    uart = UartAgent(dut)
    await uart.idle()
    spi = SpiAgent(dut, miso_bytes=[0x3C])
    spi_task = cocotb.start_soon(spi.receive(1, timeout_cycles=10000))

    # Let both contexts finish init and settle into their loops.
    await ClockCycles(dut.clk, 200)
    await uart.send_byte(0xA5)

    mosi = await spi_task
    assert mosi == [0xA5], f"SPI MOSI {mosi}"
    await uart.expect(0x3C, timeout_cycles=40000)


@cocotb.test()
async def test_bridge_uart_spi_multibyte(dut):
    """Four paced bytes cross UART->SPI and inverted MISO returns on UART."""
    program = _program("bridge_uart_spi.s")
    await H.start_program(
        dut,
        program,
        entry1=program.symbols["ctx1"],
        ui_in=0x01,
    )
    uart = UartAgent(dut)
    await uart.idle()
    sent = [0xA5, 0x5A, 0x00, 0xFF]
    replies = [value ^ 0xFF for value in sent]
    spi = SpiAgent(dut, miso_bytes=replies)
    spi_task = cocotb.start_soon(spi.receive(len(sent), timeout_cycles=20000))

    await ClockCycles(dut.clk, 200)
    for byte, reply in zip(sent, replies):
        await uart.send_byte(byte)
        await uart.expect(reply, timeout_cycles=40000)
        # Leave time for the transmitter to finish its stop bit and re-arm RX.
        await ClockCycles(dut.clk, 400)

    mosi = await spi_task
    assert mosi == sent, f"SPI MOSI {mosi}"
    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0x200 // 4].value) == 0, "uart_to_spi overflow"
    assert int(dmem[0x204 // 4].value) == 0, "spi_to_uart overflow"
    # Both ring pointers advanced by four bytes and wrapped back to zero only
    # if the modulo-64 index happened to wrap; check head == tail (empty).
    assert int(dmem[0x000 // 4].value) == int(dmem[0x004 // 4].value)
    assert int(dmem[0x100 // 4].value) == int(dmem[0x104 // 4].value)
    assert int(dmem[0x000 // 4].value) == 4
    assert int(dmem[0x100 // 4].value) == 4


@cocotb.test()
async def test_bridge_uart_spi_sixteen_bytes(dut):
    """Sixteen paced bytes cross both rings and return inverted over UART."""
    program = _program("bridge_uart_spi.s")
    await H.start_program(
        dut,
        program,
        entry1=program.symbols["ctx1"],
        ui_in=0x01,
    )
    uart = UartAgent(dut)
    await uart.idle()
    sent = [(0x10 + 7 * index) & 0xFF for index in range(16)]
    replies = [value ^ 0xFF for value in sent]
    spi = SpiAgent(dut, miso_bytes=replies)
    spi_task = cocotb.start_soon(spi.receive(len(sent), timeout_cycles=80000))

    await ClockCycles(dut.clk, 200)
    for byte, reply in zip(sent, replies):
        await uart.send_byte(byte)
        await uart.expect(reply, timeout_cycles=40000)
        await ClockCycles(dut.clk, 400)

    mosi = await spi_task
    assert mosi == sent, f"SPI MOSI {mosi}"
    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0x200 // 4].value) == 0, "uart_to_spi overflow"
    assert int(dmem[0x204 // 4].value) == 0, "spi_to_uart overflow"
    assert int(dmem[0x000 // 4].value) == 16
    assert int(dmem[0x004 // 4].value) == 16
    assert int(dmem[0x100 // 4].value) == 16
    assert int(dmem[0x104 // 4].value) == 16


@cocotb.test()
async def test_bridge_reset_mid_transfer(dut):
    """Resetting in the middle of a UART frame leaves a clean bridge."""
    program = _program("bridge_uart_spi.s")
    await H.start_program(
        dut,
        program,
        entry1=program.symbols["ctx1"],
        ui_in=0x01,
    )
    uart = UartAgent(dut)
    await uart.idle()
    await ClockCycles(dut.clk, 200)

    # Start a frame and reset roughly half way through it.
    send_task = cocotb.start_soon(uart.send_byte(0xA5))
    await ClockCycles(dut.clk, 1100)
    send_task.cancel()

    # Restart from reset; the stale partial frame must not leak through.
    await H.start_program(
        dut,
        program,
        entry1=program.symbols["ctx1"],
        ui_in=0x01,
    )
    uart = UartAgent(dut)
    await uart.idle()
    spi = SpiAgent(dut, miso_bytes=[0x5A])
    spi_task = cocotb.start_soon(spi.receive(1, timeout_cycles=10000))
    await ClockCycles(dut.clk, 200)
    await uart.send_byte(0xC3)
    mosi = await spi_task
    assert mosi == [0xC3], f"SPI MOSI {mosi}"
    await uart.expect(0x5A, timeout_cycles=40000)
    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0x200 // 4].value) == 0
    assert int(dmem[0x204 // 4].value) == 0
    assert int(dmem[0x000 // 4].value) == 1
    assert int(dmem[0x100 // 4].value) == 1


@cocotb.test()
async def test_bridge_uart_to_spi_ring_full(dut):
    """A full UART->SPI ring drops the byte and increments its counter."""
    # Park context 1 so context 0 alone fills the UART->SPI ring.
    source = (REPO / "programs" / "bridge_uart_spi.s").read_text(encoding="utf-8")
    source += "\n        .org 500\npark: HALT\n"
    program = H.assemble(source, H.ISA, base_dir=REPO / "programs")
    await H.start_program(
        dut,
        program,
        entry1=program.symbols["park"],
        ui_in=0x01,
    )
    uart = UartAgent(dut)
    await uart.idle()
    await ClockCycles(dut.clk, 200)

    # Pretend 63 bytes are already queued (ring capacity is 63 because the
    # next-head == tail full test keeps one slot empty).
    dmem = H.find_memory(dut, "dmem")
    dmem[0x000 // 4].value = 63
    await uart.send_byte(0x42)
    await ClockCycles(dut.clk, 200)

    assert int(dmem[0x000 // 4].value) == 63, "head advanced on full ring"
    assert int(dmem[0x200 // 4].value) == 1, "overflow counter did not increment"
    assert int(dmem[0x208 // 4].value) == 0x4A4E
