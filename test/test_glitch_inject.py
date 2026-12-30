"""Fused-only glitch-injector tests.

The same loaded image runs a UART command shell in context 0 and a fused
partner in context 1. A `G <position> <width>` command arms both contexts on
absolute WAITABS deadlines derived from an even base cycle. Context 0 toggles
pin 9 at T and context 1 toggles it again at T + width, so width 1 is a 40 ns
high pulse built from two one-cycle-apart writes. A single context issues
only every second cycle and cannot produce that pulse.
"""

import sys
from pathlib import Path

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge

sys.path.insert(0, str(Path(__file__).resolve().parent))

import janus_harness as H  # noqa: E402
from agents.uart import UartAgent  # noqa: E402
from janus.assembler import assemble_file  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
AFTER_CMD = 4000


def _program():
    return assemble_file(REPO / "programs" / "glitch_inject.s", H.ISA)


async def _send_line(uart: UartAgent, text: str) -> None:
    data = text.encode("ascii")
    for index, byte in enumerate(data):
        await uart.send_byte(byte, wait_stop=index != len(data) - 1)


async def _expect_line(uart: UartAgent, *, timeout_cycles: int = 80000) -> bytes:
    data = bytearray()
    while True:
        byte = await uart.recv_byte(timeout_cycles=timeout_cycles)
        if byte == 10:
            await ClockCycles(uart.dut.clk, uart.div)
            return bytes(data)
        if byte != 13:
            data.append(byte)


class PinMonitor:
    """Record pin-9 transitions and PIN_XOR writes with the cycle counter."""

    def __init__(self, dut):
        self.dut = dut
        self.edges: list[tuple[int, int]] = []
        self.writes: list[tuple[int, int]] = []
        self._task = None
        self._last = None

    def start(self):
        self._task = cocotb.start_soon(self._run())

    def stop(self):
        if self._task is not None:
            self._task.cancel()
            self._task = None

    def clear(self):
        self.edges.clear()
        self.writes.clear()

    async def _run(self):
        top = self.dut.user_project
        while True:
            await FallingEdge(self.dut.clk)
            cycle = int(top.cycle.value)
            level = (int(self.dut.uo_out.value) >> 1) & 1
            if self._last is not None and level != self._last:
                self.edges.append((cycle, level))
            self._last = level
            if (
                int(top.io_we.value)
                and int(top.io_addr.value) == 0x8018
                and (int(top.io_wdata.value) & 0x200)
            ):
                self.writes.append((cycle, cycle & 1))


async def _command(dut, uart, monitor, text: str):
    monitor.clear()
    await _send_line(uart, text)
    line = await _expect_line(uart)
    await ClockCycles(dut.clk, 4)
    return line


@cocotb.test()
async def test_glitch_inject_sweep(dut):
    """Two contexts make a 1-cycle and wider odd-width glitch at swept positions."""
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
    monitor = PinMonitor(dut)
    monitor.start()

    for position, width in ((0, 1), (4, 1), (0, 3)):
        assert await _command(dut, uart, monitor, f"G {position} {width}\r") == b"OK"
        edges = monitor.edges
        assert len(edges) == 2, f"G {position} {width}: edges {edges}"
        assert [level for _, level in edges] == [1, 0]
        assert (edges[1][0] - edges[0][0]) == width, (
            f"G {position} {width}: edge spacing "
            f"{edges[1][0] - edges[0][0]} != {width}"
        )
        # Outputs update at the posedge that advances the counter, so an even
        # issue cycle T is observed at counter T+1 (odd).
        assert edges[0][0] % 2 == 1, f"even deadline edge not observed at T+1: {edges}"
        assert edges[1][0] % 2 == 0, f"second edge not observed one cycle later: {edges}"
        assert [context for _, context in monitor.writes] == [0, 1], (
            f"G {position} {width}: write contexts {monitor.writes}"
        )
        # At 25 MHz, one cycle is 40 ns; width 1 is two edges 40 ns apart,
        # inside the 80 ns fused window.
        assert edges[1][0] - edges[0][0] == width
        if width == 1:
            assert (edges[1][0] - edges[0][0]) * 40 == 40 < 80
    monitor.stop()


@cocotb.test()
async def test_glitch_inject_odd_deadline_flips_order(dut):
    """An odd position/deadline swaps which context fires first."""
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
    monitor = PinMonitor(dut)
    monitor.start()
    assert await _command(dut, uart, monitor, "G 1 1\r") == b"OK"
    edges = monitor.edges
    assert len(edges) == 2 and [level for _, level in edges] == [1, 0]
    assert edges[1][0] - edges[0][0] == 1
    assert edges[0][0] % 2 == 0, f"odd deadline did not start at odd cycle: {edges}"
    assert edges[1][0] % 2 == 1, f"second edge not one cycle later: {edges}"
    assert [context for _, context in monitor.writes] == [1, 0], (
        f"odd deadline did not flip write contexts: {monitor.writes}"
    )
    monitor.stop()


@cocotb.test()
async def test_single_context_cannot_make_1_cycle_pulse(dut):
    """One context's closest possible two writes are 2 cycles (80 ns) apart."""
    source = """
        LI32 r1, 0x8000
        LI32 r2, 0x00000200
        SW   r2, 0x10(r1)
        SW   r2, 0x14(r1)
        HALT
    """
    await H.start_program(dut, H.assemble(source, H.ISA), ui_in=0x01)
    await ClockCycles(dut.clk, 80)
    monitor = PinMonitor(dut)
    # Re-run under the monitor so both transitions are captured.
    await H.start_program(dut, H.assemble(source, H.ISA), ui_in=0x01)
    monitor.start()
    await ClockCycles(dut.clk, 80)
    monitor.stop()
    assert len(monitor.edges) >= 2, monitor.edges
    levels = [level for _, level in monitor.edges[:2]]
    assert levels == [1, 0], monitor.edges
    spacing = monitor.edges[1][0] - monitor.edges[0][0]
    assert spacing >= 2, f"single context produced {spacing}-cycle spacing"
