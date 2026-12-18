"""Build JANUS boot images and upload them over the loader UART.

The image format is documented in ``docs/boot.md`` and implemented in
``src/janus_boot.sv``. All multi-byte fields are little endian.

    from janus.flash import build_image
    image = build_image(code_bytes, entry0=0, entry1=8)
    image.blob            # bytes to send to the chip

``pyserial`` is only needed for :func:`send_image`; building images has no
third-party dependencies.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from .assembler import Program, assemble_file
from .isa import ISA

MAGIC = b"JANUS"
VERSION = 1
HEADER_LEN = 19          # magic (5) + version (1) + flags (1) + four fields (12)
CRC_LEN = 4
FLAG_VERIFY_ONLY = 0x02
DEFAULT_BAUD = 115200
MAX_CODE_WORDS = 1024
MAX_DATA_WORDS = 512


class FlashError(Exception):
    """Image construction or upload failure."""


@dataclass(frozen=True)
class Image:
    """A complete boot packet plus the fields used to build it."""

    blob: bytes
    entry0: int
    entry1: int
    code_words: int
    data_words: int

    @property
    def payload_words(self) -> int:
        return self.code_words + self.data_words

    def __len__(self) -> int:
        return len(self.blob)


def _word_count(blob: bytes, what: str) -> int:
    if len(blob) % 4:
        raise FlashError(f"{what} must be a whole number of 32-bit words")
    return len(blob) // 4


def build_image(
    code: bytes,
    data: bytes = b"",
    *,
    entry0: int = 0,
    entry1: int = 0,
    verify_only: bool = False,
) -> Image:
    """Assemble a boot packet from raw code and data bytes."""

    code_words = _word_count(code, "code")
    data_words = _word_count(data, "data")
    if code_words > MAX_CODE_WORDS:
        raise FlashError(f"code is {code_words} words, instruction memory holds {MAX_CODE_WORDS}")
    if data_words > MAX_DATA_WORDS:
        raise FlashError(f"data is {data_words} words, data memory holds {MAX_DATA_WORDS}")
    if not (0 <= entry0 < MAX_CODE_WORDS):
        raise FlashError(f"entry0 {entry0} is outside instruction memory")
    if not (0 <= entry1 < MAX_CODE_WORDS):
        raise FlashError(f"entry1 {entry1} is outside instruction memory")

    flags = FLAG_VERIFY_ONLY if verify_only else 0
    header = (
        MAGIC
        + bytes([VERSION, flags])
        + struct.pack("<IIHH", entry0, entry1, code_words, data_words)
    )
    payload = code + data
    crc = zlib.crc32(header + payload) & 0xFFFFFFFF
    blob = header + struct.pack("<I", crc) + payload
    return Image(blob, entry0, entry1, code_words, data_words)


def program_to_image(
    program: Program,
    isa: ISA,
    *,
    entry0: int = 0,
    entry1: int | None = None,
    data: bytes = b"",
    verify_only: bool = False,
) -> Image:
    """Build an image from an assembled program.

    When ``entry1`` is None a HALT instruction is appended and context 1 starts
    there, so a single-context program does not run twice.
    """

    words = list(program.words)
    if entry1 is None:
        halt_word = (int(isa.instructions["HALT"].opcode) & 0xFF) << 24
        entry1 = len(words)
        words.append(halt_word)
    code = b"".join((word & 0xFFFFFFFF).to_bytes(4, "little") for word in words)
    return build_image(
        code,
        data,
        entry0=entry0,
        entry1=entry1,
        verify_only=verify_only,
    )


def _resolve_entry(value: int | str, symbols: dict[str, int] | None = None) -> int:
    """Accept a label name or a numeric literal (decimal or 0x-prefixed)."""
    if isinstance(value, int):
        return value
    if symbols is not None and value in symbols:
        return int(symbols[value])
    try:
        return int(value, 0)
    except ValueError as exc:
        raise FlashError(f"unknown entry point {value!r}") from exc


def load_image_file(
    path: Path,
    isa: ISA,
    *,
    entry0: int | str = 0,
    entry1: int | str | None = None,
    data_path: Path | None = None,
    verify_only: bool = False,
) -> Image:
    """Build an image from a ``.s``, ``.bin`` or ``.hex`` file."""

    suffix = path.suffix.lower()
    if suffix == ".s":
        program = assemble_file(path, isa)
        entry0_word = _resolve_entry(entry0, program.symbols)
        entry1_word = None if entry1 is None else _resolve_entry(entry1, program.symbols)
        data = data_path.read_bytes() if data_path else b""
        return program_to_image(
            program,
            isa,
            entry0=entry0_word,
            entry1=entry1_word,
            data=data,
            verify_only=verify_only,
        )

    if suffix in (".hex", ".txt"):
        text = path.read_text(encoding="utf-8")
        words = [int(line, 16) for line in text.splitlines() if line.strip()]
        code = b"".join((word & 0xFFFFFFFF).to_bytes(4, "little") for word in words)
    elif suffix == ".bin":
        code = path.read_bytes()
    else:
        raise FlashError(f"unsupported image type {path.suffix!r}; use .s, .bin or .hex")

    entry0_word = _resolve_entry(entry0)
    if entry1 is None:
        entry1_word = _word_count(code, "code")
        code += struct.pack("<I", 0x51000000)  # HALT
    else:
        entry1_word = _resolve_entry(entry1)
    data = data_path.read_bytes() if data_path else b""
    return build_image(
        code,
        data,
        entry0=entry0_word,
        entry1=entry1_word,
        verify_only=verify_only,
    )


def send_image(image: Image, port: str, *, baud: int = DEFAULT_BAUD, timeout: float = 10.0) -> None:
    """Send an image and wait for the loader's ACK.

    Raises :class:`FlashError` if pyserial is missing, the port fails, or the
    loader returns a NAK.
    """

    try:
        import serial  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise FlashError("pyserial is required to flash a board: pip install pyserial") from exc

    try:
        link = serial.Serial(port, baud, timeout=timeout)
    except Exception as exc:  # pyserial raises SerialException, OSError, ...
        raise FlashError(f"cannot open {port}: {exc}") from exc

    try:
        link.write(image.blob)
        link.flush()
        reply = link.read(1)
        if reply == b"K":
            return
        if reply == b"N":
            code = link.read(1)
            value = code[0] if code else None
            raise FlashError(f"loader rejected the image (error {value})")
        raise FlashError(f"no response from the loader (got {reply!r})")
    finally:
        link.close()
