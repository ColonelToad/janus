"""Cocotb UART host model for the JANUS bootloader.

The loader uses dedicated pins: the host drives ``ui_in[0]`` and the chip
drives ``uo_out[0]``. Bits are held for ``div`` clock cycles, where
``div = 25 MHz / 115200 ≈ 217``.

The model deliberately drives and samples only the top-level pins, so the same
helper works for RTL and gate-level simulation.
"""

from __future__ import annotations

from cocotb.triggers import ClockCycles

DEFAULT_DIV = 217


class UartHost:
    def __init__(self, dut, *, div: int = DEFAULT_DIV, rx_bit: int = 0, tx_bit: int = 0):
        self.dut = dut
        self.div = div
        self.rx_mask = 1 << rx_bit
        self.tx_mask = 1 << tx_bit
        self.base_ui = 0

    async def idle(self) -> None:
        """Drive the host TX line high and let the receiver settle."""
        self._set_rx(1)
        await ClockCycles(self.dut.clk, 2)

    def _set_rx(self, level: int) -> None:
        value = int(self.dut.ui_in.value)
        if level:
            value |= self.rx_mask
        else:
            value &= ~self.rx_mask
        self.dut.ui_in.value = value

    async def send_byte(self, value: int, *, wait_stop: bool = True) -> None:
        """Send one 8N1 byte, least significant bit first."""
        bits = [0] + [(value >> index) & 1 for index in range(8)] + [1]
        for index, bit in enumerate(bits):
            self._set_rx(bit)
            if index == len(bits) - 1 and not wait_stop:
                # Leave the stop bit driven and return immediately so the
                # caller can start listening for the ACK without missing its
                # start edge.
                return
            await ClockCycles(self.dut.clk, self.div)

    async def send(self, data: bytes, *, wait_last: bool = True) -> None:
        for index, byte in enumerate(data):
            last = index == len(data) - 1
            await self.send_byte(byte, wait_stop=not (last and not wait_last))

    async def recv_byte(self, *, timeout_cycles: int | None = None) -> int:
        """Receive one 8N1 byte, sampling each bit in its centre.

        The default timeout is ten byte-times, which is ample for a loader
        response but fails fast when an ACK is missed.
        """
        if timeout_cycles is None:
            timeout_cycles = 100 * self.div
        waited = 0
        while (int(self.dut.uo_out.value) & self.tx_mask) != 0:
            await ClockCycles(self.dut.clk, 1)
            waited += 1
            if waited > timeout_cycles:
                raise TimeoutError("timed out waiting for the UART start bit")

        # The loop exits one or two cycles into the start bit. Skipping 1.5 bit
        # periods lands in the middle of data bit 0.
        await ClockCycles(self.dut.clk, self.div + self.div // 2)
        value = 0
        for index in range(8):
            if int(self.dut.uo_out.value) & self.tx_mask:
                value |= 1 << index
            await ClockCycles(self.dut.clk, self.div)
        return value

    async def expect(self, expected: int, *, timeout_cycles: int | None = None) -> None:
        got = await self.recv_byte(timeout_cycles=timeout_cycles)
        assert got == expected, f"UART byte {got:#04x} != expected {expected:#04x}"
