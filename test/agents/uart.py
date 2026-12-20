"""Cocotb UART agent.

The agent drives and samples only the top-level pins, so the same model works
for RTL and gate-level simulation. By default the host transmits on pin 0
(``ui_in[0]``) and listens on pin 8 (``uo_out[0]``), matching the JANUS
bootloader and the W2 UART firmware pin map.

The model supports 5..8 data bits, no/even/odd parity, 1 or 2 stop bits,
parity/framing error injection and break generation. Bit timing is ``div``
clock cycles per bit; at 25 MHz, 115200 baud is 217.01 cycles.
"""

from __future__ import annotations

from cocotb.triggers import ClockCycles

DEFAULT_DIV = 217


class UartTimeoutError(TimeoutError):
    """Timed out waiting for a UART line transition."""


class ParityError(AssertionError):
    """Received parity bit did not match the data bits."""


class FramingError(AssertionError):
    """Received stop bit was low."""


class UartAgent:
    def __init__(
        self,
        dut,
        *,
        div: int = DEFAULT_DIV,
        rx_pin: int = 0,
        tx_pin: int = 8,
        data_bits: int = 8,
        parity: str | None = None,
        stop_bits: int = 1,
        rx_bit: int | None = None,
        tx_bit: int | None = None,
    ):
        if not 1 <= div:
            raise ValueError("div must be positive")
        if not 5 <= data_bits <= 8:
            raise ValueError("data_bits must be between 5 and 8")
        if parity not in (None, "none", "even", "odd"):
            raise ValueError("parity must be None, 'none', 'even' or 'odd'")
        if not 1 <= stop_bits <= 2:
            raise ValueError("stop_bits must be 1 or 2")
        self.dut = dut
        self.div = div
        # Backwards-compatible names from the bootloader host model: rx_bit
        # was the host TX bit on ui_in and tx_bit the chip TX bit on uo_out.
        self.rx_pin = rx_bit if rx_bit is not None else rx_pin
        self.tx_pin = 8 + tx_bit if tx_bit is not None else tx_pin
        self.data_bits = data_bits
        self.parity = None if parity in (None, "none") else parity
        self.stop_bits = stop_bits
        self._validate_pin(self.rx_pin, "rx_pin")
        self._validate_pin(self.tx_pin, "tx_pin")

    # -- pin access ------------------------------------------------------
    @staticmethod
    def _validate_pin(pin: int, name: str) -> None:
        if not 0 <= pin < 24:
            raise ValueError(f"{name} must be a JANUS pin number 0..23")

    def _drive_host_tx(self, level: int) -> None:
        """Drive the host TX pin (a DUT input-capable pin)."""
        pin = self.rx_pin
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
            raise ValueError("host TX must be an input-capable pin (0..7 or 16..23)")

    def sample_dut_tx(self) -> int:
        """Sample the chip TX pin (a DUT output pin)."""
        pin = self.tx_pin
        if 8 <= pin <= 15:
            return 1 if (int(self.dut.uo_out.value) >> (pin - 8)) & 1 else 0
        if pin >= 16:
            return 1 if (int(self.dut.uio_out.value) >> (pin - 16)) & 1 else 0
        raise ValueError("chip TX must be an output-capable pin (8..15 or 16..23)")

    async def idle(self) -> None:
        """Drive the host TX line high and let the receiver settle."""
        self._drive_host_tx(1)
        await ClockCycles(self.dut.clk, 2)

    # -- transmit (host -> DUT) -----------------------------------------
    def _parity_bit(self, value: int) -> int:
        ones = bin(value & ((1 << self.data_bits) - 1)).count("1") & 1
        return ones if self.parity == "even" else ones ^ 1

    async def send_byte(
        self,
        value: int,
        *,
        wait_stop: bool = True,
        parity_error: bool = False,
        stop_bits: int | None = None,
        stop_bit_value: int = 1,
    ) -> None:
        """Send one character, LSB first.

        ``parity_error`` flips the parity bit (if parity is enabled),
        ``stop_bit_value=0`` injects a framing error, and ``wait_stop=False``
        returns immediately after driving the stop bit so the caller can start
        listening for a response without missing its start edge.
        """
        data = [((value >> index) & 1) for index in range(self.data_bits)]
        bits = [0] + data
        if self.parity is not None:
            parity = self._parity_bit(value)
            if parity_error:
                parity ^= 1
            bits.append(parity)
        stops = self.stop_bits if stop_bits is None else stop_bits
        bits.extend([1 if stop_bit_value else 0] * stops)
        for index, bit in enumerate(bits):
            self._drive_host_tx(bit)
            if index == len(bits) - 1 and not wait_stop:
                return
            await ClockCycles(self.dut.clk, self.div)
        if stop_bit_value == 0:
            self._drive_host_tx(1)

    async def send(self, data: bytes, *, wait_last: bool = True, **kwargs) -> None:
        for index, byte in enumerate(data):
            last = index == len(data) - 1
            await self.send_byte(byte, wait_stop=wait_last or not last, **kwargs)

    async def send_break(self, *, bit_times: float = 12.0, wait_recovery: bool = True) -> None:
        """Hold the host TX line low for ``bit_times`` bit periods."""
        self._drive_host_tx(0)
        await ClockCycles(self.dut.clk, max(1, int(self.div * bit_times)))
        self._drive_host_tx(1)
        if wait_recovery:
            await ClockCycles(self.dut.clk, self.div)

    # -- receive (DUT -> host) ------------------------------------------
    async def _wait_level(self, level: int, timeout_cycles: int) -> int:
        waited = 0
        while self.sample_dut_tx() != level:
            await ClockCycles(self.dut.clk, 1)
            waited += 1
            if waited > timeout_cycles:
                state = "high" if level else "low"
                raise UartTimeoutError(f"timed out waiting for UART line {state}")
        return waited

    async def recv_byte(
        self,
        *,
        timeout_cycles: int | None = None,
        check_parity: bool = True,
        check_stop: bool = True,
    ) -> int:
        """Receive one character, sampling each bit in its centre.

        The receiver first waits for the line to be high, so a transmitter
        that briefly drives the line low out of reset is handled cleanly. The
        default timeout is 100 bit periods.
        """
        if timeout_cycles is None:
            timeout_cycles = 100 * self.div
        waited = 0
        # Idle high, then wait for the start bit's falling edge.
        waited += await self._wait_level(1, timeout_cycles - waited)
        waited += await self._wait_level(0, timeout_cycles - waited)

        # The loop exits one or two cycles into the start bit. Moving 1.5 bit
        # periods lands in the middle of data bit 0.
        await ClockCycles(self.dut.clk, (3 * self.div) // 2)
        value = 0
        for index in range(self.data_bits):
            if self.sample_dut_tx():
                value |= 1 << index
            await ClockCycles(self.dut.clk, self.div)
        if self.parity is not None:
            parity = self.sample_dut_tx()
            expected = self._parity_bit(value)
            if check_parity and parity != expected:
                raise ParityError(
                    f"UART parity bit {parity} != expected {expected} for {value:#04x}"
                )
            await ClockCycles(self.dut.clk, self.div)
        stop = self.sample_dut_tx()
        if check_stop and stop != 1:
            raise FramingError(f"UART stop bit low after {value:#04x}")
        return value

    async def expect(self, expected: int, *, timeout_cycles: int | None = None, **kwargs) -> None:
        got = await self.recv_byte(timeout_cycles=timeout_cycles, **kwargs)
        assert got == expected, f"UART byte {got:#04x} != expected {expected:#04x}"


# Compatibility alias for the W1 bootloader tests.
UartHost = UartAgent
