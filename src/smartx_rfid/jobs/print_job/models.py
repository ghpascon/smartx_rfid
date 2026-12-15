"""Data model of a print job: the job, its items (one per label) and their statuses."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class ItemStatus(str, Enum):
    PENDING = "pending"  # created, not handed to the printer yet
    QUEUED = "queued"  # in the printer print queue
    SENT = "sent"  # data sent to the printer, waiting for the result
    SUCCESS = "success"
    ERROR = "error"
    CANCELLED = "cancelled"


class JobStatus(str, Enum):
    PENDING = "pending"
    QUEUED = "queued"
    PRINTING = "printing"
    COMPLETED = "completed"  # every label printed
    PARTIAL = "partial"  # some labels printed, some failed or were cancelled
    FAILED = "failed"  # no label printed
    CANCELLED = "cancelled"


_FINAL_ITEM = {ItemStatus.SUCCESS, ItemStatus.ERROR, ItemStatus.CANCELLED}


class PrintJobEvent:
    """Event names delivered to ``PrintJobManager`` listeners as ``listener(job, event_type, data)``."""

    JOB_QUEUED = "job_queued"
    ITEM_SENT = "item_sent"
    ITEM_SUCCESS = "item_success"
    ITEM_ERROR = "item_error"
    JOB_FINISHED = "job_finished"


@dataclass
class PrintItem:
    """One label of a job."""

    index: int  # 1-based position in the job
    values: dict[str, Any]  # variables used to render the template (epc, serial, tid, ...)
    payload: str  # rendered label data sent to the printer
    print_id: str | None = None  # id assigned by the printer driver (matches its events)
    status: ItemStatus = ItemStatus.PENDING
    error: str | None = None
    info: dict[str, Any] = field(default_factory=dict)  # extra data reported by the printer

    @property
    def is_final(self) -> bool:
        return self.status in _FINAL_ITEM

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "print_id": self.print_id,
            "status": self.status.value,
            "error": self.error,
            "values": {k: str(v) for k, v in self.values.items()},
        }


@dataclass
class PrintJob:
    """A batch of labels for one printer. Returned by every ``PrintJobManager.print_*`` method."""

    id: str
    device_name: str
    template: str
    items: list[PrintItem]
    metadata: dict[str, Any] = field(default_factory=dict)
    status: JobStatus = JobStatus.PENDING
    created_at: datetime = field(default_factory=datetime.now)
    finished_at: datetime | None = None
    _done: asyncio.Event = field(default_factory=asyncio.Event, init=False, repr=False, compare=False)

    # ---- counters ----
    @property
    def total(self) -> int:
        return len(self.items)

    def count(self, status: ItemStatus) -> int:
        return sum(1 for item in self.items if item.status is status)

    @property
    def succeeded(self) -> int:
        return self.count(ItemStatus.SUCCESS)

    @property
    def failed(self) -> int:
        return self.count(ItemStatus.ERROR)

    @property
    def is_finished(self) -> bool:
        return all(item.is_final for item in self.items)

    @property
    def errors(self) -> list[tuple[int, str]]:
        """``(index, message)`` of every failed label."""
        return [(item.index, item.error or "unknown error") for item in self.items if item.status is ItemStatus.ERROR]

    # ---- life cycle ----
    async def wait(self, timeout: float | None = None) -> "PrintJob":
        """Wait until every label has a final status. Raises ``TimeoutError`` after ``timeout`` seconds."""
        await asyncio.wait_for(self._done.wait(), timeout)
        return self

    def refresh(self) -> bool:
        """Recompute :attr:`status` from the items. Returns ``True`` when the job just finished."""
        if not self.is_finished:
            self._done.clear()
            self.finished_at = None
            started = any(item.status in (ItemStatus.SENT, *_FINAL_ITEM) for item in self.items)
            queued = any(item.status is ItemStatus.QUEUED for item in self.items)
            if started:
                self.status = JobStatus.PRINTING
            else:
                self.status = JobStatus.QUEUED if queued else JobStatus.PENDING
            return False

        already_finished = self._done.is_set()
        if self.succeeded == self.total:
            self.status = JobStatus.COMPLETED
        elif self.count(ItemStatus.CANCELLED) == self.total:
            self.status = JobStatus.CANCELLED
        elif self.succeeded == 0:
            self.status = JobStatus.FAILED
        else:
            self.status = JobStatus.PARTIAL
        self.finished_at = self.finished_at or datetime.now()
        self._done.set()
        return not already_finished

    def to_dict(self, include_items: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "device": self.device_name,
            "status": self.status.value,
            "total": self.total,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "created_at": self.created_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "metadata": dict(self.metadata),
        }
        if include_items:
            data["items"] = [item.to_dict() for item in self.items]
        return data
