# SPDX-FileCopyrightText: © 2026 Christopher Onyiuke
# SPDX-License-Identifier: Apache-2.0

"""Protocol firmware tests (W2).

These tests preload the firmware into SRAM through the harness and drive only
the top-level pins with the protocol agents, so they are much faster than
booting each image over UART.
"""

import sys
from pathlib import Path

import cocotb
from cocotb.triggers import ClockCycles

sys.path.insert(0, str(Path(__file__).resolve().parent))

import janus_harness as H  # noqa: E402
from agents.uart import UartAgent  # noqa: E402
from janus.assembler import assemble_file  # noqa: E402
from janus.timing import certify_file, line_level  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


def _program(name: str):
    return assemble_file(REPO / "programs" / name, H.ISA)


@cocotb.test()
async def test_uart_tx_banner(dut):
    """uart_tx.s sends its fixed banner with exact 8N1 framing."""
    program = _program("uart_tx.s")
    await H.start_program(dut, program, ui_in=0x01)
    agent = UartAgent(dut)
    expected = b"JANUS\r\n"
    for byte in expected:
        await agent.expect(byte, timeout_cycles=50 * agent.div)
    await H.wait_halted(dut, 0)


@cocotb.test()
async def test_uart_echo(dut):
    """uart_echo.s echoes bytes in both directions at 115200 8N1."""
    program = _program("uart_echo.s")
    await H.start_program(dut, program, ui_in=0x01)
    agent = UartAgent(dut)
    await agent.idle()

    # Wait for uart_init to raise TX and arm the receiver.
    while agent.sample_dut_tx() != 1:
        await ClockCycles(dut.clk, 1)
    await ClockCycles(dut.clk, 64)

    for byte in (0x00, 0x55, 0xAA, 0xFF, 0x4A):
        await agent.send_byte(byte, wait_stop=False)
        await agent.expect(byte, timeout_cycles=50 * agent.div)
        # The echo firmware is half duplex: it re-arms RX after its stop bit.
        await ClockCycles(dut.clk, 200)


@cocotb.test()
async def test_uart_tx_bit_timing(dut):
    """Each transmitted bit lasts exactly 218 cycles (114678 baud)."""
    program = _program("uart_tx.s")
    await H.start_program(dut, program, ui_in=0x01)
    agent = UartAgent(dut)

    while agent.sample_dut_tx() == 0:
        await ClockCycles(dut.clk, 1)
    while agent.sample_dut_tx() == 1:
        await ClockCycles(dut.clk, 1)

    # First byte is 'J' = 0x4A, LSB first: start 0, bits 0 1 0 1 0 0 1 0, stop 1.
    bit = 218
    levels = []
    for _ in range(10 * bit):
        levels.append(agent.sample_dut_tx())
        await ClockCycles(dut.clk, 1)
    transitions = [index for index in range(1, len(levels)) if levels[index] != levels[index - 1]]
    expected = [2 * bit, 3 * bit, 4 * bit, 5 * bit, 7 * bit, 8 * bit, 9 * bit]
    assert transitions == expected, f"TX transitions {transitions} != {expected}"


@cocotb.test()
async def test_uart_echo_baud_tolerance(dut):
    """The echo firmware tolerates roughly +/-2% baud error."""
    program = _program("uart_echo.s")
    await H.start_program(dut, program, ui_in=0x01)
    agent = UartAgent(dut, div=218)
    await agent.idle()

    while agent.sample_dut_tx() != 1:
        await ClockCycles(dut.clk, 1)
    await ClockCycles(dut.clk, 64)

    for div, byte in ((213, 0x3C), (223, 0xC3)):
        agent.div = div
        await agent.send_byte(byte, wait_stop=False)
        agent.div = 218
        await agent.expect(byte, timeout_cycles=60 * agent.div)
        await ClockCycles(dut.clk, 200)


@cocotb.test()
async def test_spi_tx_and_rx(dut):
    """spi_tx.s clocks four bytes and captures MISO responses in dmem."""
    from agents.spi import SpiAgent

    program = _program("spi_tx.s")
    await H.start_program(dut, program)
    agent = SpiAgent(dut, miso_bytes=[0x3C, 0xC3, 0x00, 0xFF])
    mosi = await agent.receive(4)
    assert mosi == [0xA5, 0x5A, 0x00, 0xFF], f"MOSI bytes {mosi}"
    await H.wait_halted(dut, 0)
    dmem = H.find_memory(dut, "dmem")
    got = [int(dmem[0x40 + index].value) for index in range(4)]
    assert got == [0x3C, 0xC3, 0x00, 0xFF], f"MISO words {got}"


