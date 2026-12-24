"""Role-fluid workbench tests (W3).

Context 0 is the UART command plane and context 1 is the timing-critical data
plane. These tests exercise PING, an SPI.W transfer with a pin-level SPI slave,
and a CAP capture of an external pin pattern.
"""

import sys
from pathlib import Path

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge

sys.path.insert(0, str(Path(__file__).resolve().parent))

import janus_harness as H  # noqa: E402
from agents.spi import SpiAgent  # noqa: E402
from agents.uart import UartAgent  # noqa: E402
from janus.assembler import assemble_file  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


def _program():
    return assemble_file(REPO / "programs" / "workbench.s", H.ISA)


async def _send_line(uart: UartAgent, text: str) -> None:
    data = text.encode("ascii")
    for index, byte in enumerate(data):
        # The firmware starts its reply as soon as it samples the final stop
        # bit, which is before send_byte's stop-bit delay would return. Do not
        # wait out the last stop bit so the caller can listen for the reply.
        await uart.send_byte(byte, wait_stop=index != len(data) - 1)


async def _expect_line(uart: UartAgent, *, timeout_cycles: int = 80000) -> bytes:
    data = bytearray()
    while True:
        byte = await uart.recv_byte(timeout_cycles=timeout_cycles)
        if byte == 10:
            # recv_byte samples the stop bit at its centre; give the firmware
            # the rest of the stop bit to return to its receive loop before a
            # following command can start.
            await ClockCycles(uart.dut.clk, uart.div)
            return bytes(data)
        if byte != 13:
            data.append(byte)


@cocotb.test()
async def test_workbench_ping_and_spi(dut):
    """PING responds and SPI.W moves bytes through context 1's SPI engine."""
    program = _program()
    await H.start_program(
        dut,
        program,
        entry1=program.symbols["ctx1"],
        ui_in=0x01,
    )
    uart = UartAgent(dut)
    await uart.idle()
    await ClockCycles(dut.clk, 200)

    await _send_line(uart, "PING\r")
    assert await _expect_line(uart) == b"PONG"

    spi = SpiAgent(dut, miso_bytes=[0x3C, 0xC3])
    spi_task = cocotb.start_soon(spi.receive(2, timeout_cycles=120000))
    await _send_line(uart, "SPI.W A5 5A\r")
    assert await _expect_line(uart) == b"S 3CC3"
    mosi = await spi_task
    assert mosi == [0xA5, 0x5A], f"SPI MOSI {mosi}"

    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0x008 // 4].value) == 1, "workbench status not done"
    assert int(dmem[0x000 // 4].value) == 0, "workbench command not cleared"
    assert int(dmem[0x00C // 4].value) == 0x4A4E


@cocotb.test()
async def test_workbench_capture(dut):
    """CAP samples PIN_IN every 10 cycles into dmem and dumps hex over UART."""
    program = _program()
    await H.start_program(
        dut,
        program,
        entry1=program.symbols["ctx1"],
        ui_in=0x01,
    )
    uart = UartAgent(dut)
    await uart.idle()
    await ClockCycles(dut.clk, 200)

    async def toggle_pin2():
        while True:
            dut.ui_in.value = int(dut.ui_in.value) ^ (1 << 2)
            await ClockCycles(dut.clk, 20)

    await _send_line(uart, "CAP 8\r")
    # Let the final stop-bit write reach ui_in before another coroutine does a
    # read-modify-write on the shared input bus.
    await ClockCycles(dut.clk, 1)

    capture_stores: list[tuple[int, int, int, int]] = []

    async def monitor_capture_stores():
        cycle = 0
        while True:
            await FallingEdge(dut.clk)
            cycle += 1
            top = dut.user_project
            if int(top.dmem_men_s.value) and int(top.dmem_wen_s.value):
                address = int(top.dmem_addr_s.value) << 2
                if 0x100 <= address < 0x120:
                    capture_stores.append(
                        (
                            cycle,
                            address,
                            int(top.dmem_din_s.value),
                            int(top.dmem_bm_s.value),
                        )
                    )

    monitor_task = cocotb.start_soon(monitor_capture_stores())
    toggle_task = cocotb.start_soon(toggle_pin2())
    line = await _expect_line(uart, timeout_cycles=120000)
    toggle_task.cancel()
    monitor_task.cancel()

    assert line.startswith(b"C "), f"CAP response {line!r}"
    hex_data = line[2:].decode("ascii")
    assert len(hex_data) == 16, f"expected 8 samples, got {hex_data!r}"
    samples = [int(hex_data[i : i + 2], 16) for i in range(0, 16, 2)]

    # The external pin toggles every 20 cycles while capture samples every 10
    # cycles, so the sampled pin-2 level is a square wave with a 40-cycle
    # (four-sample) period: it repeats every four samples and inverts two
    # samples later.
    pin2 = [(sample >> 2) & 1 for sample in samples]
    assert all(pin2[i] == pin2[i + 4] for i in range(len(pin2) - 4)), f"pin2 {pin2}"
    assert all(pin2[i] != pin2[i + 2] for i in range(len(pin2) - 2)), f"pin2 {pin2}"
    assert 0 in pin2 and 1 in pin2, f"capture saw no toggle: {pin2}"

    dmem = H.find_memory(dut, "dmem")
    assert int(dmem[0x014 // 4].value) == 10, "capture stride not 10 cycles"
    assert int(dmem[0x010 // 4].value) != 0, "capture start cycle not recorded"
    raw = [int(dmem[(0x100 + 4 * i) // 4].value) for i in range(8)]
    assert [(word >> 2) & 1 for word in raw] == pin2, (
        f"dmem samples {raw} disagree with UART dump"
    )

    # Link the certificate's cadence claim to actual RTL data-memory stores:
    # context 1's capture loop commits one SW to 0x100+4*i every 10 cycles.
    assert len(capture_stores) == 8, f"RTL capture stores {capture_stores}"
    assert [store[1] for store in capture_stores] == [
        0x100 + 4 * i for i in range(8)
    ]
    assert [store[0] - capture_stores[0][0] for store in capture_stores] == [
        10 * i for i in range(8)
    ]
    assert [store[2] for store in capture_stores] == raw
    assert all(store[3] == 0xFFFFFFFF for store in capture_stores)



