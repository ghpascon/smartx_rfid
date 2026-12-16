import logging
import os
import json
import asyncio
import tempfile
import inspect
from typing import List, Dict, Optional, Tuple, Callable

from smartx_rfid.devices import (
    SERIAL,
    TCP,
    R700_IOT,
    R420,
    X714,
    ACUPAD,
    SIMULATOR,
    SatoPrinter,
    SatoWs4Printer,
    SatoSbplPrinter,
    PrintronixPrinter,
    ZebraPrinter,
)
from smartx_rfid.schemas.tag import WriteTagValidator
from smartx_rfid.schemas.devices import GpoSchema
from smartx_rfid.utils.event import on_event as _default_on_event


_DEVICE_MAP = {
    "SERIAL": SERIAL,
    "TCP": TCP,
    "X714": X714,
    "R700_IOT": R700_IOT,
    "R420": R420,
    "SIMULATOR": SIMULATOR,
    "SATO": SatoPrinter,
    "SATO_WS4": SatoWs4Printer,
    "SATO_SBPL": SatoSbplPrinter,
    "ACUPAD": ACUPAD,
    "PRINTRONIX": PrintronixPrinter,
    "ZEBRAPRINTER": ZebraPrinter,
}


# Example device configs shipped with the package (one ``<TYPE>.json`` per device type).
EXAMPLES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_examples")


