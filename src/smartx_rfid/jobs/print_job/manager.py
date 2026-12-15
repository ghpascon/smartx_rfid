"""High level print jobs on top of :class:`~smartx_rfid.devices.DeviceManager`.

``PrintJobManager`` receives the device manager and offers one method per way of building the labels:

=================================  ===================================================================
``print_copies``                   the same label N times
``print_rows``                     one dict of variables per label (most generic)
``print_epcs``                     a list of EPCs
``print_epc_range``                hex EPCs from a start to an end (or a count)
``print_gtin`` / ``_range``        SGTIN-96 EPCs from a GTIN and a list / range of serials
``print_split`` / ``_range``       split EPCs (``product_code + serial``) from a list / range of serials
``print_from_tid``                 reads the TID of each tag in the printer, derives the serial (and the EPC)
``print_from_tids``                same, with TIDs you already have (no read)
``preview``                        renders the labels without any printer
=================================  ===================================================================

Everything is validated **before** the first byte is sent: printer state, template variables, serialization and
TID reads. A rejected request raises (see :mod:`.errors`) and prints nothing. Once accepted, the labels go to the
printer print queue and the returned :class:`PrintJob` follows them through the device events
(``print_sent``, ``print_success``, ``print_error``, ``print_sent_error``).

The manager observes events through ``DeviceManager.add_event_listener``; the ``event_func`` given to the device
manager keeps receiving every event untouched.

Template variables available in every label: ``{index}`` and ``{total}`` plus the ``fields`` you pass and the
per-label values (``{epc}``, ``{serial}``, ``{tid}`` depending on the method).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from typing import Any, Callable, Iterable, Mapping, Sequence

from .errors import (
    PrinterUnavailableError,
    PrintJobValidationError,
    SerializationError,
    TidReadError,
)
from .models import ItemStatus, PrintItem, PrintJob, PrintJobEvent
from .serializers import (
    EpcSerializer,
    GtinSerializer,
    SplitSerializer,
    epc_sequence,
    normalize_epc,
    normalize_tid,
    serial_from_tid,
    serial_sequence,
)
from .template import PrintTemplate, ensure_template

JobListener = Callable[[PrintJob, str, dict], Any]

MAX_ITEMS = 10_000
_PRINT_RESULT_EVENTS = ("print_sent", "print_success", "print_error", "print_sent_error")


class PrintJobManager:
    """Create, validate, queue and track print jobs for the printers of a ``DeviceManager``.

    Args:
        device_manager: The :class:`DeviceManager` that owns the printers.
        listener: Optional ``listener(job, event_type, data)`` called for every :class:`PrintJobEvent`
            (sync or async). More can be added with :meth:`add_listener`.
        max_history: Finished jobs kept in memory for :meth:`get_job` / :meth:`list_jobs`.
        read_timeout: Seconds to wait for each TID read.
        read_attempts: Tries per TID read before giving up.
    """

    def __init__(
        self,
        device_manager,
        listener: JobListener | None = None,
        *,
        max_history: int = 200,
        read_timeout: float = 20.0,
        read_attempts: int = 2,
    ):
        self.device_manager = device_manager
        self.max_history = max_history
        self.read_timeout = read_timeout
        self.read_attempts = max(1, read_attempts)
        self._listeners: list[JobListener] = [listener] if listener else []
        self._jobs: dict[str, PrintJob] = {}
        self._by_print_id: dict[str, tuple[PrintJob, PrintItem]] = {}
        device_manager.add_event_listener(self.handle_event)

    def close(self) -> None:
        """Stop observing the device manager (running jobs keep their last status)."""
        self.device_manager.remove_event_listener(self.handle_event)

    # ------------------------------------------------------------------ #
    # Listeners and queries
    # ------------------------------------------------------------------ #
    def add_listener(self, listener: JobListener) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_listener(self, listener: JobListener) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def get_job(self, job_id: str) -> PrintJob | None:
        return self._jobs.get(job_id)

    def list_jobs(self, device_name: str | None = None, active_only: bool = False) -> list[PrintJob]:
        """Known jobs, oldest first."""
        return [
            job
            for job in self._jobs.values()
            if (device_name is None or job.device_name == device_name) and not (active_only and job.is_finished)
        ]

    def preview(
        self,
        template: "str | PrintTemplate",
        rows: Sequence[Mapping[str, Any]],
        fields: Mapping[str, Any] | None = None,
    ) -> list[str]:
        """Render the labels exactly as they would be sent, without touching any printer."""
        return [item.payload for item in self._build_items(ensure_template(template), rows, fields)]

    # ------------------------------------------------------------------ #
    # Generic
    # ------------------------------------------------------------------ #
    async def print_rows(
        self,
        device_name: str,
        template: "str | PrintTemplate",
        rows: Sequence[Mapping[str, Any]],
        *,
        fields: Mapping[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> PrintJob:
        """One label per row; each row is a dict with the variables of that label."""
        self._require_printer(device_name)
        items = self._build_items(ensure_template(template), rows, fields)
        return await self._submit(device_name, template, items, metadata, wait, timeout)

    async def print_copies(
        self,
        device_name: str,
        template: "str | PrintTemplate",
        quantity: int = 1,
        *,
        fields: Mapping[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> PrintJob:
        """The same label ``quantity`` times (``{index}`` and ``{total}`` still change)."""
        if quantity < 1:
            raise PrintJobValidationError("quantity must be >= 1")
        return await self.print_rows(
            device_name, template, [{}] * quantity, fields=fields, metadata=metadata, wait=wait, timeout=timeout
        )

    # ------------------------------------------------------------------ #
    # EPC lists and ranges
    # ------------------------------------------------------------------ #
    async def print_epcs(
        self,
        device_name: str,
        template: "str | PrintTemplate",
        epcs: Iterable[str],
        *,
        fields: Mapping[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> PrintJob:
        """One label per EPC (``{epc}``)."""
        rows = [{"epc": normalize_epc(epc)} for epc in epcs]
        return await self.print_rows(
            device_name, template, rows, fields=fields, metadata=metadata, wait=wait, timeout=timeout
        )

    async def print_epc_range(
        self,
        device_name: str,
        template: "str | PrintTemplate",
        start_epc: str,
        *,
        end_epc: str | None = None,
        count: int | None = None,
        step: int = 1,
        fields: Mapping[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> PrintJob:
        """Consecutive EPCs from ``start_epc`` to ``end_epc`` (inclusive) or for ``count`` labels."""
        epcs = epc_sequence(start_epc, end_epc=end_epc, count=count, step=step)
        return await self.print_epcs(
            device_name, template, epcs, fields=fields, metadata=metadata, wait=wait, timeout=timeout
        )

    # ------------------------------------------------------------------ #
    # GTIN (SGTIN-96)
    # ------------------------------------------------------------------ #
    async def print_gtin(
        self,
        device_name: str,
        template: "str | PrintTemplate",
        gtin: str,
        serials: Iterable[int | str],
        *,
        fields: Mapping[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> PrintJob:
        """One label per serial, EPC serialized as SGTIN-96 (``{epc}``, ``{serial}``, ``{gtin}``)."""
        return await self._print_serialized(
            device_name,
            template,
            GtinSerializer(gtin),
            serials,
            {"gtin": gtin},
            fields,
            metadata,
            wait,
            timeout,
        )

    async def print_gtin_range(
        self,
        device_name: str,
        template: "str | PrintTemplate",
        gtin: str,
        start_serial: int | str,
        *,
        end_serial: int | str | None = None,
        count: int | None = None,
        step: int = 1,
        fields: Mapping[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> PrintJob:
        """SGTIN-96 labels for consecutive serials from ``start_serial`` to ``end_serial`` (inclusive) or ``count``."""
        serials = serial_sequence(start_serial, end_serial=end_serial, count=count, step=step)
        return await self.print_gtin(
            device_name, template, gtin, serials, fields=fields, metadata=metadata, wait=wait, timeout=timeout
        )

    # ------------------------------------------------------------------ #
    # Split (product_code + serial)
    # ------------------------------------------------------------------ #
    async def print_split(
        self,
        device_name: str,
        template: "str | PrintTemplate",
        product_code: str,
        serials: Iterable[int | str],
        *,
        product_code_length: int = 12,
        fields: Mapping[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> PrintJob:
        """One label per serial, EPC = ``product_code`` + serial padded to 24 hex characters."""
        return await self._print_serialized(
            device_name,
            template,
            SplitSerializer(product_code, product_code_length),
            serials,
            {"product_code": product_code},
            fields,
            metadata,
            wait,
            timeout,
        )

    async def print_split_range(
        self,
        device_name: str,
        template: "str | PrintTemplate",
        product_code: str,
        start_serial: int | str,
        *,
        end_serial: int | str | None = None,
        count: int | None = None,
        step: int = 1,
        product_code_length: int = 12,
        fields: Mapping[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> PrintJob:
        """Split EPCs for consecutive serials from ``start_serial`` to ``end_serial`` (inclusive) or ``count``."""
        serials = serial_sequence(start_serial, end_serial=end_serial, count=count, step=step)
        return await self.print_split(
            device_name,
            template,
            product_code,
            serials,
            product_code_length=product_code_length,
            fields=fields,
            metadata=metadata,
            wait=wait,
            timeout=timeout,
        )

    # ------------------------------------------------------------------ #
    # TID
    # ------------------------------------------------------------------ #
    async def print_from_tid(
        self,
        device_name: str,
        template: "str | PrintTemplate",
        *,
        quantity: int = 1,
        serializer: EpcSerializer | None = None,
        fields: Mapping[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> PrintJob:
        """Read the TID of ``quantity`` tags with the printer, derive their serials and print.

        The printer must support ``read_rfid`` and every read must succeed (and return a different tag) before
        anything is queued; otherwise :class:`TidReadError` is raised and nothing is printed. Variables per label:
        ``{tid}``, ``{serial}`` (decimal, from the TID) and ``{epc}`` when a ``serializer``
        (:class:`GtinSerializer`, :class:`SplitSerializer` or any ``serial -> epc`` callable) is given.

        Note: on printers that feed a label to read (Zebra ZPL) each read consumes one label.
        """
        if quantity < 1:
            raise PrintJobValidationError("quantity must be >= 1")
        self._require_printer(device_name, needs_read=True)
        tids = await self._read_tids(device_name, quantity)
        return await self.print_from_tids(
            device_name,
            template,
            tids,
            serializer=serializer,
            fields=fields,
            metadata=metadata,
            wait=wait,
            timeout=timeout,
        )

    async def print_from_tids(
        self,
        device_name: str,
        template: "str | PrintTemplate",
        tids: Iterable[str],
        *,
        serializer: EpcSerializer | None = None,
        fields: Mapping[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
    ) -> PrintJob:
        """Like :meth:`print_from_tid` with TIDs you already have (no tag is read)."""
        rows = []
        for tid in tids:
            tid = normalize_tid(tid)
            serial = serial_from_tid(tid)
            row: dict[str, Any] = {"tid": tid, "serial": serial}
            if serializer is not None:
                row["epc"] = normalize_epc(serializer(serial))
            rows.append(row)
        return await self.print_rows(
            device_name, template, rows, fields=fields, metadata=metadata, wait=wait, timeout=timeout
        )

    # ------------------------------------------------------------------ #
    # Control
    # ------------------------------------------------------------------ #
    def cancel_queue(self, device_name: str) -> int:
        """Drop everything still waiting in the printer queue and mark those labels ``cancelled``.

        A label already handed to the printer cannot be recalled. Returns how many labels were dropped.
        """
        dropped = self.device_manager.clear_print_queue(device_name)
        if dropped is False:
            raise PrinterUnavailableError(f"Device '{device_name}' does not support clearing the print queue")
        if not dropped:
            return 0
        # The queue is FIFO and the label in flight already left it, so the dropped ones are the last queued.
        queued = [
            (job, item)
            for job in self._jobs.values()
            if job.device_name == device_name
            for item in job.items
            if item.status is ItemStatus.QUEUED
        ]
        touched: dict[str, PrintJob] = {}
        for job, item in queued[-dropped:]:
            item.status = ItemStatus.CANCELLED
            self._by_print_id.pop(item.print_id or "", None)
            touched[job.id] = job
        for job in touched.values():
            self._after_change(job)
        return dropped

    # ------------------------------------------------------------------ #
    # Events (called by DeviceManager for every device event)
    # ------------------------------------------------------------------ #
    def handle_event(self, device: Any, event_type: str, event_data: Any = None) -> None:
        """Update jobs from device events. Never raises: it must not disturb the device manager."""
        try:
            if event_type in _PRINT_RESULT_EVENTS and isinstance(event_data, dict):
                self._on_print_event(event_type, event_data)
            elif event_type == "connection" and event_data is False:
                name = device.get("name") if isinstance(device, dict) else str(device)
                self._on_disconnected(name)
        except Exception:
            logging.exception("PrintJobManager failed to handle event '%s'", event_type)

    def _on_print_event(self, event_type: str, data: dict) -> None:
        entry = self._by_print_id.get(data.get("id"))
        if entry is None:
            return  # a print that does not belong to any job
        job, item = entry
        extra = {k: v for k, v in data.items() if k not in ("id", "error")}
        item.info.update(extra)

        if event_type == "print_sent":
            item.status = ItemStatus.SENT
            self._emit(job, PrintJobEvent.ITEM_SENT, self._item_data(item))
        elif event_type == "print_success":
            item.status = ItemStatus.SUCCESS
            self._by_print_id.pop(item.print_id, None)
            self._emit(job, PrintJobEvent.ITEM_SUCCESS, self._item_data(item))
        else:  # print_error / print_sent_error
            item.status = ItemStatus.ERROR
            item.error = str(data.get("error") or event_type)
            self._by_print_id.pop(item.print_id, None)
            self._emit(job, PrintJobEvent.ITEM_ERROR, self._item_data(item))
        self._after_change(job)

    def _on_disconnected(self, device_name: str) -> None:
        """A label already sent will never be confirmed once the connection drops."""
        for job in self.list_jobs(device_name, active_only=True):
            changed = False
            for item in job.items:
                if item.status is ItemStatus.SENT:
                    item.status = ItemStatus.ERROR
                    item.error = "Printer disconnected before confirming the label"
                    self._by_print_id.pop(item.print_id or "", None)
                    self._emit(job, PrintJobEvent.ITEM_ERROR, self._item_data(item))
                    changed = True
            if changed:
                self._after_change(job)

    def _after_change(self, job: PrintJob) -> None:
        if job.refresh():
            self._emit(job, PrintJobEvent.JOB_FINISHED, job.to_dict(include_items=False))
            self._prune()

    @staticmethod
    def _item_data(item: PrintItem) -> dict[str, Any]:
        return {**item.to_dict(), "info": dict(item.info)}

    def _emit(self, job: PrintJob, event_type: str, data: dict) -> None:
        for listener in list(self._listeners):
            try:
                result = listener(job, event_type, data)
                if inspect.isawaitable(result):
                    asyncio.ensure_future(self._await_listener(result))
            except Exception:
                logging.exception("Print job listener failed on '%s'", event_type)

    @staticmethod
    async def _await_listener(awaitable) -> None:
        try:
            await awaitable
        except Exception:
            logging.exception("Async print job listener failed")

    def _prune(self) -> None:
        finished = [job_id for job_id, job in self._jobs.items() if job.is_finished]
        for job_id in finished[: max(0, len(finished) - self.max_history)]:
            del self._jobs[job_id]

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #
    def _require_printer(self, device_name: str, needs_read: bool = False):
        device = self.device_manager.get_device(device_name)
        if device is None:
            raise PrinterUnavailableError(f"Device '{device_name}' not found")
        if str(getattr(device, "device_type", "")).lower() != "printer":
            raise PrinterUnavailableError(f"Device '{device_name}' is not a printer")
        if not getattr(device, "is_connected", False):
            raise PrinterUnavailableError(f"Printer '{device_name}' is not connected")
        if not callable(getattr(device, "add_to_print_queue", None)):
            raise PrinterUnavailableError(f"Printer '{device_name}' does not support a print queue")
        if needs_read and not callable(getattr(device, "read_rfid", None)):
            raise PrinterUnavailableError(f"Printer '{device_name}' cannot read RFID tags")
        return device

    @staticmethod
    def _build_items(
        template: PrintTemplate,
        rows: Sequence[Mapping[str, Any]],
        fields: Mapping[str, Any] | None,
    ) -> list[PrintItem]:
        rows = list(rows)
        if not rows:
            raise PrintJobValidationError("A print job needs at least one label")
        if len(rows) > MAX_ITEMS:
            raise PrintJobValidationError(f"A print job can have at most {MAX_ITEMS} labels (got {len(rows)})")
        items = []
        for index, row in enumerate(rows, start=1):
            values = {"index": index, "total": len(rows), **(fields or {}), **row}
            items.append(PrintItem(index=index, values=values, payload=template.render(values)))
        return items

    async def _print_serialized(
        self,
        device_name: str,
        template,
        serializer: EpcSerializer,
        serials: Iterable[int | str],
        extra: dict[str, Any],
        fields: Mapping[str, Any] | None,
        metadata: dict[str, Any] | None,
        wait: bool,
        timeout: float | None,
    ) -> PrintJob:
        rows = [{**extra, "serial": str(serial), "epc": normalize_epc(serializer(serial))} for serial in serials]
        return await self.print_rows(
            device_name, template, rows, fields=fields, metadata=metadata, wait=wait, timeout=timeout
        )

    async def _read_tids(self, device_name: str, quantity: int) -> list[str]:
        tids: list[str] = []
        for number in range(1, quantity + 1):
            tid = await self._read_one_tid(device_name, number, quantity)
            if tid in tids:
                raise TidReadError(
                    f"Read {number}/{quantity} returned the same tag twice (TID {tid}); the label did not advance"
                )
            tids.append(tid)
        return tids

    async def _read_one_tid(self, device_name: str, number: int, quantity: int) -> str:
        reason = "no reply"
        for _ in range(self.read_attempts):
            try:
                ok, tag = await asyncio.wait_for(
                    self.device_manager.read_rfid(device_name, ("tid",)), timeout=self.read_timeout
                )
            except asyncio.TimeoutError:
                reason = f"timed out after {self.read_timeout}s"
                continue
            if not ok:
                reason = str(tag)
                continue
            tid = tag.get("tid") if isinstance(tag, dict) else None
            if tid:
                try:
                    return normalize_tid(tid)
                except SerializationError as e:
                    reason = str(e)
                    continue
            reason = "no tag found in front of the antenna"
        raise TidReadError(f"Could not read TID {number}/{quantity} on '{device_name}': {reason}")

    async def _submit(
        self,
        device_name: str,
        template,
        items: list[PrintItem],
        metadata: dict[str, Any] | None,
        wait: bool,
        timeout: float | None,
    ) -> PrintJob:
        job = PrintJob(
            id=uuid.uuid4().hex,
            device_name=device_name,
            template=ensure_template(template).text,
            items=items,
            metadata=dict(metadata or {}),
        )
        ids = self.device_manager.add_to_print_queue(device_name, [item.payload for item in items])
        if not isinstance(ids, list) or len(ids) != len(items):
            raise PrinterUnavailableError(f"Printer '{device_name}' did not accept the labels")

        # Registered synchronously, right after queuing, so no printer event can be missed.
        for item, print_id in zip(items, ids):
            item.print_id = print_id
            item.status = ItemStatus.QUEUED
            self._by_print_id[print_id] = (job, item)
        self._jobs[job.id] = job
        job.refresh()
        self._emit(job, PrintJobEvent.JOB_QUEUED, job.to_dict(include_items=False))
        logging.info("Print job %s queued on '%s' (%d label(s))", job.id[:8], device_name, len(items))

        if wait:
            await job.wait(timeout)
        return job
