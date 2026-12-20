"""Cocotb SPI slave agent.

Drives and samples only the top-level pins. By default the DUT is the master
with SCLK on pin 9, MOSI on pin 10 and CS on pin 11, while the agent drives
MISO on pin 1. Modes 0-3, MSB/LSB-first order and queued MISO response bytes
are supported.
"""

from __future__ import annotations

from cocotb.triggers import ClockCycles


class SpiTimeoutError(TimeoutError):
    """Timed out waiting for an SPI pin transition."""


class SpiAgent:
    def __init__(
        self,
        dut,
        *,
        sclk_pin: int = 9,
        mosi_pin: int = 10,
        cs_pin: int = 11,
        miso_pin: int = 1,
        mode: int = 0,
        bit_order: str = "msb",
        miso_bytes: list[int] | bytes | None = None,
        default_miso: int = 0xFF,
    ):
        if mode not in (0, 1, 2, 3):
            raise ValueError("SPI mode must be 0..3")
        if bit_order not in ("msb", "lsb"):
            raise ValueError("bit_order must be 'msb' or 'lsb'")
        self.dut = dut
        self.sclk_pin = sclk_pin
        self.mosi_pin = mosi_pin
        self.cs_pin = cs_pin
        self.miso_pin = miso_pin
        self.mode = mode
        self.cpol = (mode >> 1) & 1
        self.cpha = mode & 1
        self.bit_order = bit_order
        self.miso_bytes = list(miso_bytes or [])
        self.default_miso = default_miso
        self.received: list[int] = []

    # -- pin access ------------------------------------------------------
    @staticmethod
    def _sample_output(dut, pin: int) -> int:
        if 8 <= pin <= 15:
            return (int(dut.uo_out.value) >> (pin - 8)) & 1
        if pin >= 16:
            return (int(dut.uio_out.value) >> (pin - 16)) & 1
        raise ValueError(f"pin {pin} is not an output-capable pin")

    def sample_sclk(self) -> int:
        return self._sample_output(self.dut, self.sclk_pin)

    def sample_mosi(self) -> int:
        return self._sample_output(self.dut, self.mosi_pin)

    def sample_cs(self) -> int:
        return self._sample_output(self.dut, self.cs_pin)

    def _drive_miso(self, level: int) -> None:
        pin = self.miso_pin
        if pin <= 7:
            value = int(self.dut.ui_in.value)
            mask = 1 << pin
            value = value | mask if level else value & ~mask
            self.dut.ui_in.value = value
        elif pin >= 16:
            value = int(self.dut.uio_in.value)
            mask = 1 << (pin - 16)
            value = value | mask if level else value & ~mask
            self.dut.uio_in.value = value
        else:
            raise ValueError("MISO must be an input-capable pin")

    # -- waiting ---------------------------------------------------------
    async def _wait_pin(self, sample, level: int, timeout_cycles: int, what: str) -> None:
        for _ in range(timeout_cycles):
            if sample() == level:
                return
            await ClockCycles(self.dut.clk, 1)
        raise SpiTimeoutError(f"timed out waiting for SPI {what} == {level}")

    def _bits(self, value: int) -> list[int]:
        if self.bit_order == "msb":
            return [(value >> (7 - index)) & 1 for index in range(8)]
        return [(value >> index) & 1 for index in range(8)]

    def _assemble(self, bits: list[int]) -> int:
        value = 0
        if self.bit_order == "msb":
            for bit in bits:
                value = (value << 1) | bit
        else:
            for index, bit in enumerate(bits):
                value |= bit << index
        return value

    # -- slave transaction ----------------------------------------------
    async def receive(self, count: int, *, timeout_cycles: int | None = None) -> list[int]:
        """Act as an SPI slave for ``count`` bytes and return the MOSI bytes."""
        if timeout_cycles is None:
            timeout_cycles = 2000 * max(1, count)
        # The DUT pins may be low out of reset before spi_init runs. Wait for
        # the idle CS-high level first so we do not start on that glitch.
        await self._wait_pin(self.sample_cs, 1, timeout_cycles, "CS idle high")
        received: list[int] = []
        for byte_index in range(count):
            await self._wait_pin(self.sample_cs, 0, timeout_cycles, "CS low")
            response = (
                self.miso_bytes[byte_index]
                if byte_index < len(self.miso_bytes)
                else self.default_miso
            )
            response_bits = self._bits(response)
            mosi_bits: list[int] = []

            leading = 1 - self.cpol
            trailing = self.cpol
            if self.cpha == 0:
                self._drive_miso(response_bits[0])
            for bit_index in range(8):
                # Leading edge of the SCLK pulse.
                await self._wait_pin(self.sample_sclk, leading, timeout_cycles, "SCLK leading edge")
                if self.cpha == 1:
                    self._drive_miso(response_bits[bit_index])
                    await self._wait_pin(self.sample_sclk, trailing, timeout_cycles, "SCLK trailing edge")
                    mosi_bits.append(self.sample_mosi())
                else:
                    mosi_bits.append(self.sample_mosi())
                    await self._wait_pin(self.sample_sclk, trailing, timeout_cycles, "SCLK trailing edge")
                    if bit_index < 7:
                        self._drive_miso(response_bits[bit_index + 1])
            value = self._assemble(mosi_bits)
            received.append(value)
            # CS must return high between bytes in the current firmware; wait
            # for it unless this is the final byte (the caller may inspect
            # dmem immediately after the transaction).
            if byte_index < count - 1:
                await self._wait_pin(self.sample_cs, 1, timeout_cycles, "CS high between bytes")
        self.received.extend(received)
        return received