@cocotb.test()
async def test_i2c_write(dut):
    """i2c_write.s writes address 0x50/reg 0x10/data A5 5A and sees ACKs."""
    from agents.i2c import I2cAgent

    program = _program("i2c_write.s")
    await H.start_program(dut, program, uio_in=0x03)
    agent = I2cAgent(dut, address=0x50).start()
    await H.wait_halted(dut, 0, timeout_cycles=7000)
    agent.stop()

    assert agent.starts == 1, f"START count {agent.starts}"
    assert agent.stops == 1, f"STOP count {agent.stops}"
    assert agent.address_bytes == [0xA0], f"address bytes {agent.address_bytes}"
    assert agent.writes == [0x10, 0xA5, 0x5A], f"written bytes {agent.writes}"
    dmem = H.find_memory(dut, "dmem")
    status = [int(dmem[0x40 + index].value) for index in range(4)]
    assert status == [0, 0, 0, 0], f"ACK statuses {status}"


@cocotb.test()
async def test_i2c_read(dut):
    """i2c_read.s reads two bytes using repeated START, ACK then NACK."""
    from agents.i2c import I2cAgent

    program = _program("i2c_read.s")
    await H.start_program(dut, program, uio_in=0x03)
    agent = I2cAgent(dut, address=0x50, read_bytes=[0x3C, 0xC3]).start()
    await H.wait_halted(dut, 0, timeout_cycles=7000)
    agent.stop()

    assert agent.starts == 2, f"START count {agent.starts}"
    assert agent.stops == 1, f"STOP count {agent.stops}"
    assert agent.address_bytes == [0xA0, 0xA1], f"address bytes {agent.address_bytes}"
    assert agent.writes == [0x10], f"written bytes {agent.writes}"
    assert agent.master_acks == [True, False], f"master ACKs {agent.master_acks}"
    dmem = H.find_memory(dut, "dmem")
    got = [int(dmem[0x40 + index].value) for index in range(2)]
    status = [int(dmem[0x42 + index].value) for index in range(3)]
    assert got == [0x3C, 0xC3], f"read bytes {got}"
    assert status == [0, 0, 0], f"ACK statuses {status}"


@cocotb.test()
async def test_i2c_write_nack(dut):
    """i2c_write.s records NACK status when the slave does not ACK."""
    from agents.i2c import I2cAgent

    program = _program("i2c_write.s")
    await H.start_program(dut, program, uio_in=0x03)
    agent = I2cAgent(dut, address=0x50, ack_address=False).start()
    await H.wait_halted(dut, 0, timeout_cycles=7000)
    agent.stop()

    assert agent.starts == 1 and agent.stops == 1
    dmem = H.find_memory(dut, "dmem")
    status = [int(dmem[0x40 + index].value) for index in range(4)]
    # The address byte is NACKed; the firmware still clocks out the remaining
    # bytes and reports NACK for every byte because no slave ACKs them.
    assert status == [1, 1, 1, 1], f"ACK statuses {status}"


