import asyncio
import logging

import httpx

from smartx_rfid.schemas.tag import WriteTagValidator
from smartx_rfid.utils import regex_hex

from .on_event import OnEvent
from .reader_api import ReaderApi
from .reader_helpers import ReaderHelpers
from .reader_settings import ReaderSettings, build_reading_config
from .tag_commands import TagCommands
from .write_commands import WriteCommands
from .reader_config_example import R700_IOT_config_example


from smartx_rfid.devices._base import DeviceBase


class R700_IOT(DeviceBase, OnEvent, ReaderHelpers, WriteCommands, ReaderSettings, ReaderApi, TagCommands):
    """Impinj R700 RFID reader using HTTP REST API (Impinj Reader API v1).

    The class is split in mixins:

    - ``ReaderSettings``: change the inventory settings at runtime (power, session, RF mode, filters...)
    - ``ReaderApi``: wrappers for the system/network/GPIO/preset/integration endpoints
    - ``TagCommands``: read/write/erase/lock tag memory

    Events (``on_event(device, event_type, data)``): ``connection``, ``reading``, ``tag``, ``tag_operation``,
    ``tag_memory``, ``serial_number``, ``gpo``, ``gpi``, ``antenna_connected``, ``antenna_error``,
    ``antenna_activation``, ``overflow``, ``reader_info`` and ``temperature``.
    """

    def __init__(
        self,
        # READER CONFIG
        name: str = "R700",
        reading_config: dict | None = None,
        # CONNECTION
        ip: str = "192.168.1.101",  # Example hotsname: impinj-14-46-36
        username: str = "root",
        password: str = "impinj",
        start_reading: bool = False,
        verify_ssl: bool = False,
        # Firmware Version
        firmware_version: str | None = None,
        session: int = 1,
        active_ant: list[int] | None = None,
        read_power: int | float = 3000,
        read_rssi: int = -80,
        search_mode: str = "single-target",
        rf_mode: int = 4,
        gpi_start: bool = False,
        gpi_pin: int = 1,
        protected_inventory_active: bool = False,
        protected_inventory_password: str | None = "12345678",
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
        **kwargs,
    ):
        """
        Create R700 RFID reader.

        The inventory parameters below are ignored when ``reading_config`` (a full
        ``InventoryRequest``) is provided. Invalid values fall back to the default with a warning.

        Args:
            reading_config: Complete inventory configuration (overrides the parameters below)
            name: Device name
            ip: IP address or hostname of reader
            username: Login username
            password: Login password
            start_reading: Start reading tags automatically
            verify_ssl: Validate the reader certificate (it is self-signed by default)
            firmware_version: Expected firmware version prefix
            session: Gen2 session (0-3)
            active_ant: Active antenna ports (1-4), default ``[1]``
            read_power: Transmit power in dBm (10-33) or cdBm (1000-3300)
            read_rssi: Minimum RSSI in dBm (-80 to -30)
            search_mode: ``single-target``, ``dual-target``, ``single-target-with-tagfocus``,
                ``single-target-b-to-a`` or ``dual-target-with-b-to-a-select``
            rf_mode: RF mode (see ``RF_MODES`` in reader_settings)
            gpi_start: Start/stop the inventory with the GPI ``gpi_pin`` (1 or 2)
            protected_inventory_active: Enable protected mode inventory
            protected_inventory_password: Protected mode password (8 hex)
            estimated_tag_population: Estimated number of tags (1-32768)
            fast_id: Enable Impinj FastID (TID with the EPC)
            filters: Up to 2 tag filters (``memory``, ``mask``, ``bit_offset``, ``action``)
            filter_link: ``union`` or ``intersection``
            filter_verification: ``disabled``, ``active`` or ``passive``
            tag_memory_reads: Up to 4 extra memory reads per tag (``memory``, ``word_offset``, ``word_count``)
            tag_access_password: Access password used by the inventory access commands
            antenna_names: ``{port: name}``
            power_sweeping: ``{"minimum_power": dBm, "step_size": cdB}``
            tag_population_estimation: Enable the dynamic tag population algorithm
            reporting_interval: Seconds between reports of the same tag (0 reports every read)
            tag_cache_size: Tag cache size (1024-8192)
            tag_identifier: ``epc`` or ``tid`` - how a tag is identified for duplicate suppression
            antenna_identifier: ``antennaPort`` or ``antennaName``
            event_fields: ``{field: bool}`` fields reported in each tag event
            antenna_activation_event: Publish the ``antenna_activation`` event
        """
        # READER CONFIG
        self.config_example = R700_IOT_config_example
        self.is_protected_inventory_active = protected_inventory_active
        if reading_config is None:
            if not isinstance(protected_inventory_active, bool):
                protected_inventory_active = False
            if not regex_hex(str(protected_inventory_password), 8):
                protected_inventory_active = False
                protected_inventory_password = "12345678"
            self.is_protected_inventory_active = protected_inventory_active
            reading_config = build_reading_config(
                active_ant=active_ant,
                session=session,
                read_power=read_power,
                read_rssi=read_rssi,
                search_mode=search_mode,
                rf_mode=rf_mode,
                gpi_start=gpi_start,
                gpi_pin=gpi_pin,
                protected_inventory_active=protected_inventory_active,
                protected_inventory_password=protected_inventory_password,
                estimated_tag_population=estimated_tag_population,
                fast_id=fast_id,
                filters=filters,
                filter_link=filter_link,
                filter_verification=filter_verification,
                tag_memory_reads=tag_memory_reads,
                tag_access_password=tag_access_password,
                antenna_names=antenna_names,
                power_sweeping=power_sweeping,
                tag_population_estimation=tag_population_estimation,
                reporting_interval=reporting_interval,
                tag_cache_size=tag_cache_size,
                tag_identifier=tag_identifier,
                antenna_identifier=antenna_identifier,
                event_fields=event_fields,
                antenna_activation_event=antenna_activation_event,
            )

        self.reading_config = reading_config

        self.protected_inventory_password = protected_inventory_password
        self.verify_ssl = verify_ssl is True
        # Name
        if not isinstance(name, str):
            name = "R700"
            logging.warning("Invalid name provided. Using default name 'R700'.")
        self.name = name
        self.device_type = "rfid"

        self.ip = ip

        # Access
        if not isinstance(username, str):
            username = "root"
        if not isinstance(password, str):
            password = "impinj"
        self.username = username
        self.password = password

        if not isinstance(start_reading, bool):
            start_reading = False
        self.start_reading = start_reading

        # URL AND ENDPOINTS
        self.urlBase = f"https://{self.ip}/api/v1"
        self.endpoint_interface = f"{self.urlBase}/system/rfid/interface"
        self.check_version_endpoint = f"{self.urlBase}/system/image"
        self.endpoint_start = f"{self.urlBase}/profiles/inventory/start"
        self.endpoint_stop = f"{self.urlBase}/profiles/stop"
        self.endpointDataStream = f"{self.urlBase}/data/stream"
        self.endpoint_gpo = f"{self.urlBase}/device/gpos"
        self.endpoint_write = f"{self.urlBase}/profiles/inventory/tag-access"
        self.endpoint_status = f"{self.urlBase}/status"
        self.endpoint_info = f"{self.urlBase}/system"

        self.interface_config = {"rfidInterface": "rest"}
        self.auth = httpx.BasicAuth(self.username, self.password)

        self.tags_to_write = {}

        self.is_connected = False
        self.is_reading = False
        self._stop_connection = False
        self._command_lock = asyncio.Lock()  # Lock para evitar comandos concorrentes
        self._session: httpx.AsyncClient | None = None  # Sessão HTTP reutilizável

        if not isinstance(firmware_version, str):
            firmware_version = None
        self.firmware_version = firmware_version

        DeviceBase.__init__(self)

        self.is_connected = False
        self.is_reading = False
        self.serial_number = None
        self.is_gpi_trigger_on = "startTriggers" in self.reading_config or "stopTriggers" in self.reading_config
        if self.is_gpi_trigger_on:
            self.start_reading = False

        logging.info(f"{self.name} initialized with config: {self.reading_config}")

    async def disconnect(self):
        """Safely disconnect from reader and stop reading."""
        logging.info(f"{self.name} 🔌 Disconnecting reader")
        self._stop_connection = True

        if self.is_reading:
            try:
                async with self._command_lock:
                    if self._session is not None:
                        await self._stop_inventory(self._session)
                    else:
                        async with self._new_client(10.0) as session:
                            await self._stop_inventory(session)
            except Exception as e:
                logging.warning(f"{self.name} ⚠️ Error stopping inventory during disconnect: {e}")

        # Fechar sessão HTTP
        if self._session is not None:
            await self._session.aclose()
            self._session = None

        self.is_connected = False
        self.is_reading = False
        self.serial_number = None

    async def close(self):
        """Graceful shutdown for R700: stop stream and cancel background tasks."""
        # set stop flag and call disconnect to close session and stop inventory
        self._stop_connection = True
        try:
            await self.disconnect()
        except Exception:
            pass

        await self.shutdown()

    async def connect(self):
        """Connect to R700 reader and start tag reading."""
        self._stop_connection = False
        while not self._stop_connection:
            try:
                # Criar sessão HTTP persistente
                self._session = self._new_client(10.0)

                self.is_connected = False
                self.is_reading = False

                # Configure interface
                async with self._command_lock:
                    success = await self.configure_interface(self._session)
                    if not success:
                        logging.warning(f"{self.name} - Failed to configure interface")
                        await self._session.aclose()
                        self._session = None
                        await asyncio.sleep(1)
                        continue

                # Check firmware version
                success = await self.check_firmware_version(self._session)
                if not success:
                    logging.warning(
                        f"{self.name} - Incompatible firmware version. Update R700 firmware to {self.firmware_version}."
                    )
                    await self._session.aclose()
                    self._session = None
                    await asyncio.sleep(5)
                    continue

                # Stop any ongoing profiles
                async with self._command_lock:
                    success = await self._stop_inventory(self._session)
                    if not success:
                        logging.warning(f"{self.name} - Failed to stop profiles")
                        await self._session.aclose()
                        self._session = None
                        await asyncio.sleep(1)
                        continue

                # Get reader info to retrieve serial number
                await self.get_reader_info()

                # Start inventory if needed
                if self.start_reading or self.is_gpi_trigger_on:
                    async with self._command_lock:
                        success = await self._start_inventory(self._session)
                        if not success:
                            logging.warning(f"{self.name} - Failed to start inventory")
                            await self._session.aclose()
                            self._session = None
                            await asyncio.sleep(1)
                            continue

                # Clear GPO states
                for i in range(1, 4):
                    if hasattr(self, "create_task"):
                        self.create_task(self.write_gpo(pin=i, state=False, raise_on_fail=False, retry=2))
                    else:
                        asyncio.create_task(self.write_gpo(pin=i, state=False, raise_on_fail=False, retry=2))

                self.is_connected = True
                if self.start_reading:
                    self.is_reading = True

                # Manter conexão com stream de dados
                await self.get_tag_list(self._session)

            except Exception as e:
                logging.error(f"{self.name} - Connection error: {e}")
                if self._session is not None:
                    await self._session.aclose()
                    self._session = None
                self.is_connected = False
                self.serial_number = None
                await asyncio.sleep(2)

    async def write_gpo(
        self,
        pin: int = 1,
        state: bool | str = True,
        control: str = "static",
        time: int = 1000,
        retry: int = 3,
        raise_on_fail: bool = True,
        *args,
        **kwargs,
    ):
        """
        Control GPO (output) pins on reader.

        Args:
            pin: GPO pin number
            state: Turn pin on (True) or off (False)
            control: Control type (static or pulse)
            time: Pulse duration in milliseconds
            retry: Number of retries for transient HTTP failures
            retry_delay: Initial retry delay in seconds
            raise_on_fail: Raise exception when command fails
        """
        gpo_command = self.get_gpo_command(pin=pin, state=state, control=control, time=time)
        async with self._command_lock:
            if self._session is not None and not self._session.is_closed:
                success = await self.post_to_reader(
                    self._session,
                    self.endpoint_gpo,
                    payload=gpo_command,
                    method="put",
                    retries=retry,
                )
            else:
                async with self._new_client(10.0) as session:
                    success = await self.post_to_reader(
                        session,
                        self.endpoint_gpo,
                        payload=gpo_command,
                        method="put",
                        retries=retry,
                    )
            if not success:
                error_msg = f"ERROR POSTING GPO COMMAND pin={pin} control={control}"
                if raise_on_fail:
                    raise RuntimeError(error_msg)
                logging.warning(f"{self.name} - {error_msg}")
                return False
        self.emit_event("gpo", {"pin": pin, "state": state, "control": control, "time": time})
        return True

    async def write_epc(self, target_identifier: str | None, target_value: str | None, new_epc: str, password: str):
        """
        Write new EPC code to RFID tag.

        Args:
            target_identifier: How to find tag (epc, tid, user)
            target_value: Current tag value to match
            new_epc: New EPC code to write
            password: Tag access password
        """
        validated_tag = WriteTagValidator(
            target_identifier=target_identifier,
            target_value=target_value,
            new_epc=new_epc,
            password=password,
        )
        logging.info(
            f"{self.name} - Writing EPC: {validated_tag.new_epc} (Current: {validated_tag.target_identifier}={validated_tag.target_value})"
        )
        cmd = self.get_write_cmd(validated_tag)
        success = await self.send_write_command(cmd)
        if not success:
            raise RuntimeError("ERROR POSTING WRITE COMMAND")

    async def protected_inventory(self, active: bool, password: str = None, restart_inventory: bool = True):
        if password is None:
            password = self.protected_inventory_password

        if not regex_hex(str(password), 8):
            return False, "Error: Invalid password format"

        antennas = self.reading_config.get("antennaConfigs")
        for ant in antennas:
            if active:
                ant["protectedModePinHex"] = password
            else:
                ant.pop("protectedModePinHex", None)

        if restart_inventory:
            await self.stop_inventory(check_gpi=False)
            await self.start_inventory(check_gpi=False)

        self.is_protected_inventory_active = active
        return True, None
