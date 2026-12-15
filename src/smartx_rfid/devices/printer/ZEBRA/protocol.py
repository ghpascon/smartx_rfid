"""ZPL protocol pieces for the Zebra ZD621R (pure functions and data structures, no I/O).

Used by :class:`ZebraPrinter`:

- command builders (``~HS``, ``~HI``, ``~HQ``, SGD ``getvar``/``setvar``, control commands)
- ZPL job builders for RFID read (``^RFR`` + ``^HV``) and write (``^RFW``)
- stream splitting (``STX ... ETX`` frames and raw text lines) and reply parsers
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

STX = b"\x02"
ETX = b"\x03"
CRLF = "\r\n"

# Maximum amount of unparsed bytes kept while waiting for an ETX.
MAX_BUFFER = 64 * 1024

# --------------------------------------------------------------------------- #
# Simple commands
# --------------------------------------------------------------------------- #
HOST_STATUS = "~HS"
HOST_IDENTIFICATION = "~HI"
HOST_SERIAL_NUMBER = "~HQSN"
HOST_ERRORS = "~HQES"

PAUSE = "~PP"
RESUME = "~PS"
CANCEL_ALL = "~JA"
FEED = "~PH"
CALIBRATE_MEDIA = "~JC"
RESTART = "~JR"
PRINT_CONFIG_LABEL = "~WC"
CALIBRATE_RFID = "^XA^HR^XZ"

# Gen 2 memory banks used by ^RFR / ^RFW.
RFID_BANKS = {"reserved": 0, "epc": 1, "tid": 2, "user": 3}
RFID_AREAS = ("epc", "tid", "user")
# Header written by ^HV for each area; the reply line looks like ``EPC[E2801160...]``.
_AREA_HEADERS = {"epc": "EPC", "tid": "TID", "user": "USR"}
_HEADER_AREAS = {header: area for area, header in _AREA_HEADERS.items()} | {"RU": "serial"}

# ^HV returns at most this many characters per field (1 to 256).
HV_MAX_CHARS = 128

_HEX = re.compile(r"[0-9A-Fa-f]+")
_SGD_NAME = re.compile(r"[A-Za-z0-9_.\-]+")
_RFID_LINE = re.compile(r"^(EPC|TID|USR|RU)\[(.*)\]$")
_HOST_ID = re.compile(
    r"^(?P<model>[^,]+),(?P<firmware>[^,]+),(?P<dpmm>\d+),(?P<memory>\d+\s*KB)(?:,(?P<options>.*))?$", re.I
)


def command(text: str) -> bytes:
    """Encode a single host command (``~HS``, ``~JA``, ...) terminated by CR LF."""
    return (text + CRLF).encode("ascii")


def backfeed_sequence(value: str | int) -> bytes:
    """Build ``~JS`` to configure the printer's automatic backfeed sequence.

    Supported values: ``A`` (after), ``B`` (before), ``N`` (normal), ``O`` (off),
    or a percentage from 10 to 90 in increments of 10. This configures backfeed
    during the print cycle; it does not immediately reverse-feed the media.
    """
    sequence = str(value).strip().upper()
    if sequence not in {"A", "B", "N", "O"}:
        if not sequence.isdigit() or not 10 <= int(sequence) <= 90 or int(sequence) % 10:
            raise ValueError("backfeed must be A, B, N, O, or a percentage from 10 to 90 in steps of 10")
    return command(f"~JS{sequence}")


# --------------------------------------------------------------------------- #
# SGD (Set-Get-Do)
# --------------------------------------------------------------------------- #
def sgd_get(name: str) -> bytes:
    """``! U1 getvar "name"``."""
    _check_sgd_name(name)
    return f'! U1 getvar "{name}"{CRLF}'.encode("ascii")


def sgd_set(name: str, value: Any) -> bytes:
    """``! U1 setvar "name" "value"``."""
    _check_sgd_name(name)
    text = str(value)
    if any(char in text for char in '"\r\n'):
        raise ValueError("SGD value cannot contain quotes or line breaks")
    return f'! U1 setvar "{name}" "{text}"{CRLF}'.encode("ascii", errors="replace")


def sgd_execute(name: str) -> bytes:
    """Execute an SGD action exposed as a ``setvar`` without a value."""
    _check_sgd_name(name)
    return f'! U1 setvar "{name}"{CRLF}'.encode("ascii")


def sgd_do(name: str, value: str = "") -> bytes:
    """``! U1 do "name" "value"``."""
    _check_sgd_name(name)
    if any(char in value for char in '"\r\n'):
        raise ValueError("SGD value cannot contain quotes or line breaks")
    return f'! U1 do "{name}" "{value}"{CRLF}'.encode("ascii", errors="replace")


def _check_sgd_name(name: str) -> None:
    if not _SGD_NAME.fullmatch(name or ""):
        raise ValueError(f"Invalid SGD name: {name!r}")


def parse_sgd_value(line: str) -> str:
    """Remove the quotes of an SGD reply (``"value"`` -> ``value``)."""
    text = line.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1]
    return text


# --------------------------------------------------------------------------- #
# ZPL jobs (RFID)
# --------------------------------------------------------------------------- #
def validate_hex(value: str, name: str = "data", *, words: bool = True, max_chars: int | None = None) -> str:
    """Return ``value`` as upper-case hex or raise ``ValueError``.

    ``words=True`` requires whole 16-bit words (multiple of 4 hex characters), as Gen 2 memory is word based.
    """
    text = (value or "").strip().replace(" ", "").upper()
    if not _HEX.fullmatch(text):
        raise ValueError(f"{name} must be hexadecimal")
    if words and len(text) % 4:
        raise ValueError(f"{name} must be a multiple of 4 hex characters (16-bit words)")
    if not words and len(text) % 2:
        raise ValueError(f"{name} must have an even number of hex characters")
    if max_chars is not None and len(text) > max_chars:
        raise ValueError(f"{name} is too long (max {max_chars} hex characters)")
    return text


def _field_data(text: str) -> str:
    """Make sure free text can be placed inside ``^FD ... ^FS``."""
    if any(char in text for char in "^\r\n"):
        raise ValueError("Label text cannot contain '^' or line breaks")
    return text


def build_read_format(
    areas: tuple[str, ...] = ("epc",),
    *,
    tid_bytes: int = 12,
    user_bytes: int = 4,
    user_block: int = 0,
) -> str:
    """ZPL format that reads tag memory and returns it to the host (``^RFR`` + ``^HV``).

    Every requested area produces one reply line (``EPC[...]``, ``TID[...]``, ``USR[...]``).
    """
    selected = normalize_areas(areas)
    if not 1 <= tid_bytes <= 32 or not 1 <= user_bytes <= 32:
        raise ValueError("tid_bytes and user_bytes must be between 1 and 32")
    if user_block < 0:
        raise ValueError("user_block must be >= 0")

    read_commands = {
        # "E": reads the EPC length announced by the PC bits (variable length EPC).
        "epc": "^RFR,H,,,E",
        "tid": f"^RFR,H,0,{tid_bytes},{RFID_BANKS['tid']}",
        "user": f"^RFR,H,{user_block},{user_bytes},{RFID_BANKS['user']}",
    }
    # on_error "N": a failed read must not pause the printer.
    parts = ["^XA", "^RS8,,,1,N"]
    for number, area in enumerate(selected, start=1):
        parts.append(f"{read_commands[area]}^FN{number}^FS")
        parts.append(f"^FH_^HV{number},{HV_MAX_CHARS},{_AREA_HEADERS[area]}[,]_0D_0A,F^FS")
    parts.append("^XZ")
    return "".join(parts)


def build_ru_serial_format() -> str:
    """Build a ZPL format that returns the ``^RU`` 38-bit TID-derived serial.

    ``#H`` inserts the serial in hexadecimal and ``^HV`` returns it to the host
    under the ``RU[...]`` marker. This does not write to the EPC bank, but it
    executes a label format and can advance the media.
    """
    return "^XA^RS8,,,1,N^RU^FO10,10^A0N,50,50^FN1^FS^FN1^FD#H^FS^FH_^HV1,128,RU[,]_0D_0A,F^FS^XZ"


def build_write_epc_format(
    epc: str,
    text: str | None = None,
    *,
    attempts: int = 1,
    on_error: str = "P",
    x: int = 30,
    y: int = 30,
    font_height: int = 30,
) -> str:
    """ZPL format that encodes ``epc`` on the tag (``^RFW``) and optionally prints ``text`` on the label.

    The PC bits are adjusted to the EPC length. ``attempts`` is the number of labels the printer tries
    before applying ``on_error`` (``P`` pause, ``E`` error mode, ``N`` drop the job and continue).
    """
    epc = validate_hex(epc, "epc", max_chars=124)
    parts = ["^XA", _rfid_setup(attempts, on_error), f"^RFW,H,,,A^FD{epc}^FS"]
    if text:
        parts.append(f"^FO{int(x)},{int(y)}^A0N,{int(font_height)},{int(font_height)}^FD{_field_data(text)}^FS")
    parts.append("^XZ")
    return "".join(parts)


def build_write_memory_format(
    data: str,
    bank: str = "user",
    *,
    start_block: int = 0,
    attempts: int = 1,
    on_error: str = "P",
) -> str:
    """ZPL format that writes hex ``data`` into the ``user`` (or ``epc``) memory bank."""
    bank = bank.lower()
    if bank not in ("user", "epc"):
        raise ValueError("bank must be 'user' or 'epc'")
    data = validate_hex(data, "data", max_chars=64)
    if start_block < 0:
        raise ValueError("start_block must be >= 0")
    return "".join(
        [
            "^XA",
            _rfid_setup(attempts, on_error),
            f"^RFW,H,{int(start_block)},{len(data) // 2},{RFID_BANKS[bank]}^FD{data}^FS",
            "^XZ",
        ]
    )


def _rfid_setup(attempts: int, on_error: str) -> str:
    if not 1 <= attempts <= 10:
        raise ValueError("attempts must be between 1 and 10")
    on_error = on_error.upper()
    if on_error not in ("N", "P", "E"):
        raise ValueError("on_error must be 'N', 'P' or 'E'")
    return f"^RS8,,,{attempts},{on_error}"


def normalize_areas(areas: tuple[str, ...] | list[str] | str) -> tuple[str, ...]:
    """Validate and de-duplicate the memory areas to read (``epc``, ``tid``, ``user``)."""
    if isinstance(areas, str):
        areas = (areas,)
    selected: list[str] = []
    for area in areas:
        key = str(area).lower()
        if key not in RFID_AREAS:
            raise ValueError(f"Unknown RFID area {area!r}; use one of {RFID_AREAS}")
        if key not in selected:
            selected.append(key)
    if not selected:
        raise ValueError("At least one RFID area is required")
    return tuple(selected)


# --------------------------------------------------------------------------- #
# Stream splitting
# --------------------------------------------------------------------------- #
def extract_messages(buffer: bytearray) -> list[tuple[str, str]]:
    """Consume complete messages from ``buffer``.

    Returns ``("frame", text)`` for ``STX ... ETX`` replies (``~HS``, ``~HI``, ``~HQ``) and
    ``("line", text)`` for plain text lines (``^HV`` data, SGD replies). Incomplete data stays in the buffer.
    """
    messages: list[tuple[str, str]] = []
    while buffer:
        stx = buffer.find(STX)
        if stx != 0:
            # Text that arrives before the next frame (or without any frame) is made of lines.
            end = stx if stx > 0 else buffer.rfind(b"\n") + 1
            if end <= 0 and buffer.startswith(b'"'):
                # SGD getvar replies from some Link-OS firmware are quoted but have no CR/LF.
                escaped = False
                for index in range(1, len(buffer)):
                    byte = buffer[index]
                    if byte == ord('"') and not escaped:
                        trailing = bytes(buffer[index + 1 :])
                        if trailing in (b"", b"\r"):
                            end = index + 1
                            break
                    if byte == ord("\\") and not escaped:
                        escaped = True
                    else:
                        escaped = False
            if end <= 0:
                break
            chunk = bytes(buffer[:end])
            del buffer[:end]
            for line in chunk.decode("latin-1").splitlines():
                if line.strip():
                    messages.append(("line", line.strip()))
            continue
        etx = buffer.find(ETX)
        if etx < 0:
            if len(buffer) > MAX_BUFFER:
                buffer.clear()
            break
        text = bytes(buffer[1:etx]).decode("latin-1")
        del buffer[: etx + 1]
        messages.append(("frame", text))
    if len(buffer) > MAX_BUFFER:
        buffer.clear()
    return messages


# --------------------------------------------------------------------------- #
# ~HS status
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ZebraStatus:
    """Decoded ``~HS`` host status (strings 1 and 2)."""

    paper_out: bool = False
    paused: bool = False
    label_length: int = 0
    formats_in_buffer: int = 0
    buffer_full: bool = False
    partial_format: bool = False
    corrupt_ram: bool = False
    under_temp: bool = False
    over_temp: bool = False
    head_up: bool = False
    ribbon_out: bool = False
    thermal_transfer: bool = False
    print_mode: int = 0
    label_waiting: bool = False
    labels_remaining: int = 0
    format_while_printing: bool = False
    graphics_stored: int = 0

    @property
    def has_error(self) -> bool:
        """A condition that needs the operator (media, head, ribbon, temperature, memory)."""
        return (
            self.paper_out
            or self.head_up
            or (self.thermal_transfer and self.ribbon_out)
            or self.over_temp
            or self.corrupt_ram
        )

    @property
    def is_busy(self) -> bool:
        """The printer is processing or printing at least one format.

        ``format_while_printing`` is not used: the ZD621R reports ``1`` in that field even when idle.
        """
        return self.formats_in_buffer > 0 or self.labels_remaining > 0

    @property
    def can_print(self) -> bool:
        """A new job can be sent right now (a job being printed does not block the queue)."""
        return not (self.has_error or self.paused or self.buffer_full or self.partial_format or self.label_waiting)

    @property
    def label(self) -> str:
        """Short state name used by the ``status`` event."""
        if self.paper_out:
            return "error: paper_out"
        if self.head_up:
            return "error: head_open"
        if self.thermal_transfer and self.ribbon_out:
            return "error: ribbon_out"
        if self.over_temp:
            return "error: over_temp"
        if self.corrupt_ram:
            return "error: corrupt_ram"
        if self.paused:
            return "paused"
        if self.buffer_full:
            return "busy: receive_buffer_full"
        if self.partial_format:
            return "busy: partial_format"
        if self.label_waiting:
            return "waiting: label_present"
        if self.is_busy:
            return "printing"
        if self.under_temp:
            return "warning: under_temp"
        return "ready"

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.update(
            {
                "status": self.label,
                "can_print": self.can_print,
                "has_error": self.has_error,
                "is_busy": self.is_busy,
            }
        )
        return data


def split_hs_fields(text: str) -> list[str] | None:
    """Split one ``~HS`` line into its comma separated fields (``None`` if it is not a ``~HS`` line)."""
    body = text.strip()
    if "," not in body or not re.fullmatch(r"[\d,\s]+", body):
        return None
    return [re.sub(r"\D", "", field) for field in body.split(",")]


def parse_hs(string1: list[str], string2: list[str]) -> ZebraStatus:
    """Build a :class:`ZebraStatus` from ``~HS`` strings 1 (12 fields) and 2 (11 fields)."""
    if len(string1) != 12 or len(string2) != 11:
        raise ValueError("Invalid ~HS strings")

    def flag(value: str) -> bool:
        return value == "1"

    def number(value: str) -> int:
        return int(value) if value else 0

    return ZebraStatus(
        paper_out=flag(string1[1]),
        paused=flag(string1[2]),
        label_length=number(string1[3]),
        formats_in_buffer=number(string1[4]),
        buffer_full=flag(string1[5]),
        partial_format=flag(string1[7]),
        corrupt_ram=flag(string1[9]),
        under_temp=flag(string1[10]),
        over_temp=flag(string1[11]),
        head_up=flag(string2[2]),
        ribbon_out=flag(string2[3]),
        thermal_transfer=flag(string2[4]),
        print_mode=number(string2[5]),
        label_waiting=flag(string2[7]),
        labels_remaining=number(string2[8]),
        format_while_printing=flag(string2[9]),
        graphics_stored=number(string2[10]),
    )


# --------------------------------------------------------------------------- #
# Other replies
# --------------------------------------------------------------------------- #
def parse_host_identification(text: str) -> dict[str, Any] | None:
    """Parse the ``~HI`` reply (``ZD621R-203dpi,V93.21.18Z,8,8192KB``)."""
    match = _HOST_ID.match(text.strip())
    if not match:
        return None
    return {
        "model": match["model"].strip(),
        "firmware": match["firmware"].strip(),
        "dots_per_mm": int(match["dpmm"]),
        "memory": match["memory"].replace(" ", "").upper(),
    }


def is_serial_number_reply(text: str) -> bool:
    return "SERIAL NUMBER" in text.upper()


def parse_serial_number(text: str) -> str | None:
    """Parse the ``~HQSN`` reply (``SERIAL NUMBER`` header followed by the number)."""
    lines = [line.strip() for line in text.replace("\x02", "").replace("\x03", "").splitlines() if line.strip()]
    lines = [line for line in lines if "SERIAL NUMBER" not in line.upper()]
    return lines[-1] if lines else None


_ERROR_FLAGS = {
    0x00000001: "media_out",
    0x00000002: "ribbon_out",
    0x00000004: "head_open",
    0x00000008: "cutter_fault",
    0x00000010: "printhead_over_temperature",
    0x00000020: "motor_over_temperature",
    0x00000040: "bad_printhead_element",
    0x00000080: "printhead_detection_error",
    0x00000100: "invalid_firmware_config",
    0x00000200: "printhead_thermistor_open",
    0x00010000: "paused",
}
_WARNING_FLAGS = {
    0x00000001: "need_to_calibrate_media",
    0x00000002: "clean_printhead",
    0x00000004: "replace_printhead",
    0x00000008: "paper_near_end",
}


def is_error_status_reply(text: str) -> bool:
    return "PRINTER STATUS" in text.upper()


def parse_error_status(text: str) -> dict[str, Any]:
    """Parse the ``~HQES`` reply into ``{"errors": [...], "warnings": [...], "has_error", "has_warning"}``."""
    values: dict[str, tuple[bool, int]] = {}
    for kind in ("ERRORS", "WARNINGS"):
        match = re.search(rf"{kind}:\s*(\d)\s+([0-9A-Fa-f]{{8}})\s+([0-9A-Fa-f]{{8}})", text)
        values[kind] = (match is not None and match[1] == "1", int(match[3], 16) if match else 0)

    def names(value: int, table: dict[int, str]) -> list[str]:
        return [name for bit, name in table.items() if value & bit]

    errors = names(values["ERRORS"][1], _ERROR_FLAGS)
    warnings = names(values["WARNINGS"][1], _WARNING_FLAGS)
    return {
        "errors": errors,
        "warnings": warnings,
        "has_error": values["ERRORS"][0],
        "has_warning": values["WARNINGS"][0],
    }


def parse_rfid_line(line: str) -> tuple[str, str] | None:
    """Parse one ``^HV`` reply line (``EPC[...]``) into ``(area, hex)``; ``None`` for other text."""
    match = _RFID_LINE.match(line.strip())
    if not match:
        return None
    value = re.sub(r"[^0-9A-Fa-f]", "", match[2]).lower()
    return _HEADER_AREAS[match[1]], value
