"""Inventory configuration for the R700 (Impinj Reader REST API, ``InventoryRequest``).

Contains the constants taken from ``openapi.json``, the validators/normalisers, the
``build_reading_config`` factory used by the constructor and the ``ReaderSettings`` mixin
that changes the inventory settings at runtime.
"""

import copy
import logging
import re
from typing import Any, Callable

from .reader_config_example import R700_IOT_config_example, ant_config_example

# ---------------------------------------------------------------------------
# Constants (openapi.json)
# ---------------------------------------------------------------------------
RF_MODES = (
    0, 1, 2, 3, 4, 1002, 1003, 1004, 1006, 100, 120, 121, 122, 140, 141, 142,
    180, 181, 184, 185, 1110, 1111, 1112, 5120, 5140, 5142,
)  # fmt: skip
SEARCH_MODES = (
    "single-target",
    "dual-target",
    "single-target-with-tagfocus",
    "single-target-b-to-a",
    "dual-target-with-b-to-a-select",
)
FILTER_LINKS = ("union", "intersection")
FILTER_VERIFICATIONS = ("disabled", "active", "passive")
FILTER_ACTIONS = ("include", "exclude")
FILTER_BANKS = ("epc", "tid", "user")
MEMORY_BANKS = ("epc", "tid", "user", "reserved")
TAG_IDENTIFIERS = ("epc", "tid")
ANTENNA_IDENTIFIERS = ("antennaPort", "antennaName")
GPI_TRANSITIONS = ("high-to-low", "low-to-high")

EVENT_FIELDS = (
    "antennaPort",
    "crHandleHex",
    "epc",
    "epcHex",
    "frequency",
    "lastSeenTime",
    "pc",
    "peakRssiCdbm",
    "phaseAngle",
    "tid",
    "tidHex",
    "transmitPowerCdbm",
    "xpcHex",
)
# Fields that ``on_tag`` needs to build the ``tag`` event; they can not be disabled.
REQUIRED_EVENT_FIELDS = ("epcHex", "antennaPort", "peakRssiCdbm")

MIN_ANTENNA_PORT = 1
MAX_ANTENNA_PORT = 4
MIN_POWER_CDBM = 1000
MAX_POWER_CDBM = 3300
POWER_STEP_CDBM = 25
MIN_RSSI_DBM = -80
MAX_RSSI_DBM = -30
MAX_FILTERS = 2
MAX_TAG_MEMORY_READS = 4
MAX_WORD_COUNT = 60

_HEX_RE = re.compile(r"^[0-9A-Fa-f]+$")
_NAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,64}$")


