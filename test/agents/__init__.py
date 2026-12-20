"""Protocol agents used by the cocotb tests."""

from .uart import (  # noqa: F401
    DEFAULT_DIV,
    FramingError,
    ParityError,
    UartAgent,
    UartTimeoutError,
)

from .spi import SpiAgent, SpiTimeoutError  # noqa: F401

from .i2c import I2cAgent, I2cTimeoutError  # noqa: F401
