"""EPC serialization and sequence helpers for print jobs.

A *serializer* is any callable ``serial -> epc_hex``. Two are provided:

- :class:`GtinSerializer`: SGTIN-96 from a GTIN and a numeric serial (uses ``smartx_rfid.parser.serialize_gtin``);
- :class:`SplitSerializer`: fixed split EPC, ``product_code + serial`` zero padded to 24 hex characters.

All EPCs leave this module as upper-case hex, multiple of 4 characters (whole 16-bit words).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from smartx_rfid.parser.main import get_serial_from_tid, serialize_gtin, serialize_split

from .errors import PrintJobValidationError, SerializationError

EpcSerializer = Callable[[int | str], str]

# Largest batch a single call may create (protects against typos such as a missing digit in ``end``).
MAX_SEQUENCE = 10_000
# SGTIN-96 reserves 38 bits for the serial.
MAX_SGTIN_SERIAL = (1 << 38) - 1
MAX_EPC_CHARS = 124

_HEX = re.compile(r"[0-9A-Fa-f]+")
_DIGITS = re.compile(r"[0-9]+")


def normalize_epc(epc: str) -> str:
    """Upper-case hex EPC, validated as whole 16-bit words."""
    text = str(epc).strip().replace(" ", "").upper()
    if not _HEX.fullmatch(text):
        raise SerializationError(f"EPC must be hexadecimal: {epc!r}")
    if len(text) % 4 or len(text) > MAX_EPC_CHARS:
        raise SerializationError(f"EPC must be a multiple of 4 hex characters (max {MAX_EPC_CHARS}): {epc!r}")
    return text


def normalize_tid(tid: str) -> str:
    """Upper-case 96-bit TID (24 hex characters)."""
    text = str(tid).strip().replace(" ", "").upper()
    if not re.fullmatch(r"[0-9A-F]{24}", text):
        raise SerializationError(f"TID must be 24 hexadecimal characters: {tid!r}")
    return text


def serial_from_tid(tid: str) -> str:
    """40-bit tag serial (decimal string) extracted from a TID."""
    text = normalize_tid(tid)
    serial = get_serial_from_tid(text)
    if serial is None:
        raise SerializationError(f"Could not extract a serial from TID {text}")
    return serial


@dataclass(frozen=True)
class GtinSerializer:
    """SGTIN-96 EPC from a GTIN (8 to 14 digits) and a numeric serial."""

    gtin: str

    def __post_init__(self):
        gtin = str(self.gtin).strip()
        if not _DIGITS.fullmatch(gtin) or not 8 <= len(gtin) <= 14:
            raise SerializationError(f"GTIN must have 8 to 14 digits: {self.gtin!r}")
        object.__setattr__(self, "gtin", gtin)

    def __call__(self, serial: int | str) -> str:
        text = str(serial).strip()
        if not _DIGITS.fullmatch(text) or int(text) > MAX_SGTIN_SERIAL:
            raise SerializationError(f"SGTIN serial must be a number up to {MAX_SGTIN_SERIAL}: {serial!r}")
        try:
            return normalize_epc(serialize_gtin(self.gtin, str(int(text))))
        except SerializationError:
            raise
        except Exception as e:
            raise SerializationError(f"Could not serialize GTIN {self.gtin} with serial {serial}: {e}") from e


@dataclass(frozen=True)
class SplitSerializer:
    """``product_code`` followed by the serial, zero padded to 24 hex characters."""

    product_code: str
    product_code_length: int = 12

    def __post_init__(self):
        code = str(self.product_code).strip()
        if not _HEX.fullmatch(code):
            raise SerializationError(f"Product code must be hexadecimal: {self.product_code!r}")
        if not 1 <= self.product_code_length <= 23 or len(code) > self.product_code_length:
            raise SerializationError("Product code is longer than product_code_length (1 to 23)")
        object.__setattr__(self, "product_code", code)

    def __call__(self, serial: int | str) -> str:
        try:
            return normalize_epc(serialize_split(self.product_code, str(serial).strip(), self.product_code_length))
        except SerializationError:
            raise
        except Exception as e:
            raise SerializationError(f"Could not serialize {self.product_code} with serial {serial}: {e}") from e


# --------------------------------------------------------------------------- #
# Sequences
# --------------------------------------------------------------------------- #
def _span(start: int, end: int | None, count: int | None, step: int) -> list[int]:
    if (end is None) == (count is None):
        raise PrintJobValidationError("Provide exactly one of 'end' or 'count'")
    if step < 1:
        raise PrintJobValidationError("step must be >= 1")
    if count is None:
        if end < start:
            raise PrintJobValidationError("end must be >= start")
        count = (end - start) // step + 1
    if not 1 <= count <= MAX_SEQUENCE:
        raise PrintJobValidationError(f"The sequence must have between 1 and {MAX_SEQUENCE} items (got {count})")
    return [start + i * step for i in range(count)]


def epc_sequence(
    start_epc: str,
    *,
    end_epc: str | None = None,
    count: int | None = None,
    step: int = 1,
) -> list[str]:
    """Consecutive hex EPCs from ``start_epc`` up to ``end_epc`` (inclusive) or for ``count`` items."""
    start = normalize_epc(start_epc)
    end = None
    if end_epc is not None:
        end_text = normalize_epc(end_epc)
        if len(end_text) != len(start):
            raise PrintJobValidationError("start_epc and end_epc must have the same length")
        end = int(end_text, 16)
    values = _span(int(start, 16), end, count, step)
    if values[-1] >= 16 ** len(start):
        raise PrintJobValidationError("The sequence overflows the EPC length")
    return [f"{value:0{len(start)}X}" for value in values]


def serial_sequence(
    start_serial: int | str,
    *,
    end_serial: int | str | None = None,
    count: int | None = None,
    step: int = 1,
) -> list[int]:
    """Consecutive numeric serials from ``start_serial`` up to ``end_serial`` (inclusive) or for ``count`` items."""
    try:
        start = int(start_serial)
        end = None if end_serial is None else int(end_serial)
    except (TypeError, ValueError) as e:
        raise PrintJobValidationError(f"Serials must be integers: {e}") from e
    if start < 0:
        raise PrintJobValidationError("Serials cannot be negative")
    return _span(start, end, count, step)
