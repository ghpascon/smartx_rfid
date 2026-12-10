from smartx_rfid.schemas.tag import TagSchema
import logging
import re

from .protocol import convert_value, parse_bool, parse_key_values

# Responses that only carry a value for a setting: key -> (setting name, value kind)
SETTING_RESPONSES: dict[str, tuple[str, str]] = {
    "session": ("session", "int"),
    "gen2_session": ("session", "int"),
    "read_power": ("read_power", "int"),
    "ant_power": ("ant_power", "int"),
    "rf_mode": ("rf_mode", "int"),
    "rf_mode_reader": ("rf_mode_reader", "int"),
    "rf_modes": ("rf_modes", "int_list"),
    "read_tid": ("read_tid", "bool"),
    "q_value": ("q_value", "int"),
    "inv_target": ("inv_target", "str"),
    "scan_time": ("scan_time", "int"),
    "inv_mask": ("inv_mask", "str"),
    "write_retry": ("write_retry", "int"),
    "write_power": ("write_power", "int"),
    "ant_check": ("ant_check", "bool"),
    "read_interval": ("read_interval", "int"),
    "buzzer": ("buzzer", "bool"),
    "buzzer_pwm": ("buzzer_pwm", "bool"),
    "buzzer_freq": ("buzzer_freq", "int"),
    "decode_gtin": ("decode_gtin", "bool"),
    "keyboard": ("keyboard", "bool"),
    "always_send": ("always_send", "bool"),
    "simple_send": ("simple_send", "bool"),
    "simple_send_format": ("simple_send_format", "str"),
    "gpi_start": ("gpi_start", "bool"),
    "gpi_stop_delay": ("gpi_stop_delay", "int"),
    "start_reading": ("start_reading", "bool"),
    "init_read_tag": ("init_read_tag", "bool"),
    "indicator_time": ("indicator_time", "int"),
    "prefix": ("prefix", "str"),
    "write_prefix": ("write_prefix", "str"),
    "read_mode": ("read_mode", "str"),
    "serial": ("serial", "str"),
    "hotspot": ("hotspot", "bool"),
    "hotspot_name": ("hotspot_name", "str"),
    "dhcp": ("dhcp", "bool"),
    "static_ip": ("static_ip", "str"),
    "gateway_ip": ("gateway_ip", "str"),
    "subnet_mask": ("subnet_mask", "str"),
    "wifi_ssid": ("wifi_ssid", "str"),
    "webhook": ("webhook", "bool"),
    "webhook_url": ("webhook_url", "str"),
    "webhook_interval": ("webhook_interval", "int"),
    "protected_inventory": ("protected_inventory", "str"),
}

# Fields of ``#get_info`` (``#NAME`` is handled separately because it is the serial number).
INFO_RESPONSES = ("bt_mac", "eth_mac", "ip", "version", "power")

# Tag operation results (header of the answer, lower-case)
TAG_OPERATION_RESPONSES = ("read_data", "tag_write", "erase", "lock", "kill", "tag_protected", "write_lock")

# Responses that echo secrets and must not be forwarded as-is
SECRET_RESPONSES = ("wifi_password", "protected_inventory_password")

READER_ERROR_FIELDS = ("command", "status", "name", "tag_code", "tag_error")


