import logging
from typing import Any, Callable

from .protocol import (
    INVENTORY_MASK_BANKS,
    INVENTORY_TARGETS,
    READ_MODES,
    on_off,
    validate_choice,
    validate_hex,
    validate_int,
    validate_memory_bank,
    validate_text,
)


def _validate_write_power(value: Any) -> str:
    if isinstance(value, str) and value.strip().lower() == "auto":
        return "auto"
    return str(validate_int(value, "write_power", 0))


def _validate_simple_send_format(value: Any) -> str:
    """Accept ``"rchlo"``, ``"renner"``, ``"start;end"`` or a ``(start, end)`` tuple."""
    if isinstance(value, (tuple, list)) and len(value) == 2:
        start = validate_int(value[0], "simple_send_format.start", 0)
        end = validate_int(value[1], "simple_send_format.end", 0)
        return f"{start};{end}"
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("rchlo", "renner"):
            return text
        parts = text.split(";")
        if len(parts) == 2 and all(p.strip().isdigit() for p in parts):
            return f"{int(parts[0])};{int(parts[1])}"
    raise ValueError(f"simple_send_format must be 'rchlo', 'renner', 'start;end' or (start, end), got {value!r}")


def _validate_optional_hex(value: Any, field: str) -> str:
    if value == "":
        return ""
    return validate_hex(value, field)


# name -> (validator returning the value as sent on the wire, command template)
# Order matters: it is the order used by config_reader().
READER_SETTINGS: dict[str, tuple[Callable[[Any], str], str]] = {
    "rf_mode": (lambda v: str(validate_int(v, "rf_mode", 0)), "#rf_mode:{}"),
    "read_tid": (lambda v: on_off(v, "read_tid"), "#read_tid:{}"),
    "q_value": (lambda v: str(validate_int(v, "q_value", 0, 15)), "#q_value:{}"),
    "inv_target": (lambda v: validate_choice(v, "inv_target", INVENTORY_TARGETS), "#inv_target:{}"),
    "scan_time": (lambda v: str(validate_int(v, "scan_time", 0, 255)), "#scan_time:{}"),
    "write_retry": (lambda v: str(validate_int(v, "write_retry", 0, 7)), "#write_retry:{}"),
    "write_power": (_validate_write_power, "#write_power:{}"),
    "ant_check": (lambda v: on_off(v, "ant_check"), "#ant_check:{}"),
    "read_interval": (lambda v: str(validate_int(v, "read_interval", 50)), "#read_interval:{}"),
    "gpi_stop_delay": (lambda v: str(validate_int(v, "gpi_stop_delay", 0)), "#gpi_stop_delay:{}"),
    "buzzer_pwm": (lambda v: on_off(v, "buzzer_pwm"), "#buzzer_pwm:{}"),
    "buzzer_freq": (lambda v: str(validate_int(v, "buzzer_freq", 100, 10000)), "#set_buzzer_freq:{}"),
    "indicator_time": (lambda v: str(validate_int(v, "indicator_time", 0)), "#set_indicator_time:{}"),
    "simple_send_format": (_validate_simple_send_format, "#simple_send_format:{}"),
    "write_prefix": (lambda v: _validate_optional_hex(v, "write_prefix"), "#write_prefix:{}"),
}

# Value sent on connect when the parameter is None or invalid (every setting is always sent).
DEFAULT_READER_SETTINGS: dict[str, Any] = {
    "rf_mode": 5,
    "read_tid": True,
    "q_value": 4,
    "inv_target": "a",
    "scan_time": 0,
    "write_retry": 3,
    "write_power": "auto",
    "ant_check": False,
    "read_interval": 50,
    "gpi_stop_delay": 0,
    "buzzer_pwm": False,
    "buzzer_freq": 2700,
    "indicator_time": 100,
    "simple_send_format": (0, 24),
    "write_prefix": "",
}

SET_CMD_SUBCOMMANDS = (
    "set_ant",
    "session",
    "read_power",
    "buzzer",
    "gpi_stop_delay",
    "decode_gtin",
    "start_reading",
    "gpi_start",
    "always_send",
    "simple_send",
    "simple_send_format",
    "keyboard",
)

MAX_ANTENNAS = 4


