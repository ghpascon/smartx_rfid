"""REST API wrappers for the Impinj Reader API (``openapi.json``, v1.10).

Every wrapper raises ``ReaderApiError`` when the reader rejects the request or can not be
reached; ``GET`` wrappers return the parsed JSON and the others return ``True``.
``api_request`` can be used to call any endpoint that does not have a wrapper.
"""

import asyncio
import copy
import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx

OK_STATUS = range(200, 300)
RETRY_STATUS = (409, 429, 500, 502, 503, 504)
HTTP_METHODS = ("GET", "PUT", "POST", "DELETE")
POWER_SOURCES = ("auto", "poe", "poeplus")
AUTH_TYPES = ("none", "basic", "digest")
RFID_INTERFACES = ("llrp", "rest")
NETWORK_PROTOCOLS = ("ipv4", "ipv6")
ADDRESS_MODES = ("dynamic", "static")
CERTIFICATE_KINDS = ("ca", "cap", "tls")
_HOSTNAME_RE = re.compile(r"^([a-zA-Z0-9]|[a-zA-Z0-9][a-zA-Z0-9-]*[a-zA-Z0-9])$")
_PRESET_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,128}$")


class ReaderApiError(RuntimeError):
    """Error returned by the reader REST API (or transport failure)."""

    def __init__(self, message: str, status_code: int | None = None, body: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


def _choice(value: Any, field: str, choices: tuple) -> Any:
    if value not in choices:
        raise ValueError(f"{field} must be one of {choices}, got {value!r}")
    return value


def _error_message(response: httpx.Response, body: Any) -> str:
    detail = ""
    if isinstance(body, dict):
        detail = " - ".join(str(body[k]) for k in ("message", "detail", "invalidPropertyId") if body.get(k))
    elif isinstance(body, str):
        detail = body[:200]
    return f"HTTP {response.status_code}" + (f": {detail}" if detail else "")


class ReaderApi:
    """Generic request helper plus wrappers for the system, network, GPIO, preset and output endpoints."""

    # ------------------------------------------------------------------
    # Core request
    # ------------------------------------------------------------------
    async def api_request(
        self,
        method: str,
        path: str,
        payload: Any = None,
        params: dict | None = None,
        timeout: float = 5.0,
        retries: int = 1,
        retry_delay: float = 0.2,
        retry_backoff: float = 2.0,
        retry_on_status: tuple[int, ...] = RETRY_STATUS,
    ) -> Any:
        """Call ``{urlBase}/{path}`` and return the parsed JSON body (``None`` when empty).

        Any 2xx is success. Transient statuses (409/429/5xx) and transport errors are retried.

        Raises:
            ValueError: unsupported method
            ReaderApiError: the reader answered with an error status or could not be reached
        """
        method = str(method).upper()
        if method not in HTTP_METHODS:
            raise ValueError(f"method must be one of {HTTP_METHODS}, got {method!r}")
        url = path if path.startswith("http") else f"{self.urlBase}/{path.lstrip('/')}"

        session = self._session
        own_client = session is None or session.is_closed
        client = self._new_client(timeout) if own_client else session
        attempts = max(1, retries + 1)
        delay = max(0.0, retry_delay)
        try:
            for attempt in range(1, attempts + 1):
                try:
                    response = await client.request(method, url, json=payload, params=params, timeout=timeout)
                except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                    if attempt < attempts:
                        logging.warning(f"{self.name} - {method} {url} transport error ({attempt}/{attempts}): {exc}")
                        await asyncio.sleep(delay)
                        delay *= retry_backoff
                        continue
                    raise ReaderApiError(f"{method} {url} failed: {exc or type(exc).__name__}") from exc

                body = self._parse_body(response)
                if response.status_code in OK_STATUS:
                    return body

                if attempt < attempts and response.status_code in retry_on_status:
                    logging.warning(
                        f"{self.name} - {method} {url} status={response.status_code} ({attempt}/{attempts})"
                    )
                    await asyncio.sleep(delay)
                    delay *= retry_backoff
                    continue
                raise ReaderApiError(
                    f"{method} {url} failed - {_error_message(response, body)}", response.status_code, body
                )
        finally:
            if own_client:
                await client.aclose()
        raise ReaderApiError(f"{method} {url} failed")  # pragma: no cover

    @staticmethod
    def _parse_body(response: httpx.Response) -> Any:
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            return response.text

    async def _get(self, path: str, **kwargs) -> Any:
        return await self.api_request("GET", path, **kwargs)

    async def _send(self, method: str, path: str, payload: Any = None, **kwargs) -> bool:
        await self.api_request(method, path, payload, **kwargs)
        return True

    # ------------------------------------------------------------------
    # Status / system
    # ------------------------------------------------------------------
    async def get_status(self) -> dict:
        """``GET /status``: interface, status (running/armed/idle), time, serial number, active preset..."""
        return await self._get("status")

    async def get_system_info(self) -> dict:
        """``GET /system``: model, SKU, serial number, manufacturer, description."""
        return await self._get("system")

    async def get_firmware_info(self) -> dict:
        """``GET /system/image``: primary/secondary firmware, build date, scm revision."""
        return await self._get("system/image")

    async def get_info(self) -> dict:
        """Summary of the reader (serial, model, firmware, status, time). Emits ``reader_info``."""
        system, image, status = await asyncio.gather(
            self.get_system_info(), self.get_firmware_info(), self.get_status()
        )
        info = {
            "serial_number": system.get("serialNumber"),
            "model": system.get("productModel"),
            "manufacturer": system.get("manufacturer"),
            "description": system.get("productDescription"),
            "sku": system.get("productSku"),
            "firmware": image.get("primaryFirmware"),
            "status": status.get("status"),
            "interface": status.get("interface"),
            "time": status.get("time"),
            "ip": self.ip,
        }
        self.emit_event("reader_info", info)
        return info

    async def get_temperature(self) -> int:
        """``GET /system/temperature``: reader temperature in degrees Celsius. Emits ``temperature``."""
        data = await self._get("system/temperature")
        temperature = data.get("systemTemperature") if isinstance(data, dict) else None
        self.emit_event("temperature", temperature)
        return temperature

    async def get_utilization(self) -> dict:
        """``GET /system/utilization``: ``cpuUtilization`` and ``memoryUtilization`` (%)."""
        return await self._get("system/utilization")

    async def reboot(self) -> bool:
        """``POST /system/reboot``. The connection is lost and re-established by ``connect``."""
        logging.info(f"{self.name} - Rebooting reader")
        return await self._send("POST", "system/reboot")

    # -- time ----------------------------------------------------------
    async def get_time(self) -> dict:
        """``GET /system/time``: ``systemTime`` (UTC) and ``upTime`` (seconds)."""
        return await self._get("system/time")

    async def set_time(self, system_time: str | datetime) -> bool:
        """``PUT /system/time`` (only while NTP is disabled). Naive datetimes are taken as UTC."""
        if isinstance(system_time, datetime):
            if system_time.tzinfo is not None:
                system_time = system_time.astimezone(timezone.utc)
            system_time = system_time.strftime("%Y-%m-%dT%H:%M:%SZ")
        if not isinstance(system_time, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}[Zz]?", system_time
        ):
            raise ValueError(f"system_time must be 'YYYY-MM-DDTHH:MM:SSZ', got {system_time!r}")
        return await self._send("PUT", "system/time", {"systemTime": system_time})

    async def get_ntp_status(self) -> dict:
        """``GET /system/time/ntp``: ``status`` (disabled/synchronized/unsynchronized)."""
        return await self._get("system/time/ntp")

    async def set_ntp(self, active: bool) -> bool:
        """Enable/disable the NTP service."""
        return await self._send("PUT", "system/time/ntp", {"active": bool(active)})

    async def get_ntp_servers(self) -> list[dict]:
        return await self._get("system/time/ntp/servers")

    async def add_ntp_server(self, server: str) -> dict:
        """Add a static NTP server (hostname or IP; max 6)."""
        if not isinstance(server, str) or not 1 <= len(server) <= 253:
            raise ValueError("server must be a hostname or IP address")
        return await self.api_request("POST", "system/time/ntp/servers", {"server": server})

    async def remove_ntp_server(self, server_id: int) -> dict:
        if isinstance(server_id, bool) or not isinstance(server_id, int) or server_id < 0:
            raise ValueError("server_id must be an integer >= 0")
        return await self.api_request("DELETE", f"system/time/ntp/servers/{server_id}")

    # -- region / power ------------------------------------------------
    async def get_region(self) -> dict:
        """``GET /system/region``: ``operatingRegion`` and ``selectableRegions``."""
        return await self._get("system/region")

    async def set_region(self, region: str) -> bool:
        """Set the operating region (must match the country; a reboot may be required)."""
        if not isinstance(region, str) or not 1 <= len(region) <= 64:
            raise ValueError("region must be a non-empty string (max 64 chars)")
        return await self._send("PUT", "system/region", {"operatingRegion": region})

    async def get_power_source(self) -> dict:
        """``GET /system/power``: ``powerSource`` and ``allocatedPowerMilliwatts``."""
        return await self._get("system/power")

    async def set_power_source(self, power_source: str) -> bool:
        """Set the power source: ``auto``, ``poe`` or ``poeplus`` (reboot required)."""
        return await self._send(
            "PUT", "system/power", {"powerSource": _choice(power_source, "power_source", POWER_SOURCES)}
        )

    # -- hostname / services -------------------------------------------
    async def get_hostname(self) -> str:
        data = await self._get("system/hostname")
        return data.get("hostname") if isinstance(data, dict) else data

    async def set_hostname(self, hostname: str) -> bool:
        if not isinstance(hostname, str) or not 1 <= len(hostname) <= 63 or not _HOSTNAME_RE.match(hostname):
            raise ValueError(f"invalid hostname {hostname!r}")
        return await self._send("PUT", "system/hostname", {"hostname": hostname})

    async def get_http_config(self) -> dict:
        return await self._get("system/http")

    async def set_http(self, active: bool) -> bool:
        """Enable/disable the HTTP server (disabled by default for security)."""
        return await self._send("PUT", "system/http", {"active": bool(active)})

    async def get_https_config(self) -> dict:
        return await self._get("system/https")

    async def set_https(self, active: bool) -> bool:
        return await self._send("PUT", "system/https", {"active": bool(active)})

    async def get_mdns_config(self) -> dict:
        return await self._get("system/mdns")

    async def set_mdns(self, active: bool) -> bool:
        return await self._send("PUT", "system/mdns", {"active": bool(active)})

    async def get_usb_config(self) -> dict:
        return await self._get("system/usb")

    async def set_usb(self, active: bool) -> bool:
        """Enable/disable the USB hub ports and serial console."""
        return await self._send("PUT", "system/usb", {"active": bool(active)})

    # -- access --------------------------------------------------------
    async def get_authentication(self) -> dict:
        return await self._get("system/access/authentication")

    async def set_authentication(self, auth_type: str) -> bool:
        """Set the HTTP authentication: ``none``, ``basic`` or ``digest``."""
        return await self._send(
            "PUT", "system/access/authentication", {"authType": _choice(auth_type, "auth_type", AUTH_TYPES)}
        )

    async def get_users(self) -> list[dict]:
        return await self._get("system/access/users")

    async def set_user_password(self, user_id: int, current_password: str, new_password: str) -> bool:
        """Change a reader user password (the passwords are never logged)."""
        if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id < 0:
            raise ValueError("user_id must be an integer >= 0")
        for field, value in (("current_password", current_password), ("new_password", new_password)):
            if not isinstance(value, str) or not 1 <= len(value) <= 255:
                raise ValueError(f"{field} must have 1-255 characters")
        if not new_password.isascii():
            raise ValueError("new_password must contain only ASCII characters")
        return await self._send(
            "PUT",
            f"system/access/users/{user_id}/password",
            {"currentPassword": current_password, "newPassword": new_password},
            retries=0,
        )

    # -- network -------------------------------------------------------
    async def get_network_interfaces(self) -> list[dict]:
        return await self._get("system/network/interfaces")

    async def get_network_interface(self, interface_id: int = 0, pending: bool | None = None) -> dict | None:
        params = {"pending": str(bool(pending)).lower()} if pending is not None else None
        return await self._get(f"system/network/interfaces/{int(interface_id)}", params=params)

    async def enable_network_interface(self, interface_id: int, enabled: bool = True) -> bool:
        """Enable an interface (the other one is disabled after the next reboot)."""
        return await self._send("PUT", f"system/network/interfaces/{int(interface_id)}", {"enabled": bool(enabled)})

    async def get_ip_configuration(self, interface_id: int = 0, protocol: str = "ipv4") -> dict:
        _choice(protocol, "protocol", NETWORK_PROTOCOLS)
        return await self._get(f"system/network/interfaces/{int(interface_id)}/{protocol}/configuration")

    async def set_ip_configuration(
        self,
        interface_id: int = 0,
        protocol: str = "ipv4",
        address_mode: str = "dynamic",
        address: str | None = None,
        prefix: int | None = None,
        gateway: str | None = None,
    ) -> bool:
        """Set DHCP (``dynamic``) or a static address. A reboot is required to apply."""
        _choice(protocol, "protocol", NETWORK_PROTOCOLS)
        payload: dict[str, Any] = {"addressMode": _choice(address_mode, "address_mode", ADDRESS_MODES)}
        if address is not None:
            payload["staticAddress"] = str(address)
        if prefix is not None:
            if isinstance(prefix, bool) or not isinstance(prefix, int) or not 8 <= prefix <= 128:
                raise ValueError("prefix must be an integer between 8 and 128")
            payload["staticPrefix"] = prefix
        if gateway is not None:
            payload["staticGateway"] = str(gateway)
        return await self._send(
            "PUT", f"system/network/interfaces/{int(interface_id)}/{protocol}/configuration", payload, retries=0
        )

    async def get_dns_servers(self) -> dict:
        return await self._get("system/network/dns/servers")

    async def set_dns_servers(self, servers: list[str]) -> bool:
        if not isinstance(servers, (list, tuple)) or len(servers) > 12:
            raise ValueError("servers must be a list with at most 12 addresses")
        return await self._send("PUT", "system/network/dns/servers", {"staticDnsServers": [str(s) for s in servers]})

    async def get_wlan_access_points(self, interface_id: int) -> list[dict]:
        return await self._get(f"system/network/interfaces/{int(interface_id)}/wlan/access-points", timeout=15.0)

    # -- antenna hub ---------------------------------------------------
    async def get_antenna_hub(self) -> dict:
        return await self._get("system/antenna-hub")

    async def set_antenna_hub(self, enabled: bool) -> bool:
        """Enable/disable the antenna-hub feature (reboot required)."""
        return await self._send("POST", f"system/antenna-hub/{'enable' if enabled else 'disable'}")

    # -- licenses / certificates ---------------------------------------
    async def get_feature_licenses(self) -> Any:
        return await self._get("system/feature")

    async def get_certificates(self, kind: str = "tls") -> list[dict]:
        """List the installed certificates (``ca``, ``cap`` or ``tls``)."""
        return await self._get(f"system/certificates/{_choice(kind, 'kind', CERTIFICATE_KINDS)}/certs")

    # ------------------------------------------------------------------
    # RFID interface
    # ------------------------------------------------------------------
    async def get_rfid_interface(self) -> dict:
        return await self._get("system/rfid/interface")

    async def set_rfid_interface(self, interface: str) -> bool:
        """Select ``rest`` or ``llrp``. Changing to ``llrp`` stops the REST inventory (``connect`` restores ``rest``)."""
        return await self._send(
            "PUT", "system/rfid/interface", {"rfidInterface": _choice(interface, "interface", RFID_INTERFACES)}
        )

    async def get_llrp_status(self) -> dict:
        return await self._get("system/rfid/llrp")

    # ------------------------------------------------------------------
    # GPIO
    # ------------------------------------------------------------------
    async def get_gpis(self) -> dict:
        """``GET /device/gpis``: ``gpiConfigurations`` (with state) and ``gpiTransitionEvents``."""
        return await self._get("device/gpis")

    async def set_gpis(self, configurations: list[dict] | None = None, transition_events: bool | None = None) -> bool:
        """Configure the GPIs (``gpi`` 1-2, ``enabled``, ``debounce_ms``) and the ``gpi`` transition events."""
        payload: dict[str, Any] = {}
        if configurations is not None:
            items = []
            for cfg in configurations:
                if not isinstance(cfg, dict) or cfg.get("gpi") not in (1, 2):
                    raise ValueError("each GPI configuration needs 'gpi' = 1 or 2")
                item: dict[str, Any] = {"gpi": cfg["gpi"]}
                if "enabled" in cfg:
                    item["enabled"] = bool(cfg["enabled"])
                debounce = cfg.get("debounce_ms", cfg.get("debounceMilliseconds"))
                if debounce is not None:
                    if isinstance(debounce, bool) or not isinstance(debounce, int) or not 0 <= debounce <= 1000:
                        raise ValueError("debounce_ms must be an integer between 0 and 1000")
                    item["debounceMilliseconds"] = debounce
                items.append(item)
            payload["gpiConfigurations"] = items
        if transition_events is not None:
            payload["gpiTransitionEvents"] = "enabled" if transition_events else "disabled"
        if not payload:
            raise ValueError("nothing to configure")
        return await self._send("PUT", "device/gpis", payload)

    async def get_gpos(self) -> dict:
        """``GET /device/gpos``: ``gpoConfigurations``."""
        return await self._get("device/gpos")

    async def set_gpo_configurations(self, configurations: list[dict]) -> bool:
        """Send several ``GpoConfiguration`` at once (``gpo``, ``state``, ``control``, ``pulseDurationMilliseconds``).

        ``control`` also accepts ``network``, ``running`` and ``reading-tags`` (automatic outputs).
        """
        if not isinstance(configurations, (list, tuple)) or len(configurations) > 3:
            raise ValueError("configurations must be a list with at most 3 items")
        for cfg in configurations:
            if not isinstance(cfg, dict) or cfg.get("gpo") not in (1, 2, 3):
                raise ValueError("each GPO configuration needs 'gpo' = 1, 2 or 3")
        return await self._send("PUT", "device/gpos", {"gpoConfigurations": list(configurations)})

    # ------------------------------------------------------------------
    # Profiles / presets
    # ------------------------------------------------------------------
    async def get_profiles(self) -> list:
        return await self._get("profiles")

    async def get_presets(self) -> list:
        return await self._get("profiles/inventory/presets")

    async def get_presets_schema(self) -> dict:
        return await self._get("profiles/inventory/presets-schema")

    @staticmethod
    def _preset_path(preset_id: str) -> str:
        if not isinstance(preset_id, str) or not _PRESET_RE.match(preset_id):
            raise ValueError("preset_id must match [a-zA-Z0-9_.-] (max 128 chars)")
        return f"profiles/inventory/presets/{preset_id}"

    async def get_preset(self, preset_id: str) -> dict:
        return await self._get(self._preset_path(preset_id))

    async def save_preset(self, preset_id: str, config: dict | None = None) -> bool:
        """Create/replace a preset. Defaults to the current ``reading_config``."""
        payload = copy.deepcopy(config if config is not None else self.reading_config)
        return await self._send("PUT", self._preset_path(preset_id), payload)

    async def delete_preset(self, preset_id: str) -> bool:
        return await self._send("DELETE", self._preset_path(preset_id))

    async def start_preset(self, preset_id: str) -> bool:
        """Start a saved preset (the reader reports ``activePreset`` in ``/status``)."""
        async with self._command_lock:
            await self.api_request("POST", f"{self._preset_path(preset_id)}/start")
        return True

    async def check_tag_presence(
        self,
        epc_hex: str | None = None,
        tid_hex: str | None = None,
        antenna_port: int | None = None,
        antenna_name: str | None = None,
    ) -> bool:
        """Was the tag seen by the antenna in the tag reporting interval? Needs one tag id and one antenna id."""
        if (epc_hex is None) == (tid_hex is None):
            raise ValueError("provide exactly one of epc_hex or tid_hex")
        if (antenna_port is None) == (antenna_name is None):
            raise ValueError("provide exactly one of antenna_port or antenna_name")
        params: dict[str, Any] = {}
        if epc_hex is not None:
            params["epcHex"] = str(epc_hex).upper()
        if tid_hex is not None:
            params["tidHex"] = str(tid_hex).upper()
        if antenna_port is not None:
            params["antennaPort"] = int(antenna_port)
        if antenna_name is not None:
            params["antennaName"] = antenna_name
        data = await self._get("profiles/inventory/tag", params=params)
        return bool(data.get("isPresent")) if isinstance(data, dict) else False

    # ------------------------------------------------------------------
    # Output interfaces (MQTT, Kafka, HTTP stream, webhook)
    # ------------------------------------------------------------------
    async def get_mqtt_config(self) -> dict:
        return await self._get("mqtt")

    async def set_mqtt_config(self, config: dict) -> bool:
        """``PUT /mqtt`` with a ``MqttConfiguration`` dict."""
        return await self._send("PUT", "mqtt", self._config_dict(config), retries=0)

    async def get_kafka_config(self) -> dict:
        return await self._get("kafka")

    async def set_kafka_config(self, config: dict) -> bool:
        """``PUT /kafka`` with a ``KafkaConfiguration`` dict."""
        return await self._send("PUT", "kafka", self._config_dict(config), retries=0)

    async def get_http_stream_config(self) -> dict:
        return await self._get("http-stream")

    async def set_http_stream_config(self, config: dict) -> bool:
        """``PUT /http-stream`` with a ``StreamConfiguration`` dict (buffer size, event age/rate limits, keep-alive)."""
        return await self._send("PUT", "http-stream", self._config_dict(config))

    async def get_event_webhook_config(self) -> dict:
        return await self._get("webhooks/event")

    async def set_event_webhook_config(self, config: dict) -> bool:
        """``PUT /webhooks/event`` with an ``EventWebhookConfiguration`` dict."""
        return await self._send("PUT", "webhooks/event", self._config_dict(config), retries=0)

    @staticmethod
    def _config_dict(config: dict) -> dict:
        if not isinstance(config, dict):
            raise ValueError("config must be a dict")
        return config
