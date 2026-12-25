"""Live role-handoff tests.

One loaded image starts with context 0 as the UART shell and context 1 as the
capture data plane. CAPM 8 stores four samples from each context and swaps
their roles mid-capture; the test checks the UART responses, WHO's hardware
context ID, the RTL data-memory write port (addresses, values, issuer context
and exact store offsets), a normal CAP after the swap, and a second CAPM that
swaps the roles back.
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

HANDOFF_OFFSETS = [0, 10, 20, 30, 41, 51, 61, 71]
HANDOFF_CONTEXTS = [1, 1, 1, 1, 0, 0, 0, 0]


def _program():
    return assemble_file(REPO / "programs" / "role_handoff.s", H.ISA)


async def _send_line(uart: UartAgent, text: str) -> None:
    data = text.encode("ascii")
    for index, byte in enumerate(data):
        # The firmware starts replying as soon as it samples the final stop
        # bit, before send_byte's stop-bit delay returns.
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


async def _send_command(
    uart: UartAgent, text: str, *, timeout_cycles: int = 120000
) -> bytes:
    await _send_line(uart, text)
    return await _expect_line(uart, timeout_cycles=timeout_cycles)


class CaptureMonitor:
    """Record stores to dmem[0x100..0x120) with their issuing context."""

    def __init__(self, dut):
        self.dut = dut
        self.stores: list[tuple[int, int, int, int, int]] = []
        self._task = None
        self._cycle = 0

    def start(self):
        self._task = cocotb.start_soon(self._run())

    def stop(self):
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _run(self):
        top = self.dut.user_project
        while True:
            await FallingEdge(self.dut.clk)
            self._cycle += 1
            if int(top.dmem_men_s.value) and int(top.dmem_wen_s.value):
                address = int(top.dmem_addr_s.value) << 2
                if 0x100 <= address < 0x120:
                    # Context 0 issues on even cycles and context 1 on odd.
                    context = int(top.cycle.value) & 1
                    self.stores.append(
                        (
                            self._cycle,
                            address,
                            int(top.dmem_din_s.value),
                            int(top.dmem_bm_s.value),
                            context,
                        )
                    )


async def _toggle_pin2(dut):
    while True:
        dut.ui_in.value = int(dut.ui_in.value) ^ (1 << 2)
        await ClockCycles(dut.clk, 20)


def _decode_capture_line(line: bytes, count: int) -> list[int]:
    assert line.startswith(b"C "), f"CAP response {line!r}"
    hex_data = line[2:].decode("ascii")
    assert len(hex_data) == 2 * count, (
        f"expected {count} samples, got {hex_data!r}"
    )
    return [int(hex_data[i : i + 2], 16) for i in range(0, 2 * count, 2)]


def _assert_capture_stores(
    monitor: CaptureMonitor,
    *,
    count: int,
    contexts: list[int],
    offsets: list[int],
    raw: list[int],
    label: str,
):
    stores = monitor.stores
    assert len(stores) == count, f"{label}: RTL capture stores {stores}"
    assert [store[1] for store in stores] == [
        0x100 + 4 * i for i in range(count)
    ], f"{label}: addresses {[store[1] for store in stores]}"
    base = stores[0][0]
    actual_offsets = [store[0] - base for store in stores]
    assert actual_offsets == offsets, f"{label}: offsets {actual_offsets}"
    actual_contexts = [store[4] for store in stores]
    assert actual_contexts == contexts, f"{label}: contexts {actual_contexts}"
    assert [store[2] for store in stores] == raw, (
        f"{label}: stored words disagree with response/dmem"
    )
    assert all(store[3] == 0xFFFFFFFF for store in stores), (
        f"{label}: unexpected byte mask"
    )


@cocotb.test()
async def test_role_handoff_live_swap_and_back(dut):
    """CAPM migrates a live capture between contexts and swaps the roles back."""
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

    dmem = H.find_memory(dut, "dmem")

    # Initially context 0 owns the shell.
    assert await _send_command(uart, "WHO\r") == b"I 0"

    # ---- First CAPM 8: context 1 stores samples 0..3, context 0 stores 4..7.
    await _send_line(uart, "CAPM 8\r")
    await ClockCycles(dut.clk, 1)
    monitor = CaptureMonitor(dut)
    monitor.start()
    toggle = cocotb.start_soon(_toggle_pin2(dut))
    line = await _expect_line(uart, timeout_cycles=120000)
    toggle.cancel()
    monitor.stop()

    samples = _decode_capture_line(line, 8)
    raw = [int(dmem[(0x100 + 4 * i) // 4].value) for i in range(8)]
    assert samples == [word & 0xFF for word in raw]
    pin2 = [(word >> 2) & 1 for word in raw]
    assert set(pin2) == {0, 1}, f"live capture saw no pin toggle: {pin2}"
    _assert_capture_stores(
        monitor,
        count=8,
        contexts=HANDOFF_CONTEXTS,
        offsets=HANDOFF_OFFSETS,
        raw=raw,
        label="first CAPM",
    )
    assert int(dmem[0x008 // 4].value) == 1, "handoff status not done"
    assert int(dmem[0x000 // 4].value) == 0, "handoff cmd not cleared"
    assert int(dmem[0x018 // 4].value) == 4, "split not recorded"
    assert int(dmem[0x00C // 4].value) == 0x4A4E

    # The old data context is now the shell.
    assert await _send_command(uart, "WHO\r") == b"I 1"

    # ---- A normal CAP after the swap is owned entirely by context 0.
    await _send_line(uart, "CAP 4\r")
    await ClockCycles(dut.clk, 1)
    monitor = CaptureMonitor(dut)
    monitor.start()
    line = await _expect_line(uart, timeout_cycles=120000)
    monitor.stop()

    cap_samples = _decode_capture_line(line, 4)
    cap_raw = [int(dmem[(0x100 + 4 * i) // 4].value) for i in range(4)]
    assert cap_samples == [word & 0xFF for word in cap_raw]
    _assert_capture_stores(
        monitor,
        count=4,
        contexts=[0, 0, 0, 0],
        offsets=[0, 10, 20, 30],
        raw=cap_raw,
        label="CAP after swap",
    )

    # ---- Second CAPM 8 swaps the roles back: contexts 0 then 1.
    await _send_line(uart, "CAPM 8\r")
    await ClockCycles(dut.clk, 1)
    monitor = CaptureMonitor(dut)
    monitor.start()
    toggle = cocotb.start_soon(_toggle_pin2(dut))
    line = await _expect_line(uart, timeout_cycles=120000)
    toggle.cancel()
    monitor.stop()

    samples = _decode_capture_line(line, 8)
    raw = [int(dmem[(0x100 + 4 * i) // 4].value) for i in range(8)]
    assert samples == [word & 0xFF for word in raw]
    pin2 = [(word >> 2) & 1 for word in raw]
    assert set(pin2) == {0, 1}, f"second capture saw no pin toggle: {pin2}"
    _assert_capture_stores(
        monitor,
        count=8,
        contexts=[0, 0, 0, 0, 1, 1, 1, 1],
        offsets=HANDOFF_OFFSETS,
        raw=raw,
        label="second CAPM",
    )
    assert int(dmem[0x008 // 4].value) == 1
    assert int(dmem[0x000 // 4].value) == 0

    # Context 0 owns the shell again.
    assert await _send_command(uart, "WHO\r") == b"I 0"
