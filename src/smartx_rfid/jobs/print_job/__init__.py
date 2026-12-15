"""Print jobs: batches of labels (EPC lists, ranges, GTIN/split serialization, TID based) for the printers of a
:class:`~smartx_rfid.devices.DeviceManager`.

    from smartx_rfid.jobs.print_job import PrintJobManager

    jobs = PrintJobManager(device_manager)
    job = await jobs.print_gtin_range("zebra", TEMPLATE, "7891234567895", 1, count=50, wait=True)
"""

from .errors import (
    PrinterUnavailableError,
    PrintJobError,
    PrintJobValidationError,
    SerializationError,
    TemplateError,
    TidReadError,
)
from .manager import PrintJobManager
from .models import ItemStatus, JobStatus, PrintItem, PrintJob, PrintJobEvent
from .serializers import (
    GtinSerializer,
    SplitSerializer,
    epc_sequence,
    normalize_epc,
    normalize_tid,
    serial_from_tid,
    serial_sequence,
)
from .template import PrintTemplate

__all__ = [
    "PrintJobManager",
    "PrintJob",
    "PrintItem",
    "PrintJobEvent",
    "JobStatus",
    "ItemStatus",
    "PrintTemplate",
    "GtinSerializer",
    "SplitSerializer",
    "epc_sequence",
    "serial_sequence",
    "serial_from_tid",
    "normalize_epc",
    "normalize_tid",
    "PrintJobError",
    "PrintJobValidationError",
    "TemplateError",
    "SerializationError",
    "PrinterUnavailableError",
    "TidReadError",
]
