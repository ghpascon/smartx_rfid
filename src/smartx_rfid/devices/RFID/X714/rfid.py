import logging
import asyncio

from .protocol import validate_epc, validate_password, on_off

# The reader firmware drops/corrupts bytes when commands arrive back to back
# (e.g. ``#read_tid:on`` answered with ``#ERROR:Invalid read_tid (on/off)``), so the
# configuration is paced. Commands that make the reader re-run its module setup need more time.
CONFIG_COMMAND_DELAY = 0.1
CONFIG_SETUP_DELAY = 0.6
_SETUP_TRIGGERING_COMMANDS = ("#rf_mode", "#session", "#inv_target", "#set_ant:4", "#setup_reader")


class RfidCommands:
    """RFID reader control commands for X714."""

    async def start_inventory(self):
        """Start reading RFID tags."""
        if self.is_gpi_trigger_on:
            return
        self.write("#READ:ON")
        self.on_start()

    async def stop_inventory(self):
        """Stop reading RFID tags."""
        if self.is_gpi_trigger_on:
            return
        self.write("#READ:OFF")
        self.on_stop()

    def clear_tags(self):
        """Clear all stored tags from memory."""
        self.write("#CLEAR")

    def get_tags(self, all_fields: bool = False):
        """Request the tags in the reader buffer (the buffer is cleared afterwards).

        Args:
            all_fields: Include TID, antenna and RSSI (``#get_tags_all``) instead of only EPCs

        The answer is published as the ``tags_list`` event.
        """
        self.write("#get_tags_all" if all_fields else "#get_tags")

    def ping(self):
        """Connectivity test. Answer: ``#PONG``."""
        self.write("#ping", False)

    def get_state(self):
        """Request the reading state. Answer: ``#READING`` or ``#IDLE``."""
        self.write("#get_state")

    def get_info(self):
        """Request general info (name, MACs, IP, version, power). Published as ``reader_info``."""
        self.write("#get_info")

    def get_serial(self):
        """Request the logical serial/name. Answer: ``#SERIAL:...``."""
        self.write("#get_serial")

    def restart(self):
        """Restart the reader (no answer; the link will drop)."""
        self.write("#restart")

    def reboot(self):
        """Alias of ``restart`` (same name as on the other RFID devices)."""
        self.restart()

    def setup_reader(self):
        """Restart the reader module setup sequence. Answer: ``#SETUP_STARTED`` ... ``#SETUP_DONE``."""
        self.write("#setup_reader")

    def config_reader(self):
        """Configure reader settings like antennas, session, etc."""
        logging.info(f"{self.name} - Configuring reader settings...")
        asyncio.create_task(self.get_reader_info())

        cmds = []
        # PROTECTED INVENTORY
        try:
            self.protected_inventory(self.protected_inventory_active)
        except ValueError as e:
            logging.warning(f"{self.name} - Protected inventory not applied: {e}")

        # ANTENNAS
        for antenna, ant in self.ant_dict.items():
            ant_cmd = (
                f"#set_ant:{antenna},{'on' if ant.get('active') else 'off'},{ant.get('power')},{abs(ant.get('rssi'))}"
            )
            cmds.append(ant_cmd)

        # SESSION
        cmds.append(f"#session:{self.session}")

        # START_READING
        cmds.append(f"#start_reading:{'on' if self.start_reading else 'off'}")
        if self.start_reading:
            self.on_start()

        # GPI_START
        cmds.append(f"#gpi_start:{'on' if self.gpi_start else 'off'}")

        # ALWAYS_SEND
        cmds.append(f"#always_send:{'on' if self.always_send else 'off'}")

        # SIMPLE_SEND
        cmds.append(f"#simple_send:{'on' if self.simple_send else 'off'}")

        # KEYBOARD
        cmds.append(f"#keyboard:{'on' if self.keyboard else 'off'}")

        # BUZZER
        cmds.append(f"#buzzer:{'on' if self.buzzer else 'off'}")

        # DECODE_GTIN
        cmds.append(f"#decode_gtin:{'on' if self.decode_gtin else 'off'}")

        # HOTSPOT
        cmds.append(f"#hotspot:{'on' if self.hotspot else 'off'}")

        # PREFIX
        cmds.append(f"#prefix:{self.prefix}")

        # OPTIONAL SETTINGS (rf_mode, read_tid, q_value, ...) - only those configured
        cmds.extend(self.reader_settings_commands())

        # TURN OFF BUZZERS
        for gpo in range(self.gpo_qtd):
            cmds.append(f"#gpo:{gpo},off")

        # setup
        cmds.append("#setup_reader")

        previous = getattr(self, "_config_task", None)
        if previous is not None and not previous.done():
            previous.cancel()
        if hasattr(self, "create_task"):
            self._config_task = self.create_task(self._send_config_commands(cmds))
        else:
            self._config_task = asyncio.create_task(self._send_config_commands(cmds))

    async def _send_config_commands(self, cmds: list[str]):
        """Send the configuration commands one at a time, giving the reader time to process each."""
        for cmd in cmds:
            if not getattr(self, "_running", True):
                return
            if self.connection_type == "SERIAL" and self.transport is None:
                logging.warning(f"{self.name} - Link lost while configuring the reader; it will be configured again.")
                return
            self.write(cmd)
            slow = cmd.lower().startswith(_SETUP_TRIGGERING_COMMANDS)
            await asyncio.sleep(CONFIG_SETUP_DELAY if slow else CONFIG_COMMAND_DELAY)

    def protected_inventory(self, active: bool, password: str = None):
        """Enable/disable the global protected inventory."""
        if active:
            pwd = password if password is not None else self.protected_inventory_password
            self.write(f"#protected_inventory:on;{validate_password(pwd)}", False)
        else:
            self.write("#protected_inventory:off")

    def get_protected_inventory(self):
        """Request the protected inventory state. Answers: ``#PROTECTED_INVENTORY`` and ``#PROTECTED_INVENTORY_PASSWORD``."""
        self.write("#get_protected_inventory")

    def protected_mode(self, epc: str, password: str = None, active: bool = True):
        """Enable/disable the protected mode of a tag."""
        pwd = password if password is not None else self.protected_inventory_password
        epc = validate_epc(epc)
        self.write(f"#protected_mode:{epc};{validate_password(pwd)};{on_off(active, 'active')}", False)

    async def get_reader_info(self):
        """Request reader information like firmware version, serial number, etc."""
        while self.is_connected and self.serial_number is None:
            self.write("#get_info")
            await asyncio.sleep(1)
