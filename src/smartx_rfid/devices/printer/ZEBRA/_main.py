import asyncio
import logging
import time
import uuid
from typing import Optional

from smartx_rfid.devices._base import DeviceBase

from .helpers import Helpers, ZplData
from .protocol import (
    ZebraStatus,
    build_write_epc_format,
    build_write_memory_format,
)


class ZebraPrinter(DeviceBase, Helpers):
    """Zebra RFID printer driven by ZPL (ZD621R and compatible).

    The printer is reached over TCP (port 9100). Status is polled with ``~HS`` and jobs are tracked
    until the printer is idle again, emitting the same events as the other printers:

    - ``status``: ``ready``, ``printing``, ``paused``, ``busy: ...``, ``waiting: ...``, ``warning: ...``,
      ``error: <name>``
    - ``status_info``: full decoded status (dict)
    - ``print_sent`` / ``print_sent_error`` / ``print_success`` / ``print_error``
      (``print_error`` carries ``error`` and, when available, the ``errors`` reported by ``~HQES``)
    - ``device_info``: model, firmware, dots/mm, memory and serial number read on connection
    - ``message``: any reply that was not requested

    RFID jobs use ``^RS8,,,<attempts>,P``: when the tag cannot be written the printer pauses and the
    job is reported with ``print_error``; call :meth:`resume` or :meth:`cancel_print` afterwards.

    Args:
        ip: Printer IP address.
        name: Device name.
        port: TCP port (9100 = raw ZPL, bidirectional).
        reconnection_time: Seconds between reconnection attempts.
        utf8: Add ``^CI28`` to ``str`` jobs so accented text prints correctly.
        encoding: Codec used to encode ``str`` jobs when ``utf8=False``.
        poll_interval: Seconds between status polls.
        status_timeout: Seconds to wait for each status reply.
        max_status_failures: Consecutive status timeouts before reconnecting.
        print_settle_time: Seconds to wait before accepting an idle printer as "job done" when the
            job was never seen busy (very fast jobs).
    """

    def __init__(
        self,
        ip: str,
        name: str = "Zebra",
        port: int = 9100,
        reconnection_time: int = 3,
        utf8: bool = True,
        encoding: str = "cp1252",
        poll_interval: float = 0.5,
        status_timeout: float = 2.0,
        max_status_failures: int = 3,
        print_settle_time: float = 1.5,
        rfid_read_settle_time: float = 12.0,
        **kwargs,
    ):
        DeviceBase.__init__(self)
        self.name = name
        self.device_type = "printer"
        self.ip = ip
        self.port = port
        self.reconnection_time = reconnection_time
        self.utf8 = utf8
        self.encoding = encoding
        self.poll_interval = poll_interval
        self.status_timeout = status_timeout
        self.max_status_failures = max_status_failures
        self.print_settle_time = print_settle_time
        self.rfid_read_settle_time = rfid_read_settle_time

        self.reader: Optional[asyncio.StreamReader] = None
        self.writer: Optional[asyncio.StreamWriter] = None

        self.serial_number: Optional[str] = None
        self.model: Optional[str] = None
        self.device_info: dict = {}

        self.can_print = False
        self.last_status: Optional[ZebraStatus] = None

        self._to_print: list[tuple[str, bytes]] = []
        self._rx_buffer = bytearray()
        self._pending = None
        self._hs1: Optional[list[str]] = None
        self._hs2: Optional[list[str]] = None
        self._write_lock = asyncio.Lock()
        self._request_lock = asyncio.Lock()
        self._rfid_read_lock = asyncio.Lock()

        # Print tracking
        self._print_sent = False
        self._print_started = False
        self._print_sent_at = 0.0
        self._print_id: Optional[str] = None
        self._queue_blocked_logged_at = 0.0
        self._rfid_reading = False

    # ------------------------------------------------------------------ #
    # Connection
    # ------------------------------------------------------------------ #
    async def connect(self):
        """Connect to the printer and keep the connection alive."""
        while self._running:
            tasks: list[asyncio.Task] = []
            try:
                logging.info(f"Connecting: {self.name} - {self.ip}:{self.port}")
                self.reader, self.writer = await asyncio.wait_for(
                    asyncio.open_connection(self.ip, self.port), timeout=3
                )
                self._rx_buffer.clear()
                self.is_connected = True

                tasks = [
                    self.create_task(self.receive_data()),
                    self.create_task(self.get_status()),
                ]
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logging.error(f"[{self.name}] [CONNECTION ERROR] {e}")
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                await self._teardown_connection()

            if not self._running:
                break
            await asyncio.sleep(self.reconnection_time)

    async def _teardown_connection(self):
        """Single place that releases the TCP connection and resets the connection state."""
        self.is_connected = False
        self.is_reading = False
        self.serial_number = None
        self.can_print = False
        self.last_status = None
        self._rx_buffer.clear()
        self._hs1 = self._hs2 = None
        self._reset_print_tracking()
        pending = self._pending
        if pending is not None and not pending.future.done():
            pending.future.set_result(None)
        writer = self.writer
        if writer is not None:
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=2)
            except Exception:
                pass
        self.reader = None
        self.writer = None

    async def close(self):
        """Stop the connection loop and release resources."""
        self._running = False
        await self._teardown_connection()
        await self.shutdown()

    # ------------------------------------------------------------------ #
    # Printing
    # ------------------------------------------------------------------ #
    async def write(self, data: ZplData, verbose: bool = True) -> bool:
        """Send raw ZPL/text to the printer without any status tracking."""
        raw = self._prepare_job(data)
        ok = await self._send(raw)
        if ok and verbose:
            logging.info(f"[{self.name}] [SENT] {len(raw)} bytes")
        return ok

    def print(self, zpl: ZplData, print_id: str | None = None):
        """Send a ZPL job (``str`` or ``bytes``) to the printer.

        Returns ``(True, print_id)`` or ``(False, reason)``.
        """
        if not self.is_connected:
            return False, "Printer not connected."
        if self._print_sent:
            return False, "Printer busy."
        if not self.can_print:
            return False, "Printer not ready."
        try:
            job = self._prepare_job(zpl)
        except Exception as e:
            return False, f"Invalid print data: {e}"
        print_id = print_id or uuid.uuid4().hex
        self._print_sent = True
        self._print_started = False
        self._print_sent_at = 0.0
        self._print_id = print_id
        self.can_print = False
        self.create_task(self._send_print(job, print_id))
        return True, print_id

    async def _send_print(self, job: bytes, print_id: str) -> None:
        if await self._send(job):
            self._print_sent_at = time.monotonic()
            self.emit_event("print_sent", {"id": print_id})
            return
        if self._print_id == print_id:
            self._reset_print_tracking()
        self.emit_event("print_sent_error", {"id": print_id, "error": "Failed to send print data."})

    def add_to_print_queue(self, zpl: ZplData | list[ZplData]) -> str | list[str]:
        """Queue one or more jobs and return their unique IDs."""
        jobs = zpl if isinstance(zpl, list) else [zpl]
        print_ids = []
        for item in jobs:
            print_id = uuid.uuid4().hex
            self._to_print.append((print_id, self._prepare_job(item)))
            print_ids.append(print_id)
        logging.info(f"{self.name} - Added to print queue. {len(self._to_print)} total.")
        return print_ids if isinstance(zpl, list) else print_ids[0]

    def clear_print_queue(self) -> int:
        """Remove all queued jobs and return how many were dropped."""
        dropped = len(self._to_print)
        self._to_print.clear()
        return dropped

    @property
    def print_queue_size(self) -> int:
        return len(self._to_print)

    # ------------------------------------------------------------------ #
    # RFID writing
    # ------------------------------------------------------------------ #
    def write_epc(
        self,
        epc: str,
        text: str | None = None,
        print_id: str | None = None,
        attempts: int = 1,
        on_error: str = "P",
    ):
        """Encode ``epc`` (hex) on the tag in front of the antenna and optionally print ``text`` on the label.

        Tracked like :meth:`print`; returns ``(True, print_id)`` or ``(False, reason)``.
        """
        try:
            job = build_write_epc_format(epc, text, attempts=attempts, on_error=on_error)
        except ValueError as e:
            return False, f"Invalid print data: {e}"
        return self.print(job, print_id=print_id)

    def write_user_memory(
        self,
        data: str,
        bank: str = "user",
        start_block: int = 0,
        print_id: str | None = None,
        attempts: int = 1,
        on_error: str = "P",
    ):
        """Write hex ``data`` into the ``user`` (or ``epc``) memory bank of the tag."""
        try:
            job = build_write_memory_format(data, bank, start_block=start_block, attempts=attempts, on_error=on_error)
        except ValueError as e:
            return False, f"Invalid print data: {e}"
        return self.print(job, print_id=print_id)
