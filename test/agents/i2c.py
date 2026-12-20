"""Cocotb I2C slave agent with an open-drain bus model.

The DUT is the bus master on pins 16 (SCL, ``uio[0]``) and 17 (SDA,
``uio[1]``). Because the top-level ``uio`` pins have separate input, output
and output-enable paths, the agent models the external pull-ups and any slave
pull-downs, and feeds the resulting bus levels back to ``uio_in``.

The slave implements a small 7-bit-addressed target: it ACKs writes and records
the data bytes, and returns queued bytes (or ``default_read``) for reads. It
also records START/STOP counts and SCL/SDA transition ticks so tests can assert
bus timing without reaching into the DUT hierarchy.
"""

from __future__ import annotations

from cocotb.triggers import FallingEdge


class I2cTimeoutError(TimeoutError):
    """Timed out waiting for an I2C bus event."""


class I2cAgent:
    def __init__(
        self,
        dut,
        *,
        scl_pin: int = 16,
        sda_pin: int = 17,
        address: int | None = 0x50,
        ack_address: bool = True,
        read_bytes: list[int] | bytes | None = None,
        default_read: int = 0xFF,
    ):
        if not 16 <= scl_pin <= 23 or not 16 <= sda_pin <= 23:
            raise ValueError("I2C pins must be bidirectional pins 16..23")
        if scl_pin == sda_pin:
            raise ValueError("SCL and SDA must be different pins")
        if address is not None and not 0 <= address <= 0x7F:
            raise ValueError("address must be a 7-bit I2C address")
        self.dut = dut
        self.scl_pin = scl_pin
        self.sda_pin = sda_pin
        self.address = address
        self.ack_address = ack_address
        self.read_bytes = list(read_bytes or [])
        self.default_read = default_read

        # Observed transactions.
        self.starts = 0
        self.stops = 0
        self.address_bytes: list[int] = []
        self.last_address: int | None = None
        self.last_rw: int | None = None
        self.address_matched = False
        self.writes: list[int] = []
        self.reads: list[int] = []
        self.master_acks: list[bool] = []

        # Timing observation (agent ticks = one clock cycle).
        self.ticks = 0
        self.scl_rises: list[int] = []
        self.scl_falls: list[int] = []
        self.sda_rises: list[int] = []
        self.sda_falls: list[int] = []

        self._scl_prev = 1
        self._sda_prev = 1
        self._scl_low = False
        self._sda_low = False
        self._uio_other = 0
        self._task = None

        self._state = "idle"
        self._bit = 0
        self._shift = 0
        self._ack_phase = False
        self._ack_ok = False
        self._tx_byte = 0
        self._read_index = 0
        self._master_ack = False

    # -- pin helpers -----------------------------------------------------
    def _dut_pulls_low(self, pin: int) -> bool:
        bit = pin - 16
        oe = (int(self.dut.uio_oe.value) >> bit) & 1
        out = (int(self.dut.uio_out.value) >> bit) & 1
        return bool(oe and not out)

    def _bus_level(self, pin: int, agent_low: bool) -> int:
        return 0 if (agent_low or self._dut_pulls_low(pin)) else 1

    def _drive_uio_bus(self, scl: int, sda: int) -> None:
        value = self._uio_other
        value |= scl << (self.scl_pin - 16)
        value |= sda << (self.sda_pin - 16)
        self.dut.uio_in.value = value & 0xFF

    # -- lifecycle -------------------------------------------------------
    def start(self):
        """Initialise the pull-ups and start the bus/slave coroutine."""
        import cocotb

        self._uio_other = int(self.dut.uio_in.value) & ~(
            (1 << (self.scl_pin - 16)) | (1 << (self.sda_pin - 16))
        )
        self._drive_uio_bus(1, 1)
        self._task = cocotb.start_soon(self._run())
        return self

    def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    # -- slave model -----------------------------------------------------
    def _drive_read_bit(self, index: int) -> None:
        bit = (self._tx_byte >> (7 - index)) & 1
        self._sda_low = bit == 0

    def _prepare_read_byte(self) -> None:
        if self._read_index < len(self.read_bytes):
            self._tx_byte = self.read_bytes[self._read_index]
        else:
            self._tx_byte = self.default_read
        self._read_index += 1
        self._drive_read_bit(0)

    def _on_bus(self, prev_scl: int, scl: int, prev_sda: int, sda: int) -> None:
        # START: SDA falls while SCL is high.
        if prev_scl == 1 and scl == 1 and prev_sda == 1 and sda == 0:
            self.starts += 1
            self._state = "addr"
            self._bit = 0
            self._shift = 0
            self._ack_phase = False
            self._sda_low = False
            return

        # STOP: SDA rises while SCL is high.
        if prev_scl == 1 and scl == 1 and prev_sda == 0 and sda == 1:
            self.stops += 1
            self._state = "idle"
            self._bit = 0
            self._shift = 0
            self._ack_phase = False
            self._sda_low = False
            return

        scl_rise = prev_scl == 0 and scl == 1
        scl_fall = prev_scl == 1 and scl == 0
        if scl_rise:
            if self._state in ("addr", "write"):
                if self._bit < 8:
                    self._shift = (self._shift << 1) | sda
                    self._bit += 1
                elif self._ack_phase and self._bit == 8:
                    self._bit = 9
            elif self._state == "read":
                if self._bit < 8:
                    self._bit += 1
                elif self._bit == 8:
                    self._master_ack = sda == 0
                    self._bit = 9
        elif scl_fall:
            if self._state in ("addr", "write"):
                if self._bit == 8 and not self._ack_phase:
                    byte = self._shift & 0xFF
                    if self._state == "addr":
                        self.address_bytes.append(byte)
                        self.last_address = byte >> 1
                        self.last_rw = byte & 1
                        matched = (
                            self.ack_address
                            and (self.address is None or (byte >> 1) == self.address)
                        )
                        self.address_matched = matched
                        self._ack_ok = matched
                        self._sda_low = matched
                    else:
                        self.writes.append(byte)
                        self._sda_low = True
                    self._ack_phase = True
                elif self._bit == 9 and self._ack_phase:
                    self._sda_low = False
                    self._ack_phase = False
                    self._bit = 0
                    self._shift = 0
                    if self._state == "addr":
                        if not self._ack_ok:
                            self._state = "ignore"
                        elif self.last_rw == 0:
                            self._state = "write"
                        else:
                            self._state = "read"
                            self._read_index = 0
                            self._prepare_read_byte()
            elif self._state == "read":
                if self._bit < 8:
                    self._drive_read_bit(self._bit)
                elif self._bit == 8:
                    self._sda_low = False
                elif self._bit == 9:
                    self._bit = 0
                    self.master_acks.append(self._master_ack)
                    if self._master_ack:
                        self._prepare_read_byte()
                    else:
                        self._sda_low = False
                        self._state = "done"

    async def _run(self) -> None:
        prev_scl = 1
        prev_sda = 1
        while True:
            await FallingEdge(self.dut.clk)
            self.ticks += 1
            scl = self._bus_level(self.scl_pin, self._scl_low)
            sda = self._bus_level(self.sda_pin, self._sda_low)
            if scl != prev_scl:
                if scl:
                    self.scl_rises.append(self.ticks)
                else:
                    self.scl_falls.append(self.ticks)
            if sda != prev_sda:
                if sda:
                    self.sda_rises.append(self.ticks)
                else:
                    self.sda_falls.append(self.ticks)
            self._on_bus(prev_scl, scl, prev_sda, sda)
            # Recompute after any slave drive change and feed the bus back.
            new_scl = self._bus_level(self.scl_pin, self._scl_low)
            new_sda = self._bus_level(self.sda_pin, self._sda_low)
            self._drive_uio_bus(new_scl, new_sda)
            prev_scl, prev_sda = new_scl, new_sda