class DeviceManager:
    def __init__(
        self,
        devices_path: str,
        event_func: Callable | None = None,
    ):
        self.devices: list = []
        self._devices_path = devices_path
        self._event_func: Callable | None = event_func
        # Extra observers (e.g. PrintJobManager). They run before ``event_func``, which keeps receiving every event.
        self._event_listeners: list[Callable] = []
        self._connect_tasks: list[asyncio.Task] = []
        # Map device name -> list of connect tasks for per-device cancellation
        self._connect_tasks_map: Dict[str, List[asyncio.Task]] = {}
        # Single asyncio lock – created once, never replaced.
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _assign_event_function(self) -> None:
        handler = self._dispatch_event if self._event_listeners else self._event_func
        if handler is None:
            return
        for device in self.devices:
            device.on_event = handler

    def _dispatch_event(self, device: dict, event_type: str, event_data=None) -> None:
        """Fan an event out to the listeners and then to ``event_func`` (or the default handler)."""
        for listener in list(self._event_listeners):
            try:
                listener(device, event_type, event_data)
            except Exception:
                logging.exception(f"Event listener {listener!r} failed on '{event_type}'")
        (self._event_func or _default_on_event)(device, event_type, event_data)

    def add_event_listener(self, listener: Callable) -> None:
        """Observe every device event without replacing ``event_func``.

        ``listener(device: dict, event_type: str, event_data=None)`` must be quick and synchronous; its exceptions
        are logged and never reach the devices or ``event_func``. Works for devices loaded now or later.
        """
        if listener not in self._event_listeners:
            self._event_listeners.append(listener)
        self._assign_event_function()

    def remove_event_listener(self, listener: Callable) -> None:
        """Stop observing events (no-op if the listener is not registered)."""
        if listener in self._event_listeners:
            self._event_listeners.remove(listener)

    @staticmethod
    async def _call_method(device, method_name: str) -> None:
        """Call a sync or async method on a device by name, if it exists."""
        method = getattr(device, method_name, None)
        if not callable(method):
            return
        try:
            if asyncio.iscoroutinefunction(method) or inspect.iscoroutinefunction(method):
                await method()
            else:
                await asyncio.to_thread(method)
        except Exception as e:
            logging.error(f"Error calling '{method_name}' on device '{getattr(device, 'name', device)}': {e}")

    async def _shutdown_device(self, device) -> None:
        """Gracefully shut down one device and remove it from self.devices."""
        # Ensure any connect tasks for this device are cancelled first so
        # they don't race with the shutdown sequence.
        device_name = getattr(device, "name", None)
        if device_name:
            try:
                await self._cancel_connect_tasks_for_device(device_name)
            except Exception as e:
                logging.error(f"Error cancelling connect tasks for '{device_name}': {e}")

        # Try a set of teardown methods in a defensive order.
        for method_name in ("cancel_all", "disconnect", "close", "stop", "shutdown"):
            await self._call_method(device, method_name)

        # Wait briefly for the device to report it is disconnected. This
        # helps ensure OS resources (serial ports, sockets) are released
        # before attempting to re-open them, reducing "permission denied"
        # races on some platforms.
        try:
            await self._wait_for_device_disconnected(device, timeout=3.0)
        except Exception:
            # Non-fatal; proceed with removal regardless.
            pass

        async with self._lock:
            try:
                self.devices.remove(device)
            except ValueError:
                pass

    async def _wait_for_device_disconnected(self, device, timeout: float = 3.0, interval: float = 0.1) -> None:
        """Poll `device.is_connected` until False or timeout.

        This is intentionally conservative: devices should implement
        their own close/disconnect logic, but some drivers need a short
        delay for OS resources to be freed.
        """
        loop = asyncio.get_running_loop()
        start = loop.time()
        while getattr(device, "is_connected", False) and (loop.time() - start) < timeout:
            await asyncio.sleep(interval)
        if getattr(device, "is_connected", False):
            logging.warning(f"⚠️ Device '{getattr(device, 'name', device)}' still reports connected after {timeout}s.")

    async def _cancel_connect_tasks(self) -> None:
        """Cancel all pending connect tasks and wait for them to finish."""
        async with self._lock:
            tasks, self._connect_tasks = self._connect_tasks, []
            # clear per-device map as well
            self._connect_tasks_map = {}

        if not tasks:
            return

        for task in tasks:
            if not task.done():
                task.cancel()

        await asyncio.gather(*tasks, return_exceptions=True)

    async def _register_connect_task(self, device_name: str, task: asyncio.Task) -> None:
        """Register a connect task in both the global list and the per-device map."""
        async with self._lock:
            if task not in self._connect_tasks:
                self._connect_tasks.append(task)
            self._connect_tasks_map.setdefault(device_name, []).append(task)

    async def _unregister_connect_task(self, device_name: str, task: asyncio.Task) -> None:
        """Remove a task from tracking structures."""
        async with self._lock:
            try:
                if task in self._connect_tasks:
                    self._connect_tasks.remove(task)
            except ValueError:
                pass
            lst = self._connect_tasks_map.get(device_name)
            if lst:
                try:
                    lst.remove(task)
                except ValueError:
                    pass
                if not lst:
                    self._connect_tasks_map.pop(device_name, None)

    async def _cancel_connect_tasks_for_device(self, device_name: str) -> None:
        """Cancel and await connect tasks associated with a single device."""
        async with self._lock:
            tasks = self._connect_tasks_map.pop(device_name, [])
            # remove from global list while holding the lock
            if tasks:
                self._connect_tasks = [t for t in self._connect_tasks if t not in tasks]

        if not tasks:
            return

        for task in tasks:
            if not task.done():
                task.cancel()

        results = await asyncio.gather(*tasks, return_exceptions=True)
        for r in results:
            if isinstance(r, Exception) and not isinstance(r, asyncio.CancelledError):
                logging.error(f"Exception while cancelling task for '{device_name}': {r}")

    async def _disconnect_all_devices(self) -> None:
        """Shut down every device currently in memory."""
        async with self._lock:
            snapshot, self.devices = self.devices, []

        for device in snapshot:
            for method_name in ("cancel_all", "shutdown"):
                await self._call_method(device, method_name)

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    async def _load_devices_async(self) -> None:
        """
        Read JSON configs from disk and rebuild self.devices.

        NOTE: callers are responsible for cancelling connect tasks and
        disconnecting devices *before* calling this method, to avoid
        circular lock acquisition (this method acquires self._lock internally).
        """
        async with self._lock:
            self.devices = []

            if not os.path.exists(self._devices_path):
                try:
                    os.makedirs(self._devices_path, exist_ok=True)
                    logging.info(f"📁 Directory created: {self._devices_path}")
                except Exception as e:
                    logging.error(f"❌ Could not create directory '{self._devices_path}': {e}")
                    return

            for filename in os.listdir(self._devices_path):
                if not filename.endswith(".json"):
                    continue

                filepath = os.path.join(self._devices_path, filename)
                name = filename[: -len(".json")]
                logging.info(f"📄 Loading: {filename}")

                try:
                    data = await asyncio.to_thread(self._read_json, filepath)
                except Exception as e:
                    logging.error(f"❌ Error reading '{filename}': {e}")
                    continue

                if data is None:
                    # _read_json already logged the error; remove corrupt file
                    self._safe_remove(filepath)
                    continue

                # Normalise keys to lower-case
                data = {k.lower(): v for k, v in data.items()}

                if not data.get("reader"):
                    logging.warning(f"⚠️ Missing 'reader' in '{filename}', removing.")
                    self._safe_remove(filepath)
                    continue

                try:
                    self._add_device(name, data["reader"], data)
                except Exception as e:
                    logging.error(f"❌ Error adding device '{name}': {e}")

            self._assign_event_function()

    @staticmethod
    def _read_json(filepath: str) -> Optional[dict]:
        """Read and parse a JSON file; return None on error."""
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                logging.error(f"❌ '{filepath}' does not contain a JSON object.")
                return None
            return data
        except json.JSONDecodeError as e:
            logging.error(f"❌ JSON decode error in '{filepath}': {e}")
            return None
        except Exception as e:
            logging.error(f"❌ Could not read '{filepath}': {e}")
            return None

    @staticmethod
    def _safe_remove(filepath: str) -> None:
        try:
            os.remove(filepath)
        except Exception:
            pass

    def _add_device(self, name: str, device_type: str, data: dict) -> None:
        """Instantiate and append a device. Raises on unknown type."""
        key = device_type.upper()
        cls = _DEVICE_MAP.get(key)
        if cls is None:
            logging.warning(f"⚠️ Unknown reader type '{device_type}'. Device '{name}' not added.")
            return

        logging.info(f"🔍 Adding device '{name}' (type={key})")
        self.devices.append(cls(name=name, **data))
        logging.info(f"✅ Device '{name}' added.")

    # ------------------------------------------------------------------
    # Public API – lifecycle
    # ------------------------------------------------------------------

    async def connect_devices(self, force: bool = False) -> None:
        """Start connection tasks for all devices.

        If tasks are already running and *force* is False, this is a no-op.
        Set force=True to tear everything down and reconnect from scratch.
        """
        active = [t for t in self._connect_tasks if not t.done()]
        if active and not force:
            logging.info("Connect tasks already running; skipping.")
            return

        # Full teardown before reload
        await self._cancel_connect_tasks()
        await self._disconnect_all_devices()
        await self._load_devices_async()

        started = 0
        for device in self.devices:
            logging.info(f"🚀 Starting connection for '{device.name}'")
            try:
                task = asyncio.create_task(self._device_connect_runner(device))
                # register the task in our tracking structures
                await self._register_connect_task(device.name, task)
                started += 1
            except Exception as e:
                logging.error(f"❌ Failed to start connect task for '{device.name}': {e}")

        if started:
            logging.info(f"Started {started} connect task(s).")

    async def _device_connect_runner(self, device) -> None:
        """Run device.connect() and clean up resources on exit/cancellation."""
        try:
            connect = getattr(device, "connect", None)
            if not callable(connect):
                logging.warning(f"Device '{getattr(device, 'name', device)}' has no connect().")
                return

            if asyncio.iscoroutinefunction(connect) or inspect.iscoroutinefunction(connect):
                await connect()
            else:
                await asyncio.to_thread(connect)

        except asyncio.CancelledError:
            logging.info(f"Connect task cancelled for '{getattr(device, 'name', device)}'.")
            raise
        except Exception as e:
            logging.error(f"Exception in connect runner for '{getattr(device, 'name', device)}': {e}")
        finally:
            for method_name in ("disconnect", "close", "stop", "shutdown"):
                await self._call_method(device, method_name)

            # Unregister this task from tracking structures so stale entries are removed
            try:
                cur = asyncio.current_task()
                if cur is not None:
                    await self._unregister_connect_task(getattr(device, "name", None), cur)
            except Exception as e:
                logging.error(f"Error unregistering connect task for '{getattr(device, 'name', device)}': {e}")

    # ------------------------------------------------------------------
    # Public API – queries
    # ------------------------------------------------------------------

    def __len__(self) -> int:
        return len(self.devices)

    def get_device_count(self) -> int:
        return len(self.devices)

    def get_devices(self) -> List[str]:
        return sorted([d.name for d in self.devices])

    def get_device(self, name: str):
        return next((d for d in self.devices if d.name == name), None)

    def get_device_name_by_serial(self, serial_number: str) -> Optional[str]:
        """Return the configured device name matching a runtime serial number."""
        if not isinstance(serial_number, str) or not serial_number.strip():
            return None

        requested_serial = serial_number.strip().casefold()
        for device in self.devices:
            device_serial = getattr(device, "serial_number", None)
            if isinstance(device_serial, str) and device_serial.strip().casefold() == requested_serial:
                return device.name
        return None

    def get_device_config(self, name: str) -> Optional[dict]:
        filepath = os.path.join(self._devices_path, f"{name}.json")
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None
        except Exception as e:
            logging.error(f"❌ Error loading config for '{name}': {e}")
            return None

    def get_device_types_example(self) -> List[str]:
        """Names of the example configs shipped with the package (without ``.json``)."""
        if not os.path.isdir(EXAMPLES_PATH):
            return []
        return sorted([f[: -len(".json")] for f in os.listdir(EXAMPLES_PATH) if f.endswith(".json")])

    def get_device_config_example(self, name: str) -> Optional[dict]:
        """Content of a packaged example config, or ``None`` if it does not exist."""
        if not name or os.path.basename(name) != name:
            return None
        filepath = os.path.join(EXAMPLES_PATH, f"{name}.json")
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None
        except Exception as e:
            logging.error(f"❌ Error loading example config for '{name}': {e}")
            return None

    def get_device_info(self, name: Optional[str] = None, include_config: bool = False) -> List[Dict]:
        if name is not None:
            info = self._get_single_device_info(name, include_config=include_config)
            return [info] if info else []
        devices = self.get_devices()
        return [
            info
            for d in devices
            if (info := self._get_single_device_info(d, include_config=include_config)) is not None
        ]

    def _get_single_device_info(self, name: str, include_config: bool = False) -> Optional[Dict]:
        device = self.get_device(name)
        if not device:
            return None

        is_connected: bool = getattr(device, "is_connected", False)
        has_serial, serial_number = self.get_serial_number(name)
        # Timestamps
        connected_since = getattr(device, "connected_since", None)
        reading_since = getattr(device, "reading_since", None)
        info = {
            "name": device.name,
            "is_connected": is_connected,
            "connected_since": connected_since.isoformat() if connected_since else None,
            "is_reading": getattr(device, "is_reading", False) if is_connected else False,
            "reading_since": reading_since.isoformat() if reading_since else None,
            "device_type": getattr(device, "device_type", "UNKNOWN"),
            "is_gpi_trigger_on": getattr(device, "is_gpi_trigger_on", False),
            "can_print": getattr(device, "can_print", False),
            "to_print": len(getattr(device, "_to_print", [])),
            "serial_number": serial_number if has_serial else "Unknown",
            "device_class": device.__class__.__name__,
        }
        if include_config:
            info["config"] = self.get_device_config(name)
        return info

    def any_device_reading(self) -> bool:
        return any(getattr(d, "is_connected", False) and getattr(d, "is_reading", False) for d in self.devices)

    # ------------------------------------------------------------------
    # CRUD – device config files
    # ------------------------------------------------------------------

    async def create_device_config(self, name: str, data: dict, overwrite: bool = False) -> Tuple[bool, Optional[str]]:
        """Persist a new device configuration and update the in-memory list.

        The file is written atomically. Afterwards the relevant device is
        restarted in-memory without triggering a full reload of all devices.
        Falls back to a full reload only if the targeted partial update fails.
        """
        # Normalise once; use this everywhere for consistency
        normalised = {k.lower(): v for k, v in data.items()}

        if not normalised.get("reader"):
            return False, "Invalid config: 'reader' field is required."

        filepath = os.path.join(self._devices_path, f"{name}.json")

        if os.path.exists(filepath) and not overwrite:
            return (
                False,
                f"Device config '{name}' already exists. Use update_device_config to overwrite.",
            )

        # Atomic write (normalised data goes to disk too, avoiding drift)
        try:
            await asyncio.to_thread(self._atomic_write, filepath, normalised)
            logging.info(f"✅ Device config '{name}' saved to '{filepath}'.")
        except Exception as e:
            logging.error(f"❌ Error writing device config '{name}': {e}")
            return False, str(e)

        had_active_tasks = any(not t.done() for t in self._connect_tasks)

        # Update in-memory state for this single device
        try:
            await self._reload_single_device(name, normalised)
        except Exception as e:
            logging.warning(f"⚠️ Partial reload failed for '{name}', doing full reload: {e}")
            try:
                # Safe fallback path: rebuild lifecycle using teardown + load,
                # and restore connect tasks only if they were active before.
                if had_active_tasks:
                    await self.connect_devices(force=True)
                else:
                    await self._cancel_connect_tasks()
                    await self._disconnect_all_devices()
                    await self._load_devices_async()
            except Exception as e2:
                logging.error(f"❌ Full reload also failed: {e2}")
                return False, f"Error reloading device '{name}': {e2}"

        return True, None

    async def update_device_config(self, name: str, data: dict) -> Tuple[bool, Optional[str]]:
        """Overwrite an existing device configuration and reload the device."""
        return await self.create_device_config(name, data, overwrite=True)

    async def delete_device_config(self, name: str) -> Tuple[bool, Optional[str]]:
        """Remove a device config file from disk and remove it from memory."""
        filepath = os.path.join(self._devices_path, f"{name}.json")

        if not os.path.exists(filepath):
            return False, f"Device config '{name}' not found."

        device = self.get_device(name)
        if device is not None:
            await self._shutdown_device(device)

        try:
            os.remove(filepath)
            logging.info(f"🗑️  Device config '{name}' deleted.")
        except Exception as e:
            logging.error(f"❌ Error deleting device config '{name}': {e}")
            return False, str(e)

        return True, None

    async def _reload_single_device(self, name: str, normalised: dict) -> None:
        """Shut down the named device (if loaded) and re-add it from normalised config."""
        # Must be checked before the shutdown: it cancels this device's own connect task, so with a
        # single device no active task would be left and the reloaded device would never reconnect.
        connecting = any(not t.done() for t in self._connect_tasks)

        device = self.get_device(name)
        if device is not None:
            await self._shutdown_device(device)

        start_connect_for_new = False
        new_device = None
        async with self._lock:
            self._add_device(name, normalised["reader"], normalised)
            self._assign_event_function()

            # If connection tasks were active, start one for the new device too
            if connecting:
                new_device = self.get_device(name)
                if new_device is not None:
                    start_connect_for_new = True

        # Avoid deadlock: task registration acquires self._lock internally.
        if start_connect_for_new and new_device is not None:
            task = asyncio.create_task(self._device_connect_runner(new_device))
            await self._register_connect_task(name, task)
            # Give the event loop one cycle so newly created connect tasks can start.
            await asyncio.sleep(0)

    def _atomic_write(self, filepath: str, payload: dict) -> None:
        """Write *payload* to *filepath* atomically using a temp file + rename."""
        directory = os.path.dirname(filepath)
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".tmp.", suffix=".json", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            os.replace(tmp_path, filepath)
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # RFID inventory
    # ------------------------------------------------------------------

    def _validate_rfid_device(self, name: str, check_gpi: bool = True) -> Tuple[bool, Optional[object]]:
        device = self.get_device(name)
        if device is None:
            logging.warning(f"⚠️ Device '{name}' not found.")
            return False, None
        if getattr(device, "device_type", None) != "rfid":
            logging.warning(f"⚠️ Device '{name}' is not an RFID device.")
            return False, None
        if not getattr(device, "is_connected", False):
            logging.warning(f"⚠️ Device '{name}' is not connected.")
            return False, None
        if check_gpi and getattr(device, "is_gpi_trigger_on", False):
            logging.warning(f"⚠️ Device '{name}' has GPI trigger active.")
            return False, None
        return True, device

    async def start_inventory(self, name: str) -> bool:
        valid, device = self._validate_rfid_device(name, check_gpi=True)
        if not valid:
            return False
        try:
            await device.start_inventory()
            logging.info(f"✅ Inventory started on '{name}'.")
            return True
        except Exception as e:
            logging.error(f"❌ Error starting inventory on '{name}': {e}")
            return False

    async def stop_inventory(self, name: str) -> bool:
        valid, device = self._validate_rfid_device(name, check_gpi=False)
        if not valid:
            return False
        try:
            await device.stop_inventory()
            logging.info(f"✅ Inventory stopped on '{name}'.")
            return True
        except Exception as e:
            logging.error(f"❌ Error stopping inventory on '{name}': {e}")
            return False

    async def start_inventory_all(self) -> Dict[str, bool]:
        results = {}
        for device in self.devices:
            if device.device_type == "rfid" and device.is_connected:
                if not getattr(device, "is_gpi_trigger_on", False):
                    results[device.name] = await self.start_inventory(device.name)
                else:
                    logging.info(f"⚠️ Skipping '{device.name}' (GPI trigger active).")
                    results[device.name] = False
        return results

    async def stop_inventory_all(self) -> Dict[str, bool]:
        results = {}
        for device in self.devices:
            if device.device_type == "rfid" and device.is_connected:
                results[device.name] = await self.stop_inventory(device.name)
        return results

    async def set_power(self, device_name: str, power: int) -> Tuple[bool, Optional[str]]:
        """
        Set the power level of a device. Returns (success, error_message). If success is True, error_message is None. If success is False, error_message contains the reason for failure.
        find recursively in the device file, set the power, save and reconnect the device. If the device does not support setting power, return an error message.
        """
        device = self.get_device(device_name)
        if device is None:
            return False, f"Device '{device_name}' not found."

        # Get device config file path
        filepath = os.path.join(self._devices_path, f"{device_name}.json")
        if not os.path.exists(filepath):
            return False, f"Device config file for '{device_name}' not found."

        # Load device config
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                config = json.load(f)
        except Exception as e:
            return False, f"Error reading device config for '{device_name}': {e}"

        # Recursively find power in the config and update
        valid_power_names = ["read_power", "power", "transmitpowercdbm"]

        found_qty = 0

        def set_power_recursively(d):
            nonlocal found_qty
            for k, v in d.items():
                if k.lower() in valid_power_names:
                    d[k] = power
                    found_qty += 1
                elif isinstance(v, dict):
                    set_power_recursively(v)

        set_power_recursively(config)
        if found_qty == 0:
            return False, f"No power setting found in device config for '{device_name}'."

        # Save updated config
        try:
            self._atomic_write(filepath, config)
        except Exception as e:
            return False, f"Error writing device config for '{device_name}': {e}"

        # Reconnect the device
        try:
            await self._reload_single_device(device_name, config)
            return True, f"Power for device '{device_name}' set to {power} ({found_qty} occurrences)."
        except Exception as e:
            return False, f"Error reconnecting device '{device_name}': {e}"

    async def write(self, device_name: str, data: str, verbose: bool = True) -> Tuple[bool, Optional[str]]:
        device = self.get_device(device_name)
        if device is None:
            return False, f"Device '{device_name}' not found."
        if not getattr(device, "is_connected", False):
            return False, f"Device '{device_name}' is not connected."
        if not hasattr(device, "write"):
            return False, f"Device '{device_name}' does not support writing data."
        if inspect.iscoroutinefunction(getattr(device, "write", None)):
            try:
                await device.write(data, verbose=verbose)
                return True, None
            except Exception as e:
                return False, str(e)
        else:
            try:
                device.write(data, verbose=verbose)
                return True, None
            except Exception as e:
                return False, str(e)

    # ------------------------------------------------------------------
    # EPC write / protected mode
    # ------------------------------------------------------------------

    async def write_epc(self, device_name: str, write_tag: WriteTagValidator) -> Tuple[bool, Optional[str]]:
        device = self.get_device(device_name)
        if device is None:
            return False, f"Device '{device_name}' not found."
        if not getattr(device, "write_epc", None):
            return False, f"Device '{device_name}' does not support writing EPC."
        if not getattr(device, "is_connected", False):
            return False, f"Device '{device_name}' is not connected."
        try:
            await device.write_epc(**write_tag.model_dump())
            return True, None
        except Exception as e:
            return False, str(e)

    async def protected_inventory(
        self, device_name: str, active: bool, password: str | None = None
    ) -> Tuple[bool, Optional[str]]:
        device = self.get_device(device_name)
        if device is None:
            return False, f"Device '{device_name}' not found."
        if not getattr(device, "protected_inventory", None):
            return False, f"Device '{device_name}' does not support protected inventory."
        if not getattr(device, "is_connected", False):
            return False, f"Device '{device_name}' is not connected."
        try:
            await self._call_or_run(device.protected_inventory, active, password)
            return True, None
        except Exception as e:
            return False, str(e)

    async def protected_mode(
        self,
        device_name: str,
        epc: str,
        password: str | None = None,
        active: bool = True,
    ) -> Tuple[bool, Optional[str]]:
        device = self.get_device(device_name)
        if device is None:
            return False, f"Device '{device_name}' not found."
        if not getattr(device, "protected_mode", None):
            return False, f"Device '{device_name}' does not support protected mode."
        if not getattr(device, "is_connected", False):
            return False, f"Device '{device_name}' is not connected."
        try:
            await self._call_or_run(device.protected_mode, epc, password, active)
            return True, None
        except Exception as e:
            return False, str(e)

    @staticmethod
    async def _call_or_run(func, *args, **kwargs):
        """Await func if async, otherwise run it in a thread."""
        if asyncio.iscoroutinefunction(func) or inspect.iscoroutinefunction(func):
            return await func(*args, **kwargs)
        return await asyncio.to_thread(func, *args, **kwargs)

    # ------------------------------------------------------------------
    # General RFID functions (X714, R700 and SIMULATOR)
    # ------------------------------------------------------------------

    async def _rfid_call(self, device_name: str, method: str, **kwargs) -> Tuple[bool, object]:
        """Call a general RFID function on a device.

        Returns ``(True, result)`` or ``(False, error_message)``. ``None`` arguments are not sent, so the
        device defaults apply. Sync methods are called directly (they only queue a command); async ones are awaited.
        Answers of the devices that reply asynchronously (X714) arrive as events.
        """
        device = self.get_device(device_name)
        if device is None:
            return False, f"Device '{device_name}' not found."
        if getattr(device, "device_type", None) != "rfid":
            return False, f"Device '{device_name}' is not an RFID device."
        if not getattr(device, "is_connected", False):
            return False, f"Device '{device_name}' is not connected."
        func = getattr(device, method, None)
        if not callable(func):
            return False, f"Device '{device_name}' does not support '{method}'."
        try:
            result = func(**{k: v for k, v in kwargs.items() if v is not None})
            if inspect.isawaitable(result):
                result = await result
            return True, result
        except Exception as e:
            logging.error(f"❌ Error on '{method}' for '{device_name}': {e}")
            return False, str(e)

    async def get_info(self, device_name: str) -> Tuple[bool, object]:
        """Reader information (also published as the ``reader_info`` event)."""
        return await self._rfid_call(device_name, "get_info")

    async def get_temperature(self, device_name: str) -> Tuple[bool, object]:
        return await self._rfid_call(device_name, "get_temperature")

    async def reboot(self, device_name: str) -> Tuple[bool, object]:
        return await self._rfid_call(device_name, "reboot")

    async def get_tags(self, device_name: str) -> Tuple[bool, object]:
        """Tags stored in the reader buffer (X714 and SIMULATOR)."""
        return await self._rfid_call(device_name, "get_tags")

    async def clear_tags(self, device_name: str) -> Tuple[bool, object]:
        return await self._rfid_call(device_name, "clear_tags")

    async def set_read_power(self, device_name: str, power: int | float) -> Tuple[bool, object]:
        """Set the read power in dBm on every antenna."""
        return await self._rfid_call(device_name, "set_read_power", power=power)

    async def set_session(self, device_name: str, session: int) -> Tuple[bool, object]:
        return await self._rfid_call(device_name, "set_session", session=session)

    async def set_rf_mode(self, device_name: str, rf_mode: int) -> Tuple[bool, object]:
        return await self._rfid_call(device_name, "set_rf_mode", rf_mode=rf_mode)

    async def set_antenna(
        self,
        device_name: str,
        antenna: int,
        active: bool = True,
        power: int | float | None = None,
        rssi: int | None = None,
    ) -> Tuple[bool, object]:
        return await self._rfid_call(device_name, "set_antenna", antenna=antenna, active=active, power=power, rssi=rssi)

    async def read_data(
        self,
        device_name: str,
        memory: str,
        address: int,
        words: int,
        target_type: str,
        target_value: str,
        password: str | None = None,
    ) -> Tuple[bool, object]:
        """Read tag memory. The data arrives in the ``tag_operation`` event."""
        return await self._rfid_call(
            device_name,
            "read_data",
            memory=memory,
            address=address,
            words=words,
            target_type=target_type,
            target_value=target_value,
            password=password,
        )

    async def write_block(
        self,
        device_name: str,
        memory: str,
        address: int,
        data: str,
        target_type: str,
        target_value: str,
        password: str | None = None,
    ) -> Tuple[bool, object]:
        return await self._rfid_call(
            device_name,
            "write_block",
            memory=memory,
            address=address,
            data=data,
            target_type=target_type,
            target_value=target_value,
            password=password,
        )

    async def erase(
        self,
        device_name: str,
        memory: str,
        address: int,
        words: int,
        target_type: str,
        target_value: str,
        password: str | None = None,
    ) -> Tuple[bool, object]:
        return await self._rfid_call(
            device_name,
            "erase",
            memory=memory,
            address=address,
            words=words,
            target_type=target_type,
            target_value=target_value,
            password=password,
        )

    async def lock(
        self,
        device_name: str,
        area: str,
        protection: str,
        target_type: str,
        target_value: str,
        password: str | None = None,
        confirm: bool = False,
    ) -> Tuple[bool, object]:
        """Lock/unlock a tag area. ``permopen``/``permlock`` are irreversible and need ``confirm=True``."""
        return await self._rfid_call(
            device_name,
            "lock",
            area=area,
            protection=protection,
            target_type=target_type,
            target_value=target_value,
            password=password,
            confirm=confirm,
        )

    async def kill(
        self,
        device_name: str,
        kill_password: str,
        target_type: str,
        target_value: str,
        confirm: bool = False,
    ) -> Tuple[bool, object]:
        """Permanently kill a tag (needs ``confirm=True``; not supported by the R700)."""
        return await self._rfid_call(
            device_name,
            "kill",
            kill_password=kill_password,
            target_type=target_type,
            target_value=target_value,
            confirm=confirm,
        )

    # ------------------------------------------------------------------
    # GPO
    # ------------------------------------------------------------------

    async def write_gpo(
        self,
        device_name: str,
        pin: int,
        state: bool,
        control: str = "static",
        time: int = 1000,
    ) -> Tuple[bool, Optional[str]]:
        device = self.get_device(device_name)
        if device is None:
            return False, f"Device '{device_name}' not found."
        if not getattr(device, "write_gpo", None):
            return False, f"Device '{device_name}' does not support GPO."
        if not getattr(device, "is_connected", False):
            return False, f"Device '{device_name}' is not connected."

        try:
            gpo_data = GpoSchema(pin=pin, state=state, control=control, time=time)
        except Exception as e:
            return False, f"Invalid GPO data: {e}"

        try:
            await self._call_or_run(device.write_gpo, **gpo_data.model_dump())
            return True, None
        except Exception as e:
            logging.error(f"❌ Error writing GPO on '{device_name}': {e}")
            return False, str(e)

    # ------------------------------------------------------------------
    # Printing
    # ------------------------------------------------------------------

    def print(self, device_name: str, data: str) -> Tuple[bool, Optional[str]]:
        device = self.get_device(device_name)
        if device is None:
            return False, f"Device '{device_name}' not found."
        if getattr(device, "device_type", "").lower() != "printer":
            return False, f"Device '{device_name}' is not a printer."
        if not getattr(device, "is_connected", False):
            return False, f"Device '{device_name}' is not connected."
        try:
            return device.print(data)
        except Exception as e:
            return False, str(e)

    def add_to_print_queue(self, device_name: str, zpl: str | list[str]) -> str | list[str] | bool:
        device = self.get_device(device_name)
        if device is None:
            logging.error(f"❌ Device '{device_name}' not found.")
            return False
        if not getattr(device, "add_to_print_queue", None):
            logging.error(f"❌ Device '{device_name}' does not support print queue.")
            return False
        try:
            return device.add_to_print_queue(zpl)
        except Exception as e:
            logging.error(f"❌ Error adding to print queue on '{device_name}': {e}")
            return False

    def clear_print_queue(self, device_name: str) -> bool:
        device = self.get_device(device_name)
        if device is None:
            logging.error(f"❌ Device '{device_name}' not found.")
            return False
        if not getattr(device, "clear_print_queue", None):
            logging.error(f"❌ Device '{device_name}' does not support clearing print queue.")
            return False
        try:
            return device.clear_print_queue()
        except Exception as e:
            logging.error(f"❌ Error clearing print queue on '{device_name}': {e}")
            return False

    async def read_rfid(
        self, device_name: str, areas: tuple[str, ...] = ("epc",), option: str = "NO"
    ) -> Tuple[bool, dict | str | None]:
        """Read the RFID tag in front of a printer antenna (e.g. SATO_SBPL).

        Returns ``(True, tag_data)`` with keys like ``epc``, ``tid``, ``user``, ``pc``, ``rssi``,
        ``error``; or ``(False, error_message)``.
        """
        device = self.get_device(device_name)
        if device is None:
            return False, f"Device '{device_name}' not found."
        if getattr(device, "device_type", "").lower() != "printer":
            return False, f"Device '{device_name}' is not a printer."
        if not getattr(device, "read_rfid", None):
            return False, f"Device '{device_name}' does not support reading RFID."
        if not getattr(device, "is_connected", False):
            return False, f"Device '{device_name}' is not connected."
        try:
            tag = await self._call_or_run(device.read_rfid, areas, option)
        except Exception as e:
            logging.error(f"❌ Error reading RFID on '{device_name}': {e}")
            return False, str(e)
        if tag is None:
            return False, f"No reply from '{device_name}' (printer busy or timeout)."
        return True, tag

    # ------------------------------------------------------------------
    # Serial number
    # ------------------------------------------------------------------

    def get_serial_number(self, device_name: str) -> Tuple[bool, Optional[str]]:
        device = self.get_device(device_name)
        if device is None:
            return False, "Device not found."
        if not getattr(device, "is_connected", False):
            return False, "Device is not connected."
        serial = getattr(device, "serial_number", None)
        if not serial:
            return False, "Device does not have a serial number."
        return True, serial