@cocotb.test()
async def test_i2c_bit_timing(dut):
    """SCL runs at 64 cycles per bit (34 low, 30 high), inside Fast-mode limits."""
    from agents.i2c import I2cAgent

    program = _program("i2c_write.s")
    await H.start_program(dut, program, uio_in=0x03)
    agent = I2cAgent(dut, address=0x50).start()
    await H.wait_halted(dut, 0, timeout_cycles=7000)
    agent.stop()

    # Drop the final SCL release of STOP; keep the initial START SCL fall out
    # of the rising-edge list. One SCL release during START, then nine clocks
    # for each of four bytes.
    rises = agent.scl_rises[:-1]
    falls = agent.scl_falls[1:]
    assert len(rises) == 37, f"{len(rises)} SCL rising edges"
    assert len(falls) == 37, f"{len(falls)} SCL falling edges"
    periods = [rises[i + 1] - rises[i] for i in range(len(rises) - 1)]
    highs = [falls[i] - rises[i] for i in range(len(rises))]
    # The first period spans the START sequence; byte boundaries are at
    # periods 9, 18 and 27 and extend SCL low due to call/return overhead.
    assert periods[0] == 76, f"START-to-first-bit period {periods[0]}"
    intra = [p for i, p in enumerate(periods) if i not in (0, 9, 18, 27)]
    assert all(p == 64 for p in intra), f"SCL bit periods {intra}"
    assert all(periods[i] == 72 for i in (9, 18, 27)), f"byte gaps {periods}"
    assert all(h == 30 for h in highs[1:]), f"SCL high widths {highs[1:]}"
    assert highs[0] == 36, f"START setup high width {highs[0]}"
    # Fast-mode minima at 25 MHz: tLOW >= 1.3 us = 32.5 cycles, tHIGH >= 0.6 us
    # = 15 cycles, period >= 2.5 us = 62.5 cycles.
    lows = [rises[i + 1] - falls[i] for i in range(len(rises) - 1)]
    assert min(lows) >= 33, f"SCL low widths {lows}"
    assert min(highs) >= 15, f"SCL high widths {highs}"
    assert min(periods) >= 63, f"SCL periods {periods}"

    # START setup/hold (Fast-mode minima are 0.6 us = 15 cycles at 25 MHz).
    start = agent.sda_falls[0]
    start_setup = start - [r for r in agent.scl_rises if r < start][-1]
    start_hold = [f for f in agent.scl_falls if f > start][0] - start
    assert start_setup >= 15, f"START setup {start_setup}"
    assert start_hold >= 15, f"START hold {start_hold}"

    # STOP and bus-free time: tBUF >= 1.3 us = 33 cycles at 25 MHz.
    stop = agent.sda_rises[-1]
    assert stop - [r for r in agent.scl_rises if r < stop][-1] >= 15
    assert agent.ticks - stop >= 33, f"bus-free time {agent.ticks - stop}"


@cocotb.test()
async def test_i2c_read_repeated_start_timing(dut):
    """I2C read stays within Fast-mode limits, including repeated START."""
    from agents.i2c import I2cAgent

    program = _program("i2c_read.s")
    await H.start_program(dut, program, uio_in=0x03)
    agent = I2cAgent(dut, address=0x50, read_bytes=[0x3C, 0xC3]).start()
    await H.wait_halted(dut, 0, timeout_cycles=8000)
    agent.stop()

    assert agent.starts == 2 and agent.stops == 1
    rises = agent.scl_rises
    falls = agent.scl_falls
    high_windows = []
    for rise in rises:
        next_falls = [fall for fall in falls if fall > rise]
        if next_falls:
            high_windows.append((rise, next_falls[0]))
    highs = [fall - rise for rise, fall in high_windows]
    lows = []
    for fall in falls:
        next_rises = [rise for rise in rises if rise > fall]
        if next_rises:
            lows.append(next_rises[0] - fall)
    periods = [rises[i + 1] - rises[i] for i in range(len(rises) - 1)]
    assert all(h >= 30 for h in highs), f"SCL high widths {highs}"
    assert all(low >= 33 for low in lows), f"SCL low widths {lows}"
    assert all(period >= 63 for period in periods), f"SCL periods {periods}"

    # SDA falling while SCL is high is a START (including repeated START).
    starts = [
        fall
        for fall in agent.sda_falls
        if any(rise < fall < scl_fall for rise, scl_fall in high_windows)
    ]
    assert len(starts) == 2, f"START conditions {starts}"
    for start in starts:
        rise, scl_fall = next(
            (rise, scl_fall)
            for rise, scl_fall in high_windows
            if rise < start < scl_fall
        )
        assert start - rise >= 15, f"START setup {start - rise}"
        assert scl_fall - start >= 15, f"START hold {scl_fall - start}"

    stop = agent.sda_rises[-1]
    assert stop - [rise for rise in rises if rise < stop][-1] >= 15
    assert agent.ticks - stop >= 33, f"bus-free time {agent.ticks - stop}"


