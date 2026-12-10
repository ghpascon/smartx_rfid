import asyncio
import logging
import re
import copy

from .ble_protocol import BLEProtocol
from .network_commands import NetworkCommands
from .on_receive import OnReceive
from .reader_config import ReaderConfigCommands
from .rfid import RfidCommands
from .serial_protocol import SerialProtocol
from .tag_commands import TagCommands
from .tcp_protocol import TCPProtocol
from .write_commands import WriteCommands

from smartx_rfid.devices._base import DeviceBase

ant_default_config = {
    "1": {"active": True, "power": 22, "rssi": -120},
    "2": {"active": False, "power": 22, "rssi": -120},
    "3": {"active": False, "power": 22, "rssi": -120},
    "4": {"active": False, "power": 22, "rssi": -120},
}


class X714(
    DeviceBase,
    SerialProtocol,
    OnReceive,
    RfidCommands,
    ReaderConfigCommands,
    TagCommands,
    NetworkCommands,
    BLEProtocol,
    WriteCommands,
    TCPProtocol,
):
    """RFID reader that supports SERIAL, TCP and BLE connections.

    The text protocol (see ``commands.md``) is the same on every link. The class is
    organised in mixins:

    - ``RfidCommands``: inventory control, buffer/state queries, reader setup, protected inventory
    - ``ReaderConfigCommands``: power, session, antennas, RF/inventory parameters, indicators, batch ``set_cmd``
    - ``TagCommands``: ``read_data``, ``write_block``, ``erase``, ``lock``, ``kill``, ``write_lock``, ``change_password``
    - ``WriteCommands``: ``write_epc`` and GPO outputs
    - ``NetworkCommands``: hotspot, Ethernet, Wi-Fi and webhook
    - ``OnReceive``: converts reader messages into events

    Command methods validate their arguments (``ValueError``) and only send the
    command; answers are delivered through ``on_event`` with these event types:

    ``tag``, ``tags_list``, ``tags_cleared``, ``reading``, ``connection``, ``setup_done``,
    ``serial_number``, ``reader_info``, ``setting``, ``tag_operation``, ``tag_info``,
    ``reader_error``, ``gpi``, ``antenna_error``, ``temperature``, ``return_loss``, ``config``,
    ``rf_modes_info``, ``reader_module_info``, ``inventory_config``, ``gpo`` and ``receive``
    (any other raw message).
    """

    def __init__(
        self,
        name: str = "X714",
        connection_type: str = "SERIAL",  # SERIAL, BLE or TCP
        # SERIAL
        port: str = "AUTO",  # AUTO or COMx / /dev/ttyX
        baudrate: int = 115200,
        vid: int = 1,
        pid: int = 1,
        # TCP
        ip: str | None = "192.168.1.100",
        tcp_port: int = 23,
        # BLE
        ble_name: str = "SMTX",
        # GENERIC
        buzzer: bool = False,
        session: int = 1,  # 0, 1, 2, 3
        start_reading: bool = False,
        gpi_start: bool = False,
        always_send: bool = True,
        simple_send: bool = False,
        keyboard: bool = False,
        decode_gtin: bool = False,
        hotspot: bool = True,
        reconnection_time: int = 3,
        prefix: str = "",
        protected_inventory_active: bool = False,
        protected_inventory_password: str | None = "12345678",
        # Antenna config
        # If ant_dict is provided use it else use the other vars
        ant_dict: dict | None = None,
        active_ant: list[int] | None = [1],
        read_power: int = 22,
        read_rssi: int = -120,
        # Reader parameters. They are always sent on connect; None or an invalid value uses the default.
        rf_mode: int | None = 5,
        read_tid: bool | None = True,
        q_value: int | None = 4,
        inv_target: str | None = "a",
        scan_time: int | None = 0,
        write_retry: int | None = 3,
        write_power: int | str | None = "auto",
        ant_check: bool | None = False,
        read_interval: int | None = 50,
        gpi_stop_delay: int | None = 0,
        buzzer_pwm: bool | None = False,
        buzzer_freq: int | None = 2700,
        indicator_time: int | None = 100,
        simple_send_format: str | tuple[int, int] | None = (0, 24),
        write_prefix: str | None = "",
        **kwargs,
    ):
        """
        Create X714 RFID reader.

        Args:
            name: Device name
            connection_type: How to connect (SERIAL, TCP, BLE)
            port: Serial port or AUTO to detect
            baudrate: Serial speed
            vid: USB vendor ID for auto-detect
            pid: USB product ID for auto-detect
            ip: IP address for TCP connection
            tcp_port: TCP port number
            ble_name: Bluetooth device name
            buzzer: Make sound when reading tags
            session: EPC session number (0-3)
            start_reading: Start reading tags automatically
            gpi_start: Use GPI input to start reading
            always_send: Send all tag events
            simple_send: Use simple tag format
            keyboard: Act like keyboard input
            decode_gtin: Decode GTIN barcodes
            hotspot: Enable hotspot mode
            reconnection_time: Seconds to wait before reconnect
            prefix: Text to add before tag data
            protected_inventory_active: Enable protected reading
            protected_inventory_password: Password for protected reading
            ant_dict: Custom antenna settings
            active_ant: Which antennas to use
            read_power: TX power in dBm
            read_rssi: RSSI threshold in dBm

        Reader parameters (always sent on connect; ``None`` or an invalid value uses the default
        shown, an invalid value also logs a warning):
            rf_mode: RF mode (valid values are listed by ``get_rf_modes``)
            read_tid: Read EPC+TID (True) or only EPC (False)
            q_value: Initial Q value (0-15)
            inv_target: Inventory target ("a" or "b")
            scan_time: Scan time per antenna in 100 ms units (0-255)
            write_retry: Write attempts of the reader module (0-7)
            write_power: Dedicated write power in dBm or "auto"
            ant_check: Verify that the antenna is connected
            read_interval: Minimum interval (ms, >= 50) between sends of the same tag
            gpi_stop_delay: Delay (ms) before stopping when the GPI trigger is released
            buzzer_pwm: Passive buzzer (PWM tone) instead of active (DC level)
            buzzer_freq: Buzzer tone frequency in Hz (100-10000)
            indicator_time: Buzzer/LED duration (ms) when a tag is read
            simple_send_format: EPC cut for simple send: (start, end), "rchlo" or "renner"
            write_prefix: Target prefix (hex) for the TID based rewrite flow
        """
        DeviceBase.__init__(self)

        # Name
        self.name = name
        self.device_type = "rfid"

        # CONNECTION TYPE
        if connection_type in ["SERIAL", "BLE", "TCP"]:
            self.connection_type = connection_type
        else:
            self.connection_type = "SERIAL"
            logging.warning(f"[{self.name}] Invalid connection_type '{connection_type}' set to 'SERIAL'")

        # SERIAL CONFIG
        if not isinstance(port, str):
            port = "AUTO"
        self.port = port
        if not isinstance(baudrate, int):
            baudrate = 115200
        self.baudrate = baudrate
        if not isinstance(vid, int):
            vid = 1
        if not isinstance(pid, int):
            pid = 1
        self.vid = vid
        self.pid = pid
        self.is_auto = self.port == "AUTO"

        # TCP CONFIG
        if not isinstance(ip, str):
            ip = "192.168.1.100"
        if not isinstance(tcp_port, int):
            tcp_port = 23
        self.ip = ip
        self.tcp_port = tcp_port

        # BLE CONFIG
        if not isinstance(ble_name, str):
            ble_name = "SMTX"
        self.ble_name = ble_name
        self.init_ble_vars()

        # GENERIC CONFIG
        if not isinstance(buzzer, bool):
            buzzer = False
        self.buzzer = buzzer
        if session not in [0, 1, 2, 3]:
            session = 1
            logging.warning(f"[{self.name}] Invalid session '{session}' set to '1'")
        self.session = session
        self.gpo_qtd = 4

        # Modes
        if not isinstance(start_reading, bool):
            start_reading = False
        if not isinstance(gpi_start, bool):
            gpi_start = False
        if not isinstance(always_send, bool):
            always_send = True
        if not isinstance(simple_send, bool):
            simple_send = False
        if not isinstance(keyboard, bool):
            keyboard = False
        if not isinstance(decode_gtin, bool):
            decode_gtin = False
        if not isinstance(hotspot, bool):
            hotspot = True
        if not isinstance(reconnection_time, int):
            reconnection_time = 5
        self.start_reading = start_reading
        self.gpi_start = gpi_start
        self.always_send = always_send
        self.simple_send = simple_send
        self.keyboard = keyboard
        self.decode_gtin = decode_gtin
        self.hotspot = hotspot
        self.reconnection_time = reconnection_time

        # validate prefix
        if not isinstance(prefix, str):
            prefix = ""
        # validate hex
        if not re.match(r"^[0-9A-Fa-f]*$", prefix):
            prefix = ""

        self.prefix = prefix

        # PROTECTED
        if not isinstance(protected_inventory_active, bool):
            protected_inventory_active = False
        if not isinstance(protected_inventory_password, str):
            protected_inventory_password = "12345678"
        self.protected_inventory_active = protected_inventory_active
        self.protected_inventory_password = protected_inventory_password

        # ANTENNA CONFIG
        if isinstance(read_power, bool) or not isinstance(read_power, int) or read_power < 0:
            read_power = 22
        if isinstance(read_rssi, bool) or not isinstance(read_rssi, int):
            read_rssi = -120
        if not isinstance(active_ant, (list, tuple)) or not active_ant:
            active_ant = [1]
        if isinstance(ant_dict, dict) and not ant_dict == {}:
            self.ant_dict = ant_dict
        else:
            # Use a deep copy to avoid sharing nested dict objects between instances
            self.ant_dict = copy.deepcopy(ant_default_config)
            for ant in self.ant_dict.keys():
                ant_num = int(ant)
                if active_ant and ant_num in active_ant:
                    self.ant_dict[ant]["active"] = True
                else:
                    self.ant_dict[ant]["active"] = False
                self.ant_dict[ant]["power"] = read_power
                self.ant_dict[ant]["rssi"] = read_rssi

        logging.info(f"[{self.name}] ANTENNA CONFIG: {self.ant_dict}")

        # OPTIONAL READER SETTINGS
        self.init_reader_settings(
            {
                "rf_mode": rf_mode,
                "read_tid": read_tid,
                "q_value": q_value,
                "inv_target": inv_target,
                "scan_time": scan_time,
                "write_retry": write_retry,
                "write_power": write_power,
                "ant_check": ant_check,
                "read_interval": read_interval,
                "gpi_stop_delay": gpi_stop_delay,
                "buzzer_pwm": buzzer_pwm,
                "buzzer_freq": buzzer_freq,
                "indicator_time": indicator_time,
                "simple_send_format": simple_send_format,
                "write_prefix": write_prefix,
            }
        )

        self.serial_number = None
        self.reader_info: dict = {}

        self.transport = None
        self.on_con_lost = None
        self.rx_buffer = bytearray()
        self.last_byte_time = None

        self.is_connected = False
        self.is_reading = False
        self.is_gpi_trigger_on = self.gpi_start
        if self.is_gpi_trigger_on:
            self.start_reading = False

    def write(self, to_send, verbose=True):
        """Send data to reader using current connection type.

        Args:
            to_send: Data to send
            verbose: Show sent data in logs
        """
        if self.connection_type == "SERIAL":
            self.write_serial(to_send, verbose)
        elif self.connection_type == "BLE":
            if hasattr(self, "create_task"):
                self.create_task(self.write_ble(to_send.encode(), verbose))
            else:
                asyncio.create_task(self.write_ble(to_send.encode(), verbose))
        else:
            if hasattr(self, "create_task"):
                self.create_task(self.write_tcp(to_send, verbose))
            else:
                asyncio.create_task(self.write_tcp(to_send, verbose))

    async def connect(self):
        """Connect to reader using configured connection type."""
        if self.connection_type == "SERIAL":
            await self.connect_serial()
        elif self.connection_type == "BLE":
            await self.connect_ble()
        else:
            await self.connect_tcp(self.ip, self.tcp_port)

    def on_connected(self):
        """Called when connection is established. Sets up reader."""
        self.reader_info = {}
        self.config_reader()

    async def close(self):
        """Close connections and cancel background tasks for X714."""
        self._running = False

        # try to close underlying transport/writer depending on connection type
        try:
            if self.connection_type == "SERIAL":
                if getattr(self, "transport", None):
                    try:
                        self.transport.close()
                    except Exception:
                        pass
                    # signal on_con_lost if present
                    try:
                        if self.on_con_lost and not self.on_con_lost.is_set():
                            self.on_con_lost.set()
                    except Exception:
                        pass
            elif self.connection_type == "TCP":
                if getattr(self, "writer", None) or getattr(self, "reader", None):
                    await self._mark_tcp_disconnected(f"{self.name} - [DISCONNECTED] Close requested.")
            elif self.connection_type == "BLE":
                # BLE specific cleanup if available
                try:
                    if hasattr(self, "close_ble"):
                        await self.close_ble()
                except Exception:
                    pass
        except Exception:
            pass

        # garante que o estado de conexão seja limpo
        try:
            self.is_connected = False
        except Exception:
            pass

        # final cleanup de tarefas do dispositivo
        await self.shutdown()
