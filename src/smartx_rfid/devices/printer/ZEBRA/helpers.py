"""Communication helpers for :class:`ZebraPrinter` (receive loop, status polling, queries, commands)."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .protocol import (
    CALIBRATE_MEDIA,
    CALIBRATE_RFID,
    CANCEL_ALL,
    FEED,
    HOST_ERRORS,
    HOST_IDENTIFICATION,
    HOST_SERIAL_NUMBER,
    HOST_STATUS,
    PAUSE,
    PRINT_CONFIG_LABEL,
    RESTART,
    RESUME,
    ZebraStatus,
    backfeed_sequence,
    build_read_format,
    build_ru_serial_format,
    command,
    extract_messages,
    is_error_status_reply,
    is_serial_number_reply,
    normalize_areas,
    parse_error_status,
    parse_host_identification,
    parse_hs,
    parse_rfid_line,
    parse_serial_number,
    parse_sgd_value,
    sgd_get,
    sgd_set,
    split_hs_fields,
)

ZplData = str | bytes

DRAIN_TIMEOUT = 5.0
_XA = re.compile(r"\^XA", re.IGNORECASE)
_CI = re.compile(r"\^CI\d", re.IGNORECASE)

# Zebra ZD621R RFID output power range (dBm).
RFID_POWER_RANGE = (0, 30)


@dataclass
class _Pending:
    kind: str  # "status" | "frame" | "line" | "rfid"
    future: asyncio.Future
    accepts: Callable[[str], bool] | None = None
    areas: tuple[str, ...] = ()
    data: dict[str, str] = field(default_factory=dict)


class Helpers:
    """Connection, polling and command helpers."""

    # ------------------------------------------------------------------ #
    # Data preparation / sending
    # ------------------------------------------------------------------ #
    def _prepare_job(self, data: ZplData) -> bytes:
        """Convert a ZPL ``str``/``bytes`` job into bytes ready to be sent.

        For ``str`` jobs with ``utf8=True`` the printer is switched to UTF-8 (``^CI28``) unless the job
        already selects an encoding, so accents print correctly.
        """
        if isinstance(data, str):
            text = data.strip()
            if not text:
                raise ValueError("Empty ZPL job")
            if self.utf8 and not _CI.search(text):
                text = _XA.sub("^XA^CI28", text, count=1)
            return (text + "\r\n").encode("utf-8" if self.utf8 else self.encoding, errors="replace")
        raw = bytes(data)
        if not raw.strip():
            raise ValueError("Empty ZPL job")
        return raw

    async def _send(self, data: bytes) -> bool:
        """Write bytes to the socket (serialized, with drain timeout)."""
        if not self.is_connected or not self.writer:
            return False
        async with self._write_lock:
            try:
                self.writer.write(data)
                await asyncio.wait_for(self.writer.drain(), timeout=DRAIN_TIMEOUT)
                return True
            except Exception as e:
                logging.warning(f"[{self.name}] [SEND ERROR] {type(e).__name__}: {e}")
                if self.is_connected:
                    self.is_connected = False
                return False

    # ------------------------------------------------------------------ #
    # Request / response
    # ------------------------------------------------------------------ #
    async def _request(
        self,
        data: bytes,
        kind: str,
        timeout: float,
        *,
        accepts: Callable[[str], bool] | None = None,
        areas: tuple[str, ...] = (),
    ) -> Any:
        """Send ``data`` and wait for the reply (see :class:`_Pending`). ``None`` on timeout/closed connection."""
        async with self._request_lock:
            if not self.is_connected or not self.writer:
                return None
            pending = _Pending(kind, asyncio.get_running_loop().create_future(), accepts, areas)
            self._pending = pending
            self._hs1 = self._hs2 = None
            try:
                if not await self._send(data):
                    return None
                return await asyncio.wait_for(pending.future, timeout=timeout)
            except asyncio.TimeoutError:
                if kind == "rfid" and pending.data:
                    return dict(pending.data)  # partial read
                return None
            finally:
                self._pending = None

    def _resolve(self, value: Any) -> None:
        pending = self._pending
        if pending is not None and not pending.future.done():
            pending.future.set_result(value)

    def _on_message(self, kind: str, text: str) -> None:
        pending = self._pending

        if kind == "frame":
            fields = split_hs_fields(text)
            if fields is not None:
                self._on_hs_fields(fields)
                return
            if pending is not None and pending.kind == "frame" and (pending.accepts is None or pending.accepts(text)):
                self._resolve(text)
                return
            self.emit_event("message", text.strip())
            return

        if pending is not None and pending.kind == "line":
            self._resolve(text)
            return
        if pending is not None and pending.kind == "rfid":
            parsed = parse_rfid_line(text)
            if parsed is not None:
                area, value = parsed
                pending.data[area] = value
                if all(item in pending.data for item in pending.areas):
                    self._resolve(dict(pending.data))
                return
        self.emit_event("message", text)

    def _on_hs_fields(self, fields: list[str]) -> None:
        """``~HS`` answers with three frames (12, 11 and 2 fields); the first two are decoded."""
        if len(fields) == 12:
            self._hs1 = fields
        elif len(fields) == 11:
            self._hs2 = fields
        else:
            return
        if self._hs1 is None or self._hs2 is None:
            return
        try:
            status = parse_hs(self._hs1, self._hs2)
        except ValueError as e:
            logging.debug(f"[{self.name}] ignoring ~HS reply: {e}")
            return
        finally:
            self._hs1 = self._hs2 = None
        self._apply_status(status)
        pending = self._pending
        if pending is not None and pending.kind == "status":
            self._resolve(status)

    # ------------------------------------------------------------------ #
    # Receive / status loops
    # ------------------------------------------------------------------ #
    async def receive_data(self):
        """Read the socket and dispatch complete replies."""
        try:
            while True:
                data = await self.reader.read(4096)
                if not data:
                    raise ConnectionError("Connection lost")
                self._rx_buffer.extend(data)
                for kind, text in extract_messages(self._rx_buffer):
                    self._on_message(kind, text)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logging.error(f"[{self.name}] [RECEIVE ERROR] {e}")
            self.is_connected = False

    async def get_status(self):
        """Poll the printer status and feed the print queue."""
        await self._load_device_info()
        failures = 0
        while self.is_connected:
            await asyncio.sleep(self.poll_interval)
            if (self.writer and self.writer.is_closing()) or (self.reader and self.reader.at_eof()):
                self.is_connected = False
                break
            if self._rfid_reading:
                continue

            status = await self._request(command(HOST_STATUS), "status", self.status_timeout)
            if status is None:
                failures += 1
                logging.warning(f"[{self.name}] no status reply ({failures}/{self.max_status_failures})")
                if failures >= self.max_status_failures:
                    logging.error(f"[{self.name}] no status reply ({failures} attempts), reconnecting")
                    self.is_connected = False
                    break
                continue
            failures = 0

            await self._process_print_progress()
            await self._process_queue()

    async def _load_device_info(self) -> None:
        info = await self.get_device_info(timeout=5.0) or {}
        serial = await self.get_serial_number(timeout=5.0)
        if serial is None:
            value = await self.get_variable("device.unique_id", timeout=3.0)
            if value and value != "?":
                self.serial_number = serial = value
        if not info and serial is None:
            return
        self.model = info.get("model")
        self.device_info = {**info, "serial_number": self.serial_number}
        self.emit_event("device_info", dict(self.device_info))

    # ------------------------------------------------------------------ #
    # Status handling
    # ------------------------------------------------------------------ #
    def _apply_status(self, status: ZebraStatus) -> None:
        previous = self.last_status
        self.last_status = status
        self.can_print = status.can_print
        if previous is None or previous.label != status.label:
            self.emit_event("status", status.label)
        if previous != status:
            self.emit_event("status_info", status.as_dict())

    async def _process_print_progress(self) -> None:
        """Decide whether the job in progress finished, failed or is still running."""
        if not self._print_sent or self._print_sent_at == 0.0:
            return  # nothing in progress, or the socket send is still running
        status = self.last_status
        if status is None:
            return
        print_id = self._print_id
        if status.has_error or status.paused:
            # Paused after a job usually means an RFID failure (^RS ... P) or a media problem.
            event: dict[str, Any] = {"id": print_id, "error": status.label}
            details = await self.get_error_status()
            if details is not None:
                event["errors"] = details["errors"]
            self._reset_print_tracking()
            self.emit_event("print_error", event)
            return
        if status.is_busy:
            self._print_started = True
            return
        settled = time.monotonic() - self._print_sent_at >= self.print_settle_time
        if self._print_started or settled:
            self._reset_print_tracking()
            self.emit_event("print_success", {"id": print_id})

    def _log_queue_blocked(self) -> None:
        """Explain (at most every 5 s) why queued jobs are waiting."""
        now = time.monotonic()
        if now - self._queue_blocked_logged_at < 5.0:
            return
        self._queue_blocked_logged_at = now
        status = self.last_status
        reason = "waiting for the current job to finish" if self._print_sent else "printer not ready"
        detail = status.as_dict() if status is not None else "no status received yet"
        logging.warning(f"{self.name} - {len(self._to_print)} job(s) waiting in the queue: {reason}. Status: {detail}")

    async def _process_queue(self) -> None:
        if self._to_print and (self._print_sent or not self.can_print):
            self._log_queue_blocked()
        if self._to_print and self.can_print and not self._print_sent:
            print_id, job = self._to_print.pop(0)
            logging.info(f"{self.name} - Sending: Print ID: {print_id}, {len(self._to_print)} left.")
            status, msg = self.print(job, print_id=print_id)
            if not status:
                self.emit_event("print_sent_error", {"id": print_id, "error": msg})

    def _reset_print_tracking(self) -> None:
        self._print_sent = False
        self._print_started = False
        self._print_id = None

    # ------------------------------------------------------------------ #
    # Queries
    # ------------------------------------------------------------------ #
    async def get_printer_status(self, timeout: float = 2.0) -> ZebraStatus | None:
        """Request the host status (``~HS``) and return it decoded."""
        return await self._request(command(HOST_STATUS), "status", timeout)

    async def get_device_info(self, timeout: float = 2.0) -> dict[str, Any] | None:
        """Model, firmware, print density (dots/mm) and memory (``~HI``)."""
        text = await self._request(
            command(HOST_IDENTIFICATION),
            "frame",
            timeout,
            accepts=lambda reply: parse_host_identification(reply) is not None,
        )
        return parse_host_identification(text) if text is not None else None

    async def get_serial_number(self, timeout: float = 2.0) -> str | None:
        """Printer serial number (``~HQSN``). Also stored in ``serial_number``."""
        text = await self._request(command(HOST_SERIAL_NUMBER), "frame", timeout, accepts=is_serial_number_reply)
        serial = parse_serial_number(text) if text is not None else None
        if serial:
            self.serial_number = serial
        return serial

    async def get_error_status(self, timeout: float = 2.0) -> dict[str, Any] | None:
        """Active errors and warnings (``~HQES``): ``{"errors": [...], "warnings": [...], ...}``."""
        text = await self._request(command(HOST_ERRORS), "frame", timeout, accepts=is_error_status_reply)
        return parse_error_status(text) if text is not None else None

    async def get_variable(self, name: str, timeout: float = 2.0) -> str | None:
        """Read an SGD variable (``! U1 getvar``), e.g. ``device.host_status`` or ``media.type``."""
        text = await self._request(sgd_get(name), "line", timeout)
        return parse_sgd_value(text) if text is not None else None

    async def _send_sgd_isolated(self, data: bytes, timeout: float) -> bool:
        """Send an SGD action through a temporary TCP session, leaving the status socket untouched."""
        writer = None
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(self.ip, self.port), timeout=min(timeout, 3.0))
            writer.write(data)
            await asyncio.wait_for(writer.drain(), timeout=min(timeout, DRAIN_TIMEOUT))
            return True
        except (OSError, asyncio.TimeoutError):
            return False
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass

    async def _get_variable_isolated(self, name: str, timeout: float) -> str | None:
        """Read one scalar SGD value over a temporary connection.

        Some Link-OS firmware sends quoted SGD replies without a line terminator. The shared
        stream parser handles that framing, while a separate socket avoids an RFID read action
        stalling the persistent status-polling connection.
        """
        reader = None
        writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.ip, self.port), timeout=min(timeout, 3.0)
            )
            writer.write(sgd_get(name))
            await asyncio.wait_for(writer.drain(), timeout=min(timeout, DRAIN_TIMEOUT))
            buffer = bytearray()
            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    return None
                data = await asyncio.wait_for(reader.read(4096), timeout=remaining)
                if not data:
                    return None
                buffer.extend(data)
                for kind, text in extract_messages(buffer):
                    if kind == "line":
                        return parse_sgd_value(text)
        except (OSError, asyncio.TimeoutError):
            return None
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass

    async def set_variable(self, name: str, value: Any) -> bool:
        """Write an SGD variable (``! U1 setvar``). The printer does not answer, so this only confirms the send."""
        return await self._send(sgd_set(name, value))

    async def read_rfid(
        self,
        areas: tuple[str, ...] | list[str] | str = ("epc",),
        option: str = "NO",
        timeout: float = 10.0,
    ) -> dict[str, Any] | None:
        """Read tag memory using a ZPL format and return values through ``^HV``.

        The printer feeds one label while executing ``^RFR``. ``option`` exists for API
        compatibility with other printers. Only requested areas are returned; ``error``
        is ``True`` if a requested area produced no value. Returns ``None`` if the printer
        does not answer before ``timeout``.
        """
        selected = normalize_areas(areas)
        job = build_read_format(selected)
        result = await self._request(f"{job}\r\n".encode("ascii"), "rfid", timeout, areas=selected)
        if result is None:
            return None
        tag: dict[str, Any] = {area: result.get(area) or None for area in selected}
        tag["error"] = any(tag[area] is None for area in selected)
        return tag

    async def read_unique_rfid_serial(self, timeout: float = 10.0) -> dict[str, Any] | None:
        """Read the ``^RU`` hexadecimal serial derived from TID (not the full TID).

        The format returns the generated 38-bit serial to the host and does not
        write EPC memory. As a ZPL label format, it can advance the media.
        """
        job = build_ru_serial_format()
        result = await self._request(f"{job}\r\n".encode("ascii"), "rfid", timeout, areas=("serial",))
        if result is None:
            return None
        serial = result.get("serial") or None
        return {"serial": serial, "error": serial is None}

    async def get_rfid_power(self, timeout: float = 2.0) -> dict[str, str | None]:
        """RFID antenna power in dBm: ``{"read": ..., "write": ...}`` (``rfid.reader_1.power.*``)."""
        return {
            "read": await self.get_variable("rfid.reader_1.power.read", timeout),
            "write": await self.get_variable("rfid.reader_1.power.write", timeout),
        }

    async def set_rfid_power(self, read_dbm: int, write_dbm: int | None = None) -> bool:
        """Antenna power in dBm (0 to 30). ``write_dbm`` defaults to ``read_dbm``."""
        write_dbm = read_dbm if write_dbm is None else write_dbm
        low, high = RFID_POWER_RANGE
        for value in (read_dbm, write_dbm):
            if not low <= int(value) <= high:
                raise ValueError(f"RFID power must be between {low} and {high} dBm")
        ok = await self.set_variable("rfid.reader_1.power.read", int(read_dbm))
        return ok and await self.set_variable("rfid.reader_1.power.write", int(write_dbm))

    # ------------------------------------------------------------------ #
    # Printer control
    # ------------------------------------------------------------------ #
    async def pause(self) -> bool:
        """Pause printing (``~PP``)."""
        return await self._send(command(PAUSE))

    async def resume(self) -> bool:
        """Resume printing (``~PS``), e.g. after an RFID failure paused the printer."""
        return await self._send(command(RESUME))

    async def cancel_print(self) -> bool:
        """Cancel every format in the buffer and the one being printed (``~JA``)."""
        ok = await self._send(command(CANCEL_ALL))
        if ok and self._print_sent:
            self._reset_print_tracking()
        return ok

    async def feed(self) -> bool:
        """Feed one blank label (``~PH``)."""
        return await self._send(command(FEED))

    async def set_backfeed_sequence(self, value: str | int) -> bool:
        """Configure automatic media backfeed (``~JS``); this does not rewind immediately."""
        return await self._send(backfeed_sequence(value))

    async def calibrate(self) -> bool:
        """Media calibration (``~JC``)."""
        return await self._send(command(CALIBRATE_MEDIA))

    async def calibrate_rfid(self) -> bool:
        """RFID tag calibration for the loaded media (``^HR``). Takes a few labels."""
        return await self._send(CALIBRATE_RFID.encode("ascii") + b"\r\n")

    async def print_config_label(self) -> bool:
        """Print the configuration label (``~WC``)."""
        return await self._send(command(PRINT_CONFIG_LABEL))

    async def restart(self) -> bool:
        """Restart the printer (``~JR``). The connection drops and is re-established automatically."""
        return await self._send(command(RESTART))
