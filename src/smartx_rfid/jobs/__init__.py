"""Jobs: batches of work that run on top of the devices (``smartx_rfid.jobs.print_job`` for label printing)."""

from . import print_job
from .print_job import PrintJob, PrintJobManager

__all__ = ["print_job", "PrintJobManager", "PrintJob"]
