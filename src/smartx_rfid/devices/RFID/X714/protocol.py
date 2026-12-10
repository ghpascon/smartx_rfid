"""Constants and validators for the X714 text protocol.

The protocol itself is documented in ``commands.md``. Everything that is sent
to the reader must pass through these validators so malformed values never
reach the firmware (and so user supplied text can never inject extra commands:
``#`` starts a new command and CR/LF terminate it).
"""

import ipaddress
import re
from typing import Any, Iterable

DEFAULT_PASSWORD = "00000000"

# Memory banks accepted by the firmware (name or number) -> canonical name.
MEMORY_BANKS = {
    "reserved": "reserved",
    "0": "reserved",
    "epc": "epc",
    "1": "epc",
    "tid": "tid",
    "2": "tid",
    "user": "user",
    "3": "user",
}
WRITABLE_BANKS = ("reserved", "epc", "user")

LOCK_AREAS = ("kill", "access", "epc", "tid", "user")
LOCK_PROTECTIONS = ("open", "permopen", "password", "permlock")
PERMANENT_LOCKS = ("permopen", "permlock")
WRITE_LOCK_AREAS = ("epc", "access", "user")

TARGET_TYPES = ("epc", "tid")
INVENTORY_MASK_BANKS = ("epc", "tid", "user")
INVENTORY_TARGETS = ("a", "b")
READ_MODES = {"hid": "hid", "normal": "normal", "usb": "normal"}

TID_HEX_LENGTH = 24
PASSWORD_HEX_LENGTH = 8

_HEX_RE = re.compile(r"^[0-9A-Fa-f]+$")
_TRUE_VALUES = {"on", "true", "1", "yes", "enabled", "enable"}
_FALSE_VALUES = {"off", "false", "0", "no", "disabled", "disable"}


# ---------------------------------------------------------------------------
# Encoding helpers
# ---------------------------------------------------------------------------
def on_off(value: Any, field: str = "value") -> str:
    """Convert ``bool`` / ``on`` / ``off`` / ``true`` / ``false`` to ``on`` or ``off``."""
    parsed = parse_bool(value)
    if parsed is None:
        raise ValueError(f"{field} must be a boolean or on/off, got {value!r}")
    return "on" if parsed else "off"


def parse_bool(value: Any) -> bool | None:
    """Return the boolean represented by *value* or ``None`` if it is not boolean-like."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUE_VALUES:
            return True
        if text in _FALSE_VALUES:
            return False
    return None


def validate_int(value: Any, field: str, minimum: int | None = None, maximum: int | None = None) -> int:
    """Validate an integer (``bool`` is rejected) inside an optional inclusive range."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{field} must be <= {maximum}, got {value}")
    return value


def validate_choice(value: Any, field: str, choices: Iterable[str]) -> str:
    """Validate a case-insensitive string choice and return it lower-cased."""
    options = tuple(choices)
    if not isinstance(value, str) or value.strip().lower() not in options:
        raise ValueError(f"{field} must be one of {options}, got {value!r}")
    return value.strip().lower()


def validate_hex(
    value: Any,
    field: str,
    *,
    length: int | None = None,
    multiple_of: int | None = None,
) -> str:
    """Validate a hexadecimal string and return it upper-cased."""
    if not isinstance(value, str) or not _HEX_RE.match(value):
        raise ValueError(f"{field} must contain only hexadecimal characters, got {value!r}")
    if length is not None and len(value) != length:
        raise ValueError(f"{field} must have exactly {length} hex characters, got {len(value)}")
    if multiple_of is not None and len(value) % multiple_of != 0:
        raise ValueError(f"{field} length must be a multiple of {multiple_of} hex characters, got {len(value)}")
    return value.upper()


def validate_password(value: Any, field: str = "password") -> str:
    """Validate a Gen2 access/kill password (8 hex characters)."""
    return validate_hex(value, field, length=PASSWORD_HEX_LENGTH)


def validate_epc(value: Any, field: str = "epc") -> str:
    """Validate an EPC (hex, multiple of 4 characters)."""
    return validate_hex(value, field, multiple_of=4)


def validate_target(target_type: Any, target_value: Any) -> tuple[str, str]:
    """Validate the tag filter used by tag operations: ``(epc|tid, value)``."""
    kind = validate_choice(target_type, "target_type", TARGET_TYPES)
    if kind == "tid":
        return kind, validate_hex(target_value, "target_value", length=TID_HEX_LENGTH)
    return kind, validate_epc(target_value, "target_value")


def validate_memory_bank(value: Any, field: str = "memory", allowed: Iterable[str] | None = None) -> str:
    """Normalise a memory bank (name or number) to its canonical name."""
    bank = MEMORY_BANKS.get(str(value).strip().lower()) if value is not None else None
    if bank is None:
        raise ValueError(f"{field} must be one of reserved/epc/tid/user (or 0-3), got {value!r}")
    if allowed is not None and bank not in tuple(allowed):
        raise ValueError(f"{field} must be one of {tuple(allowed)} for this operation, got {bank!r}")
    return bank


def validate_text(value: Any, field: str, *, allow_empty: bool = True) -> str:
    """Validate free text sent after ``:`` (SSID, password, URL, prefix...).

    The firmware drops non printable/non ASCII characters and treats ``#`` as the
    start of a new command, so those characters are rejected instead of being
    silently corrupted or interpreted as extra commands.
    """
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string, got {value!r}")
    if not allow_empty and value == "":
        raise ValueError(f"{field} must not be empty")
    if "#" in value:
        raise ValueError(f"{field} must not contain '#'")
    if any(ord(ch) < 32 or ord(ch) > 126 for ch in value):
        raise ValueError(f"{field} must contain only printable ASCII characters")
    return value


def validate_ipv4(value: Any, field: str = "ip") -> str:
    """Validate an IPv4 address (also used for gateway and subnet mask)."""
    try:
        return str(ipaddress.IPv4Address(value))
    except (ipaddress.AddressValueError, ValueError, TypeError) as exc:
        raise ValueError(f"{field} must be a valid IPv4 address, got {value!r}") from exc


# ---------------------------------------------------------------------------
# Decoding helpers
# ---------------------------------------------------------------------------
def parse_key_values(text: str, separator: str = ";") -> dict[str, str]:
    """Parse ``k1=v1;k2=v2`` into a dict. Items without ``=`` are ignored."""
    result: dict[str, str] = {}
    for item in text.split(separator):
        if "=" not in item:
            continue
        key, value = item.split("=", 1)
        key = key.strip()
        if key:
            result[key] = value.strip()
    return result


def convert_value(value: str, kind: str) -> Any:
    """Convert a protocol value according to *kind* (``int``, ``float``, ``bool``, ``int_list``, ``str``).

    If the value cannot be converted the original text is returned.
    """
    text = value.strip()
    try:
        if kind == "int":
            return int(text)
        if kind == "float":
            return float(text)
        if kind == "bool":
            parsed = parse_bool(text)
            return parsed if parsed is not None else text
        if kind == "int_list":
            return [int(item) for item in text.split(",") if item.strip()]
    except ValueError:
        return text
    return text