class OnReceive:
    """Handle incoming data from X714 reader."""

    def on_receive(self, data, verbose: bool = False):
        """Process data received from reader.

        Args:
            data: Raw data from reader
            verbose: Show received data in logs
        """
        if not isinstance(data, str):
            data = data.decode(errors="ignore")

        # Quebra o payload em comandos por CR/LF e processa cada segmento.
        # Além disso, se '#' aparecer no meio do segmento, transforma cada
        # ocorrência em um novo comando (preservando o '#').
        chunks = re.split(r"[\r\n]+", data)
        for chunk in chunks:
            if not chunk:
                continue
            parts = re.split(r"(?=#)", chunk)
            for part in parts:
                cmd = part.strip()
                if not cmd:
                    continue
                self._process_single_command(cmd, verbose)

    def on_start(self):
        """Called when reader starts reading tags."""
        self.is_reading = True
        self.clear_tags()

    def on_stop(self):
        """Called when reader stops reading tags."""
        self.is_reading = False

    def on_tag(self, tag: dict):
        """Process detected RFID tag data.

        Args:
            tag: Tag information dictionary
        """
        try:
            tag_data = TagSchema(**tag)
            tag = tag_data.model_dump()
            self.emit_event("tag", tag)
        except Exception as e:
            logging.error(f"{self.name} - Invalid tag data: {e}")

    def _process_single_command(self, data: str, verbose: bool = False):
        """Processa um único comando (sem CR/LF dentro).

        Faz correspondência case-insensitive nos prefixes, preservando
        o payload depois de ':' (por exemplo serial numbers).
        """
        raw = data
        lower = raw.lower()

        if raw == "" or lower == "#pong":
            return

        if verbose:
            try:
                self.emit_event("receive", self._mask_secrets(raw))
            except Exception:
                pass

        if lower.startswith("#read:"):
            after = raw.split(":", 1)[1].strip().lower()
            if after.endswith("on"):
                self.on_start()
            else:
                self.on_stop()

        elif lower.startswith("#t+@"):
            tag = raw[4:]
            current_tag = self._parse_tag_parts(tag.split("|"))
            self.on_tag(current_tag)

        elif lower == "#tags_cleared":
            try:
                self.emit_event("tags_cleared", True)
            except Exception:
                pass

        elif lower == "#setup_done":
            try:
                self.is_connected = True
                self.emit_event("setup_done", True)
                self.write("#get_state")
            except Exception:
                pass

        elif lower.startswith("#name:"):
            _, serial = raw.split(":", 1)
            self.serial_number = serial.strip()
            try:
                self.emit_event("serial_number", self.serial_number)
                self._update_reader_info("name", self.serial_number)
            except Exception:
                pass

        elif lower == "#reading":
            self.is_reading = True

        elif lower == "#idle":
            self.is_reading = False

        else:
            try:
                self._parse_response(raw)
            except Exception as e:
                logging.warning(f"{self.name} - Could not parse '{self._mask_secrets(raw)}': {e}")
            try:
                self.emit_event("receive", self._mask_secrets(raw))
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Parsing helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _mask_secrets(raw: str) -> str:
        """Hide the value of responses that echo passwords."""
        key = raw.lstrip("#").partition(":")[0].strip().lower()
        if key in SECRET_RESPONSES:
            return f"#{key.upper()}:***"
        return raw

    @staticmethod
    def _parse_tag_parts(parts: list[str]) -> dict:
        """Convert ``EPC|TID|ANT|RSSI[|PROTECTED]`` fields into a tag dict."""
        epc = parts[0].lower() if len(parts) > 0 and parts[0] != "" else None
        tid = parts[1].lower() if len(parts) > 1 and parts[1] != "" else None
        ant = parts[2] if len(parts) > 2 and parts[2] != "" else 0
        rssi = parts[3] if len(parts) > 3 and parts[3] != "" else 0
        protected = parts[4] if len(parts) > 4 else None
        try:
            ant_i = int(ant)
        except Exception:
            ant_i = 0
        try:
            rssi_i = int(rssi) * (-1)
        except Exception:
            rssi_i = 0
        return {"epc": epc, "tid": tid, "ant": int(ant_i), "rssi": int(rssi_i), "protected": protected}

    def _parse_response(self, raw: str) -> None:
        """Publish structured events for the known (non tag-stream) responses.

        Events:
            ``reader_info`` (dict), ``setting`` ({name, value}), ``tags_list``,
            ``tag_operation`` ({operation, success, error, data}), ``tag_info`` (dict),
            ``reader_error`` (dict), ``gpi`` ({pin, state}), ``antenna_error``,
            ``temperature``, ``return_loss`` ({antenna, value}), ``config`` (dict),
            ``rf_modes_info`` (dict), ``reader_module_info`` (dict), ``inventory_config`` (dict).
        """
        if not raw.startswith("#"):
            return
        key, _, payload = raw[1:].partition(":")
        key = key.strip().lower()
        payload = payload.strip()

        if key in SETTING_RESPONSES:
            name, kind = SETTING_RESPONSES[key]
            self.emit_event("setting", {"name": name, "value": convert_value(payload, kind)})
        if key in INFO_RESPONSES:
            self._update_reader_info(key, payload)
        elif key in TAG_OPERATION_RESPONSES:
            self._parse_tag_operation(key, payload)
        elif key == "tags":
            self._parse_tags_list(payload)
        elif key == "tag_info":
            self.emit_event("tag_info", parse_key_values(payload))
        elif key == "reader_error":
            values = payload.split(":")
            data = {field: values[i] if i < len(values) else None for i, field in enumerate(READER_ERROR_FIELDS)}
            self.emit_event("reader_error", data)
        elif re.fullmatch(r"in_\d+", key):
            self.emit_event("gpi", {"pin": int(key[3:]), "state": bool(parse_bool(payload))})
        elif key == "ant_error":
            self.emit_event("antenna_error", payload)
        elif key == "temperatura":
            self.emit_event("temperature", convert_value(payload, "float"))
        elif key == "return_loss":
            antenna, _, value = payload.partition(":")
            self.emit_event(
                "return_loss", {"antenna": convert_value(antenna, "int"), "value": convert_value(value, "float")}
            )
        elif key == "cfg":
            self._collect_block("_cfg_buffer", "config", payload)
        elif key == "rf_mode_info":
            self._collect_block("_rf_modes_info_buffer", "rf_modes_info", payload)
        elif key == "reader_info":
            self.emit_event("reader_module_info", parse_key_values(payload))
        elif key == "inventory_config":
            self.emit_event("inventory_config", parse_key_values(payload))

    def _update_reader_info(self, key: str, value: str) -> None:
        """Accumulate the ``#get_info`` answer and publish it when something changed."""
        info = getattr(self, "reader_info", None)
        if info is None:
            info = self.reader_info = {}
        if info.get(key) != value:
            info[key] = value
            self.emit_event("reader_info", dict(info))

    def _collect_block(self, buffer_name: str, event: str, payload: str) -> None:
        """Collect ``key=value`` lines until ``END`` and publish the dict as *event*."""
        if payload.upper() == "END":
            self.emit_event(event, getattr(self, buffer_name, {}))
            setattr(self, buffer_name, {})
            return
        buffer = getattr(self, buffer_name, None)
        if buffer is None:
            buffer = {}
            setattr(self, buffer_name, buffer)
        name, sep, value = payload.partition("=")
        if sep:
            buffer[name.strip()] = value.strip()

    def _parse_tags_list(self, payload: str) -> None:
        """Parse ``#tags:@EPC1@EPC2`` or ``#tags:@EPC|TID|ANT|RSSI@...``."""
        items = [item for item in payload.split("@") if item]
        if any("|" in item for item in items):
            tags = [self._parse_tag_parts(item.split("|")) for item in items]
        else:
            tags = [item.lower() for item in items]
        self.emit_event("tags_list", tags)

    def _parse_tag_operation(self, operation: str, payload: str) -> None:
        """Parse ``OK``/``ERROR[:reason]`` answers of tag operations."""
        status, _, rest = payload.partition(":")
        success = status.strip().upper() == "OK"
        data = None
        error = None
        if success and operation == "read_data":
            memory, address, content = (rest.split(";") + [None, None, None])[:3]
            data = {"memory": memory, "address": convert_value(address or "", "int"), "data": content}
        elif not success:
            error = rest.strip() or None
        self.emit_event("tag_operation", {"operation": operation, "success": success, "error": error, "data": data})