@cocotb.test()
async def test_spi_bit_timing(dut):
    """SPI mode 0 runs at 26 cycles/bit: 12 high, 14 low."""
    program = _program("spi_tx.s")
    await H.start_program(dut, program)

    sclk = []
    cs = []
    for _ in range(1500):
        value = int(dut.uo_out.value)
        sclk.append((value >> 1) & 1)
        cs.append((value >> 3) & 1)
        await ClockCycles(dut.clk, 1)

    rises = [i for i in range(1, len(sclk)) if sclk[i] == 1 and sclk[i - 1] == 0]
    falls = [i for i in range(1, len(sclk)) if sclk[i] == 0 and sclk[i - 1] == 1]
    assert len(rises) == 32, f"{len(rises)} SCLK rising edges"
    assert len(falls) == 32, f"{len(falls)} SCLK falling edges"
    # Within each byte, bit period is 26 cycles, high 12 and low 14.
    intra_periods = [rises[i + 1] - rises[i] for i in range(32) if i % 8 != 7]
    assert all(p == 26 for p in intra_periods), f"SCLK periods {intra_periods}"
    highs = [falls[i] - rises[i] for i in range(32)]
    assert all(h == 12 for h in highs), f"SCLK high widths {highs}"
    lows = [rises[i + 1] - falls[i] for i in range(32) if i % 8 != 7]
    assert all(low == 14 for low in lows), f"SCLK low widths {lows}"
    # CS falls 26 cycles before the first SCLK rise of each byte.
    cs_falls = [i for i in range(1, len(cs)) if cs[i] == 0 and cs[i - 1] == 1]
    assert len(cs_falls) == 4, f"CS assertions {cs_falls}"
    for byte, cs_fall in enumerate(cs_falls):
        assert rises[byte * 8] - cs_fall == 26, (
            f"byte {byte}: CS setup {rises[byte * 8] - cs_fall}"
        )


@cocotb.test()
async def test_protocol_programs_lockstep(dut):
    """UART TX, SPI and I2C examples match the ISS cycle-for-cycle."""
    programs = REPO / "programs"
    for name, cycles in (
        ("uart_tx.s", 2400),
        ("spi_tx.s", 1600),
        ("i2c_write.s", 3300),
    ):
        source = (programs / name).read_text(encoding="utf-8")
        source += "\n        .org 1000\npark: HALT\n"
        program = H.assemble(source, H.ISA, base_dir=programs)
        machine = await H.run_lockstep(
            dut,
            source,
            cycles=cycles,
            entry1=program.symbols["park"],
            base_dir=programs,
        )
        if name != "uart_tx.s":
            assert machine.all_halted(), f"{name} did not halt within {cycles} cycles"


async def _capture_rtl_edges(dut, spec, cycles: int):
    """Sample top-level pins once per clock and return per-signal edges."""
    prev = None
    edges = {name: [] for name in spec.signals}
    for step in range(cycles):
        pin_out = (int(dut.uio_out.value) << 16) | (int(dut.uo_out.value) << 8)
        pin_dir = int(dut.uio_oe.value) << 16
        levels = {
            name: line_level(pin_out, pin_dir, signal)
            for name, signal in spec.signals.items()
        }
        if prev is not None:
            for name, level in levels.items():
                if level != prev[name]:
                    edges[name].append((step, level))
        prev = levels
        await ClockCycles(dut.clk, 1)
    return edges


@cocotb.test()
async def test_timing_certificates_match_rtl(dut):
    """ISS timing certificates predict the RTL pin edges cycle-for-cycle."""
    cases = (
        ("uart_tx.s", 0),
        ("spi_tx.s", 0),
        ("i2c_write.s", 0x03),
    )
    for name, uio_in in cases:
        cert = certify_file(
            REPO / "programs" / name,
            REPO / "programs" / f"{name[:-2]}.timing.yaml",
        )
        assert cert.passed, f"{name}: certificate did not pass"
        await H.start_program(dut, _program(name), uio_in=uio_in)
        rtl_edges = await _capture_rtl_edges(dut, cert.spec, cert.cycles + 8)

        def normalize(pairs):
            base = pairs[0][0]
            return [(cycle - base, level) for cycle, level in pairs]

        for signal_name, iss_edges in cert.signals.items():
            iss_pairs = [(edge.cycle, edge.level) for edge in iss_edges]
            assert iss_pairs, f"{name}.{signal_name}: no ISS edges"
            assert rtl_edges[signal_name], f"{name}.{signal_name}: no RTL edges"
            assert normalize(rtl_edges[signal_name]) == normalize(iss_pairs), (
                f"{name}.{signal_name}: RTL {normalize(rtl_edges[signal_name])} "
                f"!= ISS {normalize(iss_pairs)}"
            )