class ReaderConfigCommands:
    """Reader/inventory configuration commands for X714.

    All methods validate their arguments (raising ``ValueError``) and only send
    the command. The reader answers asynchronously; answers are published as
    events by ``OnReceive`` (for example the ``setting`` event).
    """

    # ------------------------------------------------------------------
    # Optional settings applied on connect
    # ------------------------------------------------------------------
    def init_reader_settings(self, settings: dict[str, Any]) -> None:
        """Validate the constructor settings. ``None`` or invalid values fall back to the default,
        so every setting is always sent on connect."""
        self.reader_settings: dict[str, str] = {}
        for name in READER_SETTINGS:
            value = settings.get(name)
            if value is not None:
                try:
                    self.reader_settings[name] = READER_SETTINGS[name][0](value)
                    continue
                except ValueError as exc:
                    logging.warning(
                        f"[{getattr(self, 'name', 'X714')}] Invalid setting '{name}': {exc}. "
                        f"Using default {DEFAULT_READER_SETTINGS[name]!r}"
                    )
            self.reader_settings[name] = READER_SETTINGS[name][0](DEFAULT_READER_SETTINGS[name])

    def reader_settings_commands(self) -> list[str]:
        """Commands needed to apply the optional settings configured on this device."""
        settings = getattr(self, "reader_settings", {})
        return [READER_SETTINGS[name][1].format(settings[name]) for name in READER_SETTINGS if name in settings]

    def _apply_setting(self, name: str, value: Any) -> None:
        validator, template = READER_SETTINGS[name]
        wire_value = validator(value)
        if not hasattr(self, "reader_settings"):
            self.reader_settings = {}
        self.reader_settings[name] = wire_value
        self.write(template.format(wire_value))

    # ------------------------------------------------------------------
    # Power, session and antennas
    # ------------------------------------------------------------------
    def get_power(self) -> None:
        """Request antenna 1 power. Answer: ``#ANT_POWER:[value]``."""
        self.write("#get_power")

    def set_read_power(self, power: int) -> None:
        """Set the read power (dBm) of every antenna."""
        power = validate_int(power, "power", 0)
        for ant in self.ant_dict.values():
            ant["power"] = power
        self.write(f"#read_power:{power}")

    def get_session(self) -> None:
        """Request the current Gen2 session. Answer: ``#SESSION:[value]``."""
        self.write("#get_session")

    def set_session(self, session: int) -> None:
        """Set the Gen2 session (0-3)."""
        self.session = validate_int(session, "session", 0, 3)
        self.write(f"#session:{self.session}")

    def set_antenna(self, antenna: int, active: bool = True, power: int = 22, rssi: int = -120) -> None:
        """Configure one antenna.

        Args:
            antenna: Antenna number (1-4)
            active: Enable the antenna
            power: TX power in dBm
            rssi: Minimum RSSI in dBm (negative)
        """
        antenna = validate_int(antenna, "antenna", 1, MAX_ANTENNAS)
        power = validate_int(power, "power", 0)
        rssi = validate_int(rssi, "rssi")
        state = on_off(active, "active")
        self.ant_dict[str(antenna)] = {"active": state == "on", "power": power, "rssi": rssi}
        self.write(f"#set_ant:{antenna},{state},{power},{abs(rssi)}")

    # ------------------------------------------------------------------
    # Inventory parameters
    # ------------------------------------------------------------------
    def set_rf_mode(self, rf_mode: int) -> None:
        """Set the RF mode (valid values are listed by ``get_rf_modes``)."""
        self._apply_setting("rf_mode", rf_mode)

    def get_rf_mode(self) -> None:
        """Request the RF mode. Answers: ``#RF_MODE`` (stored) and ``#RF_MODE_READER`` (active)."""
        self.write("#get_rf_mode")

    def get_rf_modes(self) -> None:
        """List valid RF modes. Answer: ``#RF_MODES:[n1],[n2],...``."""
        self.write("#rf_modes")

    def get_rf_modes_info(self) -> None:
        """List RF modes with description. Answer ends with ``#RF_MODE_INFO:END``."""
        self.write("#rf_modes_info")

    def set_read_tid(self, enabled: bool) -> None:
        """Read EPC+TID (``True``) or only EPC (``False``, EPC becomes the tag key)."""
        self._apply_setting("read_tid", enabled)

    def set_q_value(self, q_value: int) -> None:
        """Initial Q value of the inventory (0-15)."""
        self._apply_setting("q_value", q_value)

    def set_inv_target(self, target: str) -> None:
        """Inventory target (``a`` or ``b``)."""
        self._apply_setting("inv_target", target)

    def set_scan_time(self, scan_time: int) -> None:
        """Scan time per antenna in units of 100 ms (0-255, 0 = minimum)."""
        self._apply_setting("scan_time", scan_time)

    def set_inventory_mask(self, memory: str, mask: str, address_bits: int | None = None) -> None:
        """Filter the inventory by a mask.

        Args:
            memory: ``epc``, ``tid`` or ``user``
            mask: Mask in hexadecimal (4 bits per character)
            address_bits: Start address in bits. Firmware default: epc=32, tid/user=0
        """
        bank = validate_memory_bank(memory, "memory", INVENTORY_MASK_BANKS)
        mask = validate_hex(mask, "mask")
        if address_bits is None:
            self.write(f"#inv_mask:{bank};{mask}")
        else:
            address_bits = validate_int(address_bits, "address_bits", 0)
            self.write(f"#inv_mask:{bank};{address_bits};{mask}")

    def clear_inventory_mask(self) -> None:
        """Remove the inventory mask."""
        self.write("#inv_mask:off")

    def get_inventory_config(self) -> None:
        """Request the inventory configuration summary. Answer: ``#INVENTORY_CONFIG:k=v;...``."""
        self.write("#get_inventory_config")

    def set_read_interval(self, milliseconds: int) -> None:
        """Minimum interval between sends of the same tag (minimum 50 ms)."""
        self._apply_setting("read_interval", milliseconds)

    def get_read_interval(self) -> None:
        self.write("#get_read_interval")

    # ------------------------------------------------------------------
    # Write parameters
    # ------------------------------------------------------------------
    def set_write_retry(self, retries: int) -> None:
        """Write attempts done by the reader module (0-7)."""
        self._apply_setting("write_retry", retries)

    def set_write_power(self, power: int | str) -> None:
        """Dedicated write power in dBm or ``"auto"`` (use the read power)."""
        self._apply_setting("write_power", power)

    def set_ant_check(self, enabled: bool) -> None:
        """Enable the connected antenna check."""
        self._apply_setting("ant_check", enabled)

    def set_write_prefix(self, prefix: str) -> None:
        """Target prefix used by the TID based rewrite flow (hex, empty disables)."""
        self._apply_setting("write_prefix", prefix)

    def get_write_prefix(self) -> None:
        self.write("#get_write_prefix")

    # ------------------------------------------------------------------
    # Reader information
    # ------------------------------------------------------------------
    def get_reader_config(self) -> None:
        """Request every read/RF/write parameter (one answer line per parameter)."""
        self.write("#get_reader_config")

    def get_reader_module_info(self) -> None:
        """Request reader module info (firmware, type, frequency, power, antennas)."""
        self.write("#get_reader_info")

    def get_temperature(self) -> None:
        """Request the reader module temperature. Answer: ``#TEMPERATURA:[value]``."""
        self.write("#get_temp")

    def get_config(self) -> None:
        """Dump every configurable variable (no passwords). Answer ends with ``#CFG:END``."""
        self.write("#get_config")

    def measure_return_loss(self, antenna: int, frequency_khz: int | None = None) -> None:
        """Measure the return loss of an antenna (default frequency 915000 kHz).

        Answer: ``#RETURN_LOSS:[antenna]:[dB]``.
        """
        antenna = validate_int(antenna, "antenna", 1, MAX_ANTENNAS)
        if frequency_khz is None:
            self.write(f"#measure_rl:{antenna}")
        else:
            frequency_khz = validate_int(frequency_khz, "frequency_khz", 1)
            self.write(f"#measure_rl:{antenna},{frequency_khz}")

    # ------------------------------------------------------------------
    # Indicators and output modes
    # ------------------------------------------------------------------
    def set_buzzer(self, enabled: bool) -> None:
        self.buzzer = on_off(enabled, "buzzer") == "on"
        self.write(f"#buzzer:{'on' if self.buzzer else 'off'}")

    def set_buzzer_pwm(self, enabled: bool) -> None:
        """Passive buzzer (PWM tone) when enabled, active buzzer (DC level) otherwise."""
        self._apply_setting("buzzer_pwm", enabled)

    def set_buzzer_frequency(self, frequency_hz: int) -> None:
        """Tone frequency (100-10000 Hz) used when ``buzzer_pwm`` is enabled."""
        self._apply_setting("buzzer_freq", frequency_hz)

    def get_buzzer_frequency(self) -> None:
        self.write("#get_buzzer_freq")

    def set_indicator_time(self, milliseconds: int) -> None:
        """Buzzer/LED duration when a tag is read."""
        self._apply_setting("indicator_time", milliseconds)

    def get_indicator_time(self) -> None:
        self.write("#get_indicator_time")

    def set_keyboard(self, enabled: bool) -> None:
        """Send tags as HID keyboard input."""
        self.keyboard = on_off(enabled, "keyboard") == "on"
        self.write(f"#keyboard:{'on' if self.keyboard else 'off'}")

    def set_read_mode(self, mode: str) -> None:
        """Output mode: ``hid`` (keyboard) or ``normal`` (USB CDC)."""
        key = validate_choice(mode, "mode", tuple(READ_MODES))
        self.write(f"readmode {READ_MODES[key]}")

    def set_decode_gtin(self, enabled: bool) -> None:
        """Convert EPC to GTIN."""
        self.decode_gtin = on_off(enabled, "decode_gtin") == "on"
        self.write(f"#decode_gtin:{'on' if self.decode_gtin else 'off'}")

    def set_always_send(self, enabled: bool) -> None:
        """Send tags continuously (not only when they are new)."""
        self.always_send = on_off(enabled, "always_send") == "on"
        self.write(f"#always_send:{'on' if self.always_send else 'off'}")

    def set_simple_send(self, enabled: bool) -> None:
        """Simplified tag output (EPC only, cut by ``simple_send_format``)."""
        self.simple_send = on_off(enabled, "simple_send") == "on"
        self.write(f"#simple_send:{'on' if self.simple_send else 'off'}")

    def set_simple_send_format(self, value: str | tuple[int, int]) -> None:
        """EPC cut for simple send: ``(start, end)`` (end exclusive), ``"rchlo"`` or ``"renner"``."""
        self._apply_setting("simple_send_format", value)

    def get_simple_send_format(self) -> None:
        self.write("#get_simple_send_format")

    # ------------------------------------------------------------------
    # Reading triggers
    # ------------------------------------------------------------------
    def set_gpi_start(self, enabled: bool) -> None:
        """GPI inputs control the reading (``True``) or are only reported (``False``)."""
        self.gpi_start = on_off(enabled, "gpi_start") == "on"
        self.is_gpi_trigger_on = self.gpi_start
        if self.gpi_start:
            self.start_reading = False
        self.write(f"#gpi_start:{'on' if self.gpi_start else 'off'}")

    def set_gpi_stop_delay(self, milliseconds: int) -> None:
        """Delay before stopping the reading when the GPI trigger is released."""
        self._apply_setting("gpi_stop_delay", milliseconds)

    def set_start_reading(self, enabled: bool) -> None:
        """Automatic reading (also turns the current reading on/off)."""
        self.start_reading = on_off(enabled, "start_reading") == "on"
        self.write(f"#start_reading:{'on' if self.start_reading else 'off'}")

    def set_init_read_tag(self, enabled: bool) -> None:
        """Enable automatic reading on boot (``initreadtag``)."""
        self.write(f"initreadtag:{on_off(enabled, 'init_read_tag')}")

    # ------------------------------------------------------------------
    # Prefix filter
    # ------------------------------------------------------------------
    def set_prefix(self, prefix: str) -> None:
        """Accept only tags whose EPC starts with this hex prefix (empty = all)."""
        self.prefix = _validate_optional_hex(prefix, "prefix")
        self.write(f"#prefix:{self.prefix}")

    def get_prefix(self) -> None:
        self.write("#get_prefix")

    # ------------------------------------------------------------------
    # Batch
    # ------------------------------------------------------------------
    def set_cmd(self, *commands: str) -> None:
        """Send several settings in one ``#set_cmd:`` line.

        Sub-commands are given without ``#``, e.g.
        ``set_cmd("session:1", "read_power:30", "buzzer:on")``.
        """
        if not commands:
            raise ValueError("set_cmd requires at least one sub-command")
        items = []
        for command in commands:
            item = validate_text(command, "command", allow_empty=False).strip()
            if "|" in item:
                raise ValueError("sub-commands must not contain '|'")
            name = item.split(":", 1)[0].strip().lower()
            if name not in SET_CMD_SUBCOMMANDS:
                raise ValueError(f"Unsupported set_cmd sub-command '{name}'. Supported: {SET_CMD_SUBCOMMANDS}")
            items.append(item)
        self.write("#set_cmd:" + "|".join(items))