# ---------------------------------------------------------------------------
# Validators (raise ValueError)
# ---------------------------------------------------------------------------
def _int(value: Any, field: str, minimum: int | None = None, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer, got {value!r}")
    if minimum is not None and value < minimum:
        raise ValueError(f"{field} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{field} must be <= {maximum}, got {value}")
    return value


def _choice(value: Any, field: str, choices: tuple) -> Any:
    if value not in choices:
        raise ValueError(f"{field} must be one of {choices}, got {value!r}")
    return value


def _hex(value: Any, field: str, length: int | None = None, max_length: int | None = None) -> str:
    if not isinstance(value, str) or not _HEX_RE.match(value):
        raise ValueError(f"{field} must contain only hexadecimal characters, got {value!r}")
    if length is not None and len(value) != length:
        raise ValueError(f"{field} must have exactly {length} hex characters, got {len(value)}")
    if max_length is not None and len(value) > max_length:
        raise ValueError(f"{field} must have at most {max_length} hex characters, got {len(value)}")
    return value.upper()


def validate_antenna_port(value: Any) -> int:
    return _int(value, "antenna", MIN_ANTENNA_PORT, MAX_ANTENNA_PORT)


def validate_session(value: Any) -> int:
    return _int(value, "session", 0, 3)


def validate_rf_mode(value: Any) -> int:
    return _choice(_int(value, "rf_mode"), "rf_mode", RF_MODES)


def validate_search_mode(value: Any) -> str:
    return _choice(value, "search_mode", SEARCH_MODES)


def validate_rssi(value: Any) -> int:
    """Receive sensitivity in dBm (``-80`` to ``-30``)."""
    return _int(value, "rssi", MIN_RSSI_DBM, MAX_RSSI_DBM)


def validate_power_cdbm(value: Any) -> int:
    """Transmit power. Values below 1000 are dBm (``30`` -> ``3000`` cdBm), others are cdBm.

    The result is rounded to the 25 cdBm step accepted by the reader.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"power must be a number, got {value!r}")
    cdbm = value * 100 if value < MIN_POWER_CDBM else value
    cdbm = int(round(cdbm / POWER_STEP_CDBM) * POWER_STEP_CDBM)
    if not MIN_POWER_CDBM <= cdbm <= MAX_POWER_CDBM:
        raise ValueError(
            f"power must be between {MIN_POWER_CDBM / 100:g} and {MAX_POWER_CDBM / 100:g} dBm, got {value}"
        )
    return cdbm


def validate_estimated_tag_population(value: Any) -> int:
    return _int(value, "estimated_tag_population", 1, 32768)


def validate_password_hex(value: Any, field: str = "password") -> str:
    return _hex(value, field, length=8)


def validate_antenna_name(value: Any) -> str:
    if not isinstance(value, str) or not _NAME_RE.match(value):
        raise ValueError(f"antenna name must match [a-zA-Z0-9_.-] (max 64 chars), got {value!r}")
    return value


def _pick(data: dict, *names: str, default: Any = None) -> Any:
    """Return the first present key (accepts snake_case and API camelCase names)."""
    for name in names:
        if name in data:
            return data[name]
    return default


def validate_filter(value: Any) -> dict:
    """Normalise a tag filter (``TagFilter``).

    Accepts ``memory``/``tagMemoryBank`` (``epc``, ``tid`` or ``user``), ``bit_offset``/``bitOffset``,
    ``mask``, ``mask_length``/``maskLength`` and ``action`` (``include`` by default).
    """
    if not isinstance(value, dict):
        raise ValueError(f"filter must be a dict, got {value!r}")
    bank = _choice(_pick(value, "memory", "tagMemoryBank", default="epc"), "filter memory", FILTER_BANKS)
    offset = _int(_pick(value, "bit_offset", "bitOffset", default=32 if bank == "epc" else 0), "bit_offset", 0, 8192)
    mask = _hex(_pick(value, "mask"), "mask", max_length=64)
    result = {
        "action": _choice(_pick(value, "action", default="include"), "filter action", FILTER_ACTIONS),
        "tagMemoryBank": bank,
        "bitOffset": offset,
        "mask": mask,
    }
    length = _pick(value, "mask_length", "maskLength")
    if length is not None:
        result["maskLength"] = _int(length, "mask_length", 1, 255)
    elif len(mask) * 4 > 255:
        raise ValueError("mask_length is required for masks with more than 63 hex characters")
    else:
        result["maskLength"] = len(mask) * 4
    return result


def validate_tag_memory_read(value: Any) -> dict:
    """Normalise a ``TagMemoryRead`` (``memory``, ``word_offset``, ``word_count``)."""
    if not isinstance(value, dict):
        raise ValueError(f"tag memory read must be a dict, got {value!r}")
    return {
        "memoryBank": _choice(_pick(value, "memory", "memoryBank"), "memory", MEMORY_BANKS),
        "wordOffset": _int(_pick(value, "word_offset", "wordOffset", default=0), "word_offset", 0, 65535),
        "wordCount": _int(_pick(value, "word_count", "wordCount"), "word_count", 1, MAX_WORD_COUNT),
    }


def validate_power_sweeping(value: Any, power_cdbm: int) -> dict:
    """Normalise ``TransmitPowerSweepConfiguration`` (``minimum_power`` and ``step_size``)."""
    if not isinstance(value, dict):
        raise ValueError(f"power_sweeping must be a dict, got {value!r}")
    minimum = validate_power_cdbm(_pick(value, "minimum_power", "minimumPowerCdbm"))
    step = _int(_pick(value, "step_size", "stepSizeCdb"), "step_size", 25, 600)
    if step % POWER_STEP_CDBM:
        raise ValueError(f"step_size must be a multiple of {POWER_STEP_CDBM}, got {step}")
    if minimum > power_cdbm - step:
        raise ValueError("minimum_power must be <= read power minus step_size")
    return {"minimumPowerCdbm": minimum, "stepSizeCdb": step}


def _valid_or(default: Any, validator: Callable[[Any], Any], value: Any, label: str) -> Any:
    """Apply *validator*; on failure log a warning and return *default*."""
    try:
        return validator(value)
    except ValueError as exc:
        logging.warning(f"R700 - Invalid {label} ({exc}). Using {default!r}.")
        return default


def _valid_list(validator: Callable[[Any], dict], values: Any, label: str, maximum: int) -> list[dict]:
    if values is None:
        return []
    if isinstance(values, dict):
        values = [values]
    if not isinstance(values, (list, tuple)):
        logging.warning(f"R700 - Invalid {label}: expected a list. Ignored.")
        return []
    result = []
    for item in list(values)[:maximum]:
        try:
            result.append(validator(item))
        except ValueError as exc:
            logging.warning(f"R700 - Invalid {label} item ignored: {exc}")
    if len(values) > maximum:
        logging.warning(f"R700 - Only {maximum} {label} item(s) are supported; the others were ignored.")
    return result


# ---------------------------------------------------------------------------
# Config factory
# ---------------------------------------------------------------------------
def build_reading_config(
    *,
    active_ant: list[int] | None = None,
    session: int = 1,
    read_power: int | float = 3000,
    read_rssi: int = -80,
    search_mode: str = "single-target",
    rf_mode: int = 4,
    gpi_start: bool = False,
    gpi_pin: int = 1,
    protected_inventory_active: bool = False,
    protected_inventory_password: str = "12345678",
    estimated_tag_population: int = 16,
    fast_id: bool = True,
    filters: list[dict] | None = None,
    filter_link: str = "union",
    filter_verification: str = "passive",
    tag_memory_reads: list[dict] | None = None,
    tag_access_password: str | None = None,
    antenna_names: dict[int, str] | None = None,
    power_sweeping: dict | None = None,
    tag_population_estimation: bool | None = None,
    reporting_interval: int | None = None,
    tag_cache_size: int | None = None,
    tag_identifier: str | None = None,
    antenna_identifier: str | None = None,
    event_fields: dict[str, bool] | None = None,
    antenna_activation_event: bool | None = None,
) -> dict:
    """Build an ``InventoryRequest`` from simple parameters.

    Invalid values fall back to the default (a warning is logged), so a bad parameter never
    prevents the reader from starting.
    """
    config = copy.deepcopy(R700_IOT_config_example)

    # Triggers
    if gpi_start is True:
        pin = _valid_or(1, lambda v: _int(v, "gpi_pin", 1, 2), gpi_pin, "gpi_pin")
        config["startTriggers"] = [{"gpiTransitionEvent": {"gpi": pin, "transition": "high-to-low"}}]
        config["stopTriggers"] = [{"gpiTransitionEvent": {"gpi": pin, "transition": "low-to-high"}}]
    else:
        config.pop("startTriggers", None)
        config.pop("stopTriggers", None)

    if tag_population_estimation is not None:
        config["tagPopulationEstimationAlgorithm"] = "enabled" if tag_population_estimation else "disabled"

    # Common antenna values
    session = _valid_or(1, validate_session, session, "session")
    power = _valid_or(3000, validate_power_cdbm, read_power, "read_power")
    rssi = _valid_or(-80, validate_rssi, read_rssi, "read_rssi")
    search_mode = _valid_or("single-target", validate_search_mode, search_mode, "search_mode")
    rf_mode = _valid_or(4, validate_rf_mode, rf_mode, "rf_mode")
    population = _valid_or(16, validate_estimated_tag_population, estimated_tag_population, "estimated_tag_population")

    shared: dict[str, Any] = {}
    parsed_filters = _valid_list(validate_filter, filters, "filters", MAX_FILTERS)
    if parsed_filters:
        shared["filtering"] = {
            "filters": parsed_filters,
            "filterLink": _valid_or(
                "union", lambda v: _choice(v, "filter_link", FILTER_LINKS), filter_link, "filter_link"
            ),
            "filterVerification": _valid_or(
                "passive",
                lambda v: _choice(v, "filter_verification", FILTER_VERIFICATIONS),
                filter_verification,
                "filter_verification",
            ),
        }
    reads = _valid_list(validate_tag_memory_read, tag_memory_reads, "tag_memory_reads", MAX_TAG_MEMORY_READS)
    if reads:
        shared["tagMemoryReads"] = reads
    if tag_access_password is not None:
        try:
            shared["tagAccessPasswordHex"] = validate_password_hex(tag_access_password, "tag_access_password")
        except ValueError as exc:
            logging.warning(f"R700 - Invalid tag_access_password ignored ({exc}).")
    if power_sweeping:
        try:
            shared["powerSweeping"] = validate_power_sweeping(power_sweeping, power)
        except ValueError as exc:
            logging.warning(f"R700 - Invalid power_sweeping ignored ({exc}).")

    names: dict[int, str] = {}
    if isinstance(antenna_names, dict):
        for port, name in antenna_names.items():
            try:
                names[validate_antenna_port(int(port))] = validate_antenna_name(name)
            except (ValueError, TypeError) as exc:
                logging.warning(f"R700 - Invalid antenna name ignored: {exc}")

    # Antennas
    ports: list[int] = []
    for ant in active_ant if isinstance(active_ant, list) else [1]:
        try:
            port = validate_antenna_port(ant)
        except ValueError as exc:
            logging.warning(f"R700 - Antenna ignored: {exc}")
            continue
        if port not in ports:
            ports.append(port)
    if not ports:
        ports = [1]

    config["antennaConfigs"] = []
    for port in ports:
        ant_cfg = copy.deepcopy(ant_config_example)
        ant_cfg.update(
            {
                "antennaPort": port,
                "estimatedTagPopulation": population,
                "fastId": "enabled" if fast_id else "disabled",
                "inventorySession": session,
                "receiveSensitivityDbm": rssi,
                "transmitPowerCdbm": power,
                "protectedModePinHex": protected_inventory_password,
                "inventorySearchMode": search_mode,
                "rfMode": rf_mode,
            }
        )
        if not protected_inventory_active:
            ant_cfg.pop("protectedModePinHex")
        if port in names:
            ant_cfg["antennaName"] = names[port]
        ant_cfg.update(copy.deepcopy(shared))
        config["antennaConfigs"].append(ant_cfg)

    # Event configuration
    _apply_event_config(
        config,
        reporting_interval=reporting_interval,
        tag_cache_size=tag_cache_size,
        tag_identifier=tag_identifier,
        antenna_identifier=antenna_identifier,
        event_fields=event_fields,
        antenna_activation_event=antenna_activation_event,
        has_names=bool(names),
    )
    return config


def _apply_event_config(
    config: dict,
    *,
    reporting_interval: int | None,
    tag_cache_size: int | None,
    tag_identifier: str | None,
    antenna_identifier: str | None,
    event_fields: dict[str, bool] | None,
    antenna_activation_event: bool | None,
    has_names: bool = False,
) -> None:
    event_config = config.setdefault("eventConfig", {})
    tag_inventory = event_config.setdefault("tagInventory", {})
    reporting = tag_inventory.setdefault("tagReporting", {})

    if reporting_interval is not None:
        reporting["reportingIntervalSeconds"] = _valid_or(
            reporting.get("reportingIntervalSeconds", 1),
            lambda v: _int(v, "reporting_interval", 0, 600),
            reporting_interval,
            "reporting_interval",
        )
    if tag_cache_size is not None:
        reporting["tagCacheSize"] = _valid_or(
            reporting.get("tagCacheSize", 2048),
            lambda v: _int(v, "tag_cache_size", 1024, 8192),
            tag_cache_size,
            "tag_cache_size",
        )
    if tag_identifier is not None:
        reporting["tagIdentifier"] = _valid_or(
            "epc", lambda v: _choice(v, "tag_identifier", TAG_IDENTIFIERS), tag_identifier, "tag_identifier"
        )
    if antenna_identifier is not None:
        reporting["antennaIdentifier"] = _valid_or(
            "antennaPort",
            lambda v: _choice(v, "antenna_identifier", ANTENNA_IDENTIFIERS),
            antenna_identifier,
            "antenna_identifier",
        )

    if isinstance(event_fields, dict):
        for field, enabled in event_fields.items():
            if field not in EVENT_FIELDS:
                logging.warning(f"R700 - Unknown event field {field!r} ignored. Valid: {EVENT_FIELDS}")
                continue
            if field in REQUIRED_EVENT_FIELDS and not enabled:
                logging.warning(f"R700 - Event field {field!r} is required and stays enabled.")
                continue
            tag_inventory[field] = "enabled" if enabled else "disabled"

    if antenna_activation_event is not None:
        event_config["antennaActivationEventDelivery"] = "enabled" if antenna_activation_event else "disabled"


# ---------------------------------------------------------------------------
# Runtime settings
# ---------------------------------------------------------------------------
class ReaderSettings:
    """Change the running inventory configuration (``self.reading_config``).

    Every setter validates its arguments (``ValueError``), updates all antennas and, when
    ``restart`` is true and the inventory is running (or armed by GPI), restarts it so the
    reader applies the new ``InventoryRequest``. They return ``True`` when the setting was
    applied (and the inventory restarted, if needed) and ``False`` when the restart failed.
    """

    # -- helpers -------------------------------------------------------
    def get_reading_config(self) -> dict:
        """Return a copy of the current ``InventoryRequest``."""
        return copy.deepcopy(self.reading_config)

    def _ant_configs(self) -> list[dict]:
        antennas = self.reading_config.setdefault("antennaConfigs", [])
        if not antennas:
            antennas.append(copy.deepcopy(ant_config_example))
        return antennas

    def _find_antenna(self, antenna: int) -> dict | None:
        return next((a for a in self._ant_configs() if a.get("antennaPort") == antenna), None)

    async def _restart_inventory(self) -> bool:
        """Re-apply the reading config when an inventory is running or armed."""
        if not self.is_connected or not (self.is_reading or self.is_gpi_trigger_on):
            return True
        async with self._command_lock:
            session = self._session
            if session is None or session.is_closed:
                logging.warning(f"{self.name} - Cannot restart inventory: session is closed")
                return False
            if not await self._stop_inventory(session):
                return False
            return await self._start_inventory(session)

    async def _apply_setting(self, restart: bool) -> bool:
        return await self._restart_inventory() if restart else True

    def _set_on_antennas(self, key: str, value: Any, antenna: int | None = None) -> None:
        targets = self._ant_configs()
        if antenna is not None:
            target = self._find_antenna(antenna)
            if target is None:
                raise ValueError(f"antenna {antenna} is not active")
            targets = [target]
        for ant in targets:
            ant[key] = value

    # -- general settings ----------------------------------------------
    async def set_reading_config(self, config: dict, restart: bool = True) -> bool:
        """Replace the whole ``InventoryRequest``."""
        if not isinstance(config, dict) or not config.get("antennaConfigs"):
            raise ValueError("config must be an InventoryRequest dict with at least one antenna")
        self.reading_config = copy.deepcopy(config)
        self.is_gpi_trigger_on = "startTriggers" in config or "stopTriggers" in config
        return await self._apply_setting(restart)

    async def set_read_power(self, power: int | float, antenna: int | None = None, restart: bool = True) -> bool:
        """Set the transmit power in dBm (``10``-``33``; values >= 1000 are read as cdBm)."""
        cdbm = validate_power_cdbm(power)
        if antenna is not None:
            antenna = validate_antenna_port(antenna)
        self._set_on_antennas("transmitPowerCdbm", cdbm, antenna)
        return await self._apply_setting(restart)

    async def set_session(self, session: int, restart: bool = True) -> bool:
        """Set the Gen2 inventory session (0-3)."""
        self._set_on_antennas("inventorySession", validate_session(session))
        return await self._apply_setting(restart)

    async def set_rf_mode(self, rf_mode: int, restart: bool = True) -> bool:
        """Set the RF mode (see ``RF_MODES``)."""
        self._set_on_antennas("rfMode", validate_rf_mode(rf_mode))
        return await self._apply_setting(restart)

    async def set_search_mode(self, search_mode: str, restart: bool = True) -> bool:
        """Set the inventory search mode (see ``SEARCH_MODES``)."""
        self._set_on_antennas("inventorySearchMode", validate_search_mode(search_mode))
        return await self._apply_setting(restart)

    async def set_receive_sensitivity(self, rssi: int, antenna: int | None = None, restart: bool = True) -> bool:
        """Set the minimum RSSI (dBm, ``-80`` to ``-30``) of the reported tags."""
        if antenna is not None:
            antenna = validate_antenna_port(antenna)
        self._set_on_antennas("receiveSensitivityDbm", validate_rssi(rssi), antenna)
        return await self._apply_setting(restart)

    async def set_estimated_tag_population(self, population: int, restart: bool = True) -> bool:
        """Set the estimated number of tags in the field of view (1-32768)."""
        self._set_on_antennas("estimatedTagPopulation", validate_estimated_tag_population(population))
        return await self._apply_setting(restart)

    async def set_fast_id(self, enabled: bool, restart: bool = True) -> bool:
        """Enable/disable Impinj FastID (TID returned with the EPC)."""
        self._set_on_antennas("fastId", "enabled" if enabled else "disabled")
        return await self._apply_setting(restart)

    async def set_tag_population_estimation(self, enabled: bool, restart: bool = True) -> bool:
        """Enable/disable the dynamic tag population estimation algorithm."""
        self.reading_config["tagPopulationEstimationAlgorithm"] = "enabled" if enabled else "disabled"
        return await self._apply_setting(restart)

    async def set_antenna(
        self,
        antenna: int,
        active: bool = True,
        power: int | float | None = None,
        rssi: int | None = None,
        restart: bool = True,
    ) -> bool:
        """Activate/deactivate an antenna and optionally set its power (dBm) and RSSI.

        A new antenna copies the settings of the first active one. At least one antenna must stay active.
        """
        antenna = validate_antenna_port(antenna)
        cdbm = validate_power_cdbm(power) if power is not None else None
        rssi = validate_rssi(rssi) if rssi is not None else None
        antennas = self._ant_configs()
        current = self._find_antenna(antenna)

        if not active:
            if current is None:
                return True
            if len(antennas) == 1:
                raise ValueError("at least one antenna must stay active")
            antennas.remove(current)
        else:
            if current is None:
                current = copy.deepcopy(antennas[0])
                current["antennaPort"] = antenna
                current.pop("antennaName", None)
                antennas.append(current)
                antennas.sort(key=lambda a: a["antennaPort"])
            if cdbm is not None:
                current["transmitPowerCdbm"] = cdbm
            if rssi is not None:
                current["receiveSensitivityDbm"] = rssi
        return await self._apply_setting(restart)

    async def set_antenna_name(self, antenna: int, name: str | None, restart: bool = True) -> bool:
        """Set (or remove with ``None``) the name reported by an antenna."""
        antenna = validate_antenna_port(antenna)
        target = self._find_antenna(antenna)
        if target is None:
            raise ValueError(f"antenna {antenna} is not active")
        if name is None:
            target.pop("antennaName", None)
        else:
            target["antennaName"] = validate_antenna_name(name)
        return await self._apply_setting(restart)

    # -- filters / memory reads ----------------------------------------
    async def set_filters(
        self,
        filters: list[dict] | dict,
        filter_link: str = "union",
        filter_verification: str = "passive",
        restart: bool = True,
    ) -> bool:
        """Only inventory the tags matching *filters* (max 2, see ``validate_filter``)."""
        if isinstance(filters, dict):
            filters = [filters]
        if not isinstance(filters, (list, tuple)) or not 1 <= len(filters) <= MAX_FILTERS:
            raise ValueError(f"filters must have between 1 and {MAX_FILTERS} items")
        filtering = {
            "filters": [validate_filter(f) for f in filters],
            "filterLink": _choice(filter_link, "filter_link", FILTER_LINKS),
            "filterVerification": _choice(filter_verification, "filter_verification", FILTER_VERIFICATIONS),
        }
        self._set_on_antennas("filtering", filtering)
        return await self._apply_setting(restart)

    async def clear_filters(self, restart: bool = True) -> bool:
        """Remove the inventory filters."""
        for ant in self._ant_configs():
            ant.pop("filtering", None)
        return await self._apply_setting(restart)

    async def set_tag_memory_reads(self, reads: list[dict] | dict | None, restart: bool = True) -> bool:
        """Read extra memory with every tag (max 4). ``None`` removes it; results come in the ``tag_memory`` event."""
        if reads is None:
            for ant in self._ant_configs():
                ant.pop("tagMemoryReads", None)
            return await self._apply_setting(restart)
        if isinstance(reads, dict):
            reads = [reads]
        if not isinstance(reads, (list, tuple)) or not 1 <= len(reads) <= MAX_TAG_MEMORY_READS:
            raise ValueError(f"reads must have between 1 and {MAX_TAG_MEMORY_READS} items")
        self._set_on_antennas("tagMemoryReads", [validate_tag_memory_read(r) for r in reads])
        return await self._apply_setting(restart)

    async def set_tag_access_password(self, password: str | None, restart: bool = True) -> bool:
        """Access password used by the inventory access commands (``None`` removes it)."""
        if password is None:
            for ant in self._ant_configs():
                ant.pop("tagAccessPasswordHex", None)
        else:
            self._set_on_antennas("tagAccessPasswordHex", validate_password_hex(password, "password"))
        return await self._apply_setting(restart)

    async def set_power_sweeping(self, power_sweeping: dict | None, restart: bool = True) -> bool:
        """Enable power sweeping (``minimum_power`` dBm and ``step_size`` cdB); ``None`` disables it."""
        if power_sweeping is None:
            for ant in self._ant_configs():
                ant.pop("powerSweeping", None)
            return await self._apply_setting(restart)
        power = max(a["transmitPowerCdbm"] for a in self._ant_configs())
        self._set_on_antennas("powerSweeping", validate_power_sweeping(power_sweeping, power))
        return await self._apply_setting(restart)

    # -- events --------------------------------------------------------
    async def set_tag_reporting(
        self,
        reporting_interval: int | None = None,
        tag_cache_size: int | None = None,
        tag_identifier: str | None = None,
        antenna_identifier: str | None = None,
        restart: bool = True,
    ) -> bool:
        """Configure the duplicate tag suppression (``reportingIntervalSeconds`` 0-600, 0 = every read)."""
        candidate = copy.deepcopy(self.reading_config)
        reporting = (
            candidate.setdefault("eventConfig", {}).setdefault("tagInventory", {}).setdefault("tagReporting", {})
        )
        if reporting_interval is not None:
            reporting["reportingIntervalSeconds"] = _int(reporting_interval, "reporting_interval", 0, 600)
        if tag_cache_size is not None:
            reporting["tagCacheSize"] = _int(tag_cache_size, "tag_cache_size", 1024, 8192)
        if tag_identifier is not None:
            reporting["tagIdentifier"] = _choice(tag_identifier, "tag_identifier", TAG_IDENTIFIERS)
        if antenna_identifier is not None:
            reporting["antennaIdentifier"] = _choice(antenna_identifier, "antenna_identifier", ANTENNA_IDENTIFIERS)
        self.reading_config = candidate
        return await self._apply_setting(restart)

    async def set_event_fields(self, fields: dict[str, bool], restart: bool = True) -> bool:
        """Choose which fields the reader includes in each ``tagInventoryEvent`` (see ``EVENT_FIELDS``)."""
        if not isinstance(fields, dict) or not fields:
            raise ValueError("fields must be a non-empty dict of {field: bool}")
        invalid = [f for f in fields if f not in EVENT_FIELDS]
        if invalid:
            raise ValueError(f"unknown event field(s) {invalid}; valid: {EVENT_FIELDS}")
        locked = [f for f in REQUIRED_EVENT_FIELDS if f in fields and not fields[f]]
        if locked:
            raise ValueError(f"event field(s) {locked} are required and can not be disabled")
        tag_inventory = self.reading_config.setdefault("eventConfig", {}).setdefault("tagInventory", {})
        for field, enabled in fields.items():
            tag_inventory[field] = "enabled" if enabled else "disabled"
        return await self._apply_setting(restart)
