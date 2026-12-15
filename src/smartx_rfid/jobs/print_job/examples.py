"""How to call the print job API. Every ``example_*`` function is small, self contained and meant to be read.

Setup (once, at application start)::

    devices = DeviceManager(devices_path="devices", event_func=on_event)   # event_func keeps working
    jobs = PrintJobManager(devices, listener=on_job_event)                 # observes the same events
    asyncio.create_task(devices.connect_devices())

Then ``await example_gtin_range(jobs, "zebra")`` (or copy the body). The functions that read or print need a
connected printer; :func:`example_preview` and :func:`example_serializers` work offline.

Template: ``{name}`` is replaced by the value of each label. ``{epc}`` (written on the tag), ``{index}`` and
``{total}`` always exist when the method provides them; ``fields=`` adds values shared by every label.

A runnable interactive version lives in ``examples/jobs/print_job_suitcase.py``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .errors import PrintJobError
from .manager import PrintJobManager
from .models import ItemStatus, PrintJob, PrintJobEvent
from .serializers import GtinSerializer, SplitSerializer, serial_from_tid
from .template import PrintTemplate

# EPC written on the tag with 3 attempts (then the printer pauses), plus two printed lines.
TEMPLATE_RFID = PrintTemplate(
    "^XA^RS8,,,3,P^RFW,H,,,A^FD{epc}^FS"
    "^FO30,30^A0N,30,30^FD{description}^FS"
    "^FO30,70^A0N,25,25^FDSerial {serial}  ({index}/{total})^FS"
    "^XZ"
)
# Text only, no RFID.
TEMPLATE_TEXT = PrintTemplate("^XA^FO30,30^A0N,30,30^FD{sku} - {color}^FS^FO30,70^A0N,25,25^FD{index}/{total}^FS^XZ")

GTIN = "7891234567895"


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #
def on_job_event(job: PrintJob, event_type: str, data: dict[str, Any]) -> None:
    """Listener ``(job, event_type, data)``; sync or async functions are accepted.

    ``PrintJobManager(devices, listener=on_job_event)`` or ``jobs.add_listener(on_job_event)``.
    """
    if event_type == PrintJobEvent.JOB_QUEUED:
        print(f"job {job.id[:8]} queued: {job.total} labels")
    elif event_type == PrintJobEvent.ITEM_SENT:
        print(f"job {job.id[:8]} label {data['index']} sent to the printer")
    elif event_type == PrintJobEvent.ITEM_SUCCESS:
        print(f"job {job.id[:8]} label {data['index']}/{job.total} printed")
    elif event_type == PrintJobEvent.ITEM_ERROR:
        print(f"job {job.id[:8]} label {data['index']} failed: {data['error']}")
    elif event_type == PrintJobEvent.JOB_FINISHED:
        print(f"job {job.id[:8]} finished: {job.status.value} ({job.succeeded}/{job.total})")


# --------------------------------------------------------------------------- #
# Creating jobs
# --------------------------------------------------------------------------- #
async def example_preview(jobs: PrintJobManager) -> list[str]:
    """Render labels without a printer (also validates the template and the values)."""
    return jobs.preview(
        TEMPLATE_TEXT,
        rows=[{"sku": "SHIRT-01", "color": "blue"}, {"sku": "SHIRT-02", "color": "red"}],
    )


def example_serializers() -> dict[str, str]:
    """EPC serializers work alone, without a printer."""
    return {
        "gtin": GtinSerializer(GTIN)(1),  # SGTIN-96 EPC (24 hex characters)
        "split": SplitSerializer("12345", 12)(678),  # 000000012345000000000678
        "serial_from_tid": serial_from_tid("E280119020006BF18B92032A"),  # 188736049667
    }


async def example_copies(jobs: PrintJobManager, printer: str) -> PrintJob:
    """The same label N times. ``wait=True`` returns only when everything was printed (or failed)."""
    return await jobs.print_copies(printer, TEMPLATE_TEXT, 3, fields={"sku": "SHIRT-01", "color": "blue"}, wait=True)


async def example_rows(jobs: PrintJobManager, printer: str) -> PrintJob:
    """One label per dict; ``fields`` are shared, a key in the row overrides the field."""
    rows = [{"sku": "SHIRT-01", "color": "blue"}, {"sku": "SHIRT-02", "color": "red", "index": 99}]
    return await jobs.print_rows(printer, TEMPLATE_TEXT, rows)


async def example_epcs(jobs: PrintJobManager, printer: str) -> PrintJob:
    """Explicit EPCs (hex, any case)."""
    return await jobs.print_epcs(
        printer,
        TEMPLATE_RFID,
        ["E2000000000000000000000A", "e2000000000000000000000b"],
        fields={"description": "EPC list", "serial": "-"},
    )


async def example_epc_range(jobs: PrintJobManager, printer: str) -> PrintJob:
    """Consecutive EPCs: ``count=`` labels or ``end_epc=`` (inclusive), ``step=`` between them."""
    return await jobs.print_epc_range(
        printer, TEMPLATE_RFID, "E2000000000000000000000A", count=10, fields={"description": "EPC range", "serial": "-"}
    )


async def example_gtin(jobs: PrintJobManager, printer: str) -> PrintJob:
    """EPC SGTIN-96 from the GTIN and a list of serials."""
    return await jobs.print_gtin(printer, TEMPLATE_RFID, GTIN, [1, 2, 3], fields={"description": "GTIN list"})


async def example_gtin_range(jobs: PrintJobManager, printer: str) -> PrintJob:
    """SGTIN-96 for consecutive serials. ``metadata`` is kept on the job (order number, user, ...)."""
    return await jobs.print_gtin_range(
        printer,
        TEMPLATE_RFID,
        GTIN,
        100,
        end_serial=150,
        fields={"description": "GTIN range"},
        metadata={"order": "PO-1234"},
    )


async def example_split(jobs: PrintJobManager, printer: str) -> PrintJob:
    """EPC = product code + serial, padded to 24 hex characters."""
    return await jobs.print_split(printer, TEMPLATE_RFID, "12345", [678, 679], fields={"description": "Split list"})


async def example_split_range(jobs: PrintJobManager, printer: str) -> PrintJob:
    """Same as above for consecutive serials; ``product_code_length`` is how many characters the code takes."""
    return await jobs.print_split_range(
        printer, TEMPLATE_RFID, "12345", 1, count=20, product_code_length=12, fields={"description": "Split range"}
    )


async def example_known_tids(jobs: PrintJobManager, printer: str) -> PrintJob:
    """TIDs you already have (database, file): the serial comes from the TID, the EPC from the serializer."""
    return await jobs.print_from_tids(
        printer,
        TEMPLATE_RFID,
        ["E280119020006BF18B92032A", "E280119020006BF18B92133A"],
        serializer=GtinSerializer(GTIN),
        fields={"description": "From TIDs"},
    )


async def example_read_tids(jobs: PrintJobManager, printer: str) -> PrintJob:
    """Read the TID of the tags with the printer, then print (the reads happen BEFORE queueing).

    If any read fails nothing is printed and ``TidReadError`` is raised. On Zebra each read feeds one label.
    """
    return await jobs.print_from_tid(
        printer, TEMPLATE_RFID, quantity=2, serializer=GtinSerializer(GTIN), fields={"description": "From TID"}
    )


# --------------------------------------------------------------------------- #
# Following and getting jobs
# --------------------------------------------------------------------------- #
async def example_follow_job(jobs: PrintJobManager, printer: str) -> None:
    """Start without waiting, do other things, then wait with a timeout and read the outcome."""
    job = await jobs.print_copies(printer, TEMPLATE_TEXT, 5, fields={"sku": "SHIRT-01", "color": "blue"})
    print(job.status, job.total)  # JobStatus.QUEUED 5
    try:
        await job.wait(timeout=120)  # raises TimeoutError, the job keeps running
    except TimeoutError:
        print("still printing:", job.succeeded, "of", job.total)
        return
    print(job.status)  # JobStatus.COMPLETED | PARTIAL | FAILED | CANCELLED
    for number, reason in job.errors:  # labels that failed: [(index, message), ...]
        print(f"label {number}: {reason}")


def example_get_jobs(jobs: PrintJobManager, printer: str | None = None) -> dict[str, Any]:
    """Look jobs up later (finished ones are kept up to ``max_history``)."""
    active = jobs.list_jobs(active_only=True)  # not finished yet
    of_printer = jobs.list_jobs(printer) if printer else jobs.list_jobs()  # oldest first
    last = of_printer[-1] if of_printer else None
    return {
        "active": [job.id for job in active],
        "all": [job.to_dict(include_items=False) for job in of_printer],  # JSON friendly summaries
        "last_with_labels": last.to_dict() if last else None,  # includes one entry per label
        "same_job_by_id": jobs.get_job(last.id) if last else None,  # None when unknown or pruned
        "printed_labels_of_last": [i.values.get("epc") for i in last.items if i.status is ItemStatus.SUCCESS]
        if last
        else [],
    }


def example_cancel(jobs: PrintJobManager, printer: str) -> int:
    """Drop what is still waiting in the printer queue. The label already in the printer cannot be recalled."""
    return jobs.cancel_queue(printer)


async def example_handle_errors(jobs: PrintJobManager, printer: str) -> None:
    """Invalid input raises before anything is queued: ``PrintJobError`` is the base of all of them.

    ``PrintJobValidationError`` (also a ``ValueError``), ``TemplateError``, ``SerializationError``,
    ``PrinterUnavailableError`` and ``TidReadError``.
    """
    try:
        await jobs.print_gtin_range(printer, TEMPLATE_RFID, GTIN, 1, count=5)  # {description} is missing
    except PrintJobError as error:
        logging.error("Nothing was printed: %s: %s", type(error).__name__, error)


async def run_offline_examples(jobs: PrintJobManager) -> None:
    """Quick check of the templates and serializers without a printer."""
    for zpl in await example_preview(jobs):
        print(zpl)
    print(example_serializers())


if __name__ == "__main__":  # python -m smartx_rfid.jobs.print_job.examples
    from smartx_rfid.devices import DeviceManager

    async def _main() -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            await run_offline_examples(PrintJobManager(DeviceManager(devices_path=tmp)))

    asyncio.run(_main())
