import asyncio

import pytest

from smartx_rfid.devices import DeviceManager
from smartx_rfid.jobs.print_job import (
    GtinSerializer,
    ItemStatus,
    JobStatus,
    PrinterUnavailableError,
    PrintJobEvent,
    PrintJobManager,
    PrintJobValidationError,
    PrintTemplate,
    SerializationError,
    SplitSerializer,
    TemplateError,
    TidReadError,
    epc_sequence,
    serial_from_tid,
    serial_sequence,
)

TEMPLATE = "^XA^RFW,H,,,A^FD{epc}^FS^FO30,30^A0N,30,30^FD{description}^FS^XZ"
TID_A = "E280119020006BF18B92032A"  # serial 188736049667
TID_B = "E280119020006BF18B92133A"  # serial 188736049683


# --------------------------------------------------------------------------- #
# Template
# --------------------------------------------------------------------------- #
def test_template_renders_and_reports_fields():
    template = PrintTemplate("^FD{epc}^FS{index}/{total}")
    assert template.fields == {"epc", "index", "total"}
    assert template.render({"epc": "AA", "index": 1, "total": 3}) == "^FDAA^FS1/3"


def test_template_reports_every_missing_value():
    with pytest.raises(TemplateError, match="epc, serial"):
        PrintTemplate("{epc}{serial}{ok}").render({"ok": "1"})
    with pytest.raises(TemplateError):
        PrintTemplate("{epc}").render({"epc": None})


@pytest.mark.parametrize("bad", ["x^XZ", "a\nb", "esc\x1b", "nul\x00"])
def test_template_rejects_command_injection(bad):
    with pytest.raises(TemplateError):
        PrintTemplate("^FD{text}^FS").render({"text": bad})


def test_template_values_are_not_expanded_twice():
    assert PrintTemplate("{a}").render({"a": "{b}", "b": "X"}) == "{b}"


@pytest.mark.parametrize("bad", ["", "   ", None, 5])
def test_template_rejects_empty(bad):
    with pytest.raises(PrintJobValidationError):
        PrintTemplate(bad)


# --------------------------------------------------------------------------- #
# Serializers and sequences
# --------------------------------------------------------------------------- #
def test_gtin_serializer_matches_parser():
    assert GtinSerializer("7891234567895")(188736049667) == "3035E1A48837756BF18B9203"
    assert GtinSerializer("7891234567895")("188736049667") == "3035E1A48837756BF18B9203"


@pytest.mark.parametrize("gtin", ["", "123", "789123456789512", "78912A4567895"])
def test_gtin_serializer_rejects_bad_gtin(gtin):
    with pytest.raises(SerializationError):
        GtinSerializer(gtin)


@pytest.mark.parametrize("serial", ["abc", "-1", str(1 << 38), ""])
def test_gtin_serializer_rejects_bad_serial(serial):
    with pytest.raises(SerializationError):
        GtinSerializer("7891234567895")(serial)


def test_split_serializer():
    assert SplitSerializer("12345", 12)("678") == "000000012345000000000678"
    assert SplitSerializer("12345678", 8)(123456) == "123456780000000000123456"
    with pytest.raises(SerializationError):
        SplitSerializer("1234567890123", 12)
    with pytest.raises(SerializationError):
        SplitSerializer("XYZ", 12)
    with pytest.raises(SerializationError):
        SplitSerializer("123456789012", 12)("1234567890123")


def test_serial_from_tid():
    assert serial_from_tid(TID_A) == "188736049667"
    assert serial_from_tid(TID_A.lower()) == "188736049667"
    with pytest.raises(SerializationError):
        serial_from_tid("E280")


def test_epc_sequence_by_count_end_and_step():
    assert epc_sequence("E2000000000000000000000A", count=3) == [
        "E2000000000000000000000A",
        "E2000000000000000000000B",
        "E2000000000000000000000C",
    ]
    assert epc_sequence("AAAA0001", end_epc="AAAA0005", step=2) == ["AAAA0001", "AAAA0003", "AAAA0005"]
    assert epc_sequence("00FF", count=2) == ["00FF", "0100"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"start_epc": "AAAA0001"},  # neither end nor count
        {"start_epc": "AAAA0001", "end_epc": "AAAA0002", "count": 2},  # both
        {"start_epc": "AAAA0005", "end_epc": "AAAA0001"},  # end before start
        {"start_epc": "AAAA0001", "end_epc": "AAAA00FF01"},  # different length
        {"start_epc": "FFFF", "count": 2},  # overflow
        {"start_epc": "AAAA0001", "count": 0},
        {"start_epc": "AAAA0001", "count": 10_001},
        {"start_epc": "AAAA0001", "count": 2, "step": 0},
        {"start_epc": "XYZ1", "count": 2},
    ],
)
def test_epc_sequence_rejects_invalid(kwargs):
    with pytest.raises((PrintJobValidationError, SerializationError)):
        epc_sequence(**kwargs)


def test_serial_sequence():
    assert serial_sequence(10, count=3) == [10, 11, 12]
    assert serial_sequence("5", end_serial="9", step=2) == [5, 7, 9]
    with pytest.raises(PrintJobValidationError):
        serial_sequence("abc", count=2)
    with pytest.raises(PrintJobValidationError):
        serial_sequence(-1, count=2)


# --------------------------------------------------------------------------- #
# Manager with a fake printer
# --------------------------------------------------------------------------- #
class FakePrinter:
    """Minimal printer: queues payloads and lets the test emit the same events as the real drivers."""

    device_type = "printer"

    def __init__(self, name="zebra", tids=None):
        self.name = name
        self.is_connected = True
        self.serial_number = "SN1"
        self.on_event = lambda *args: None
        self.queue: list[tuple[str, str]] = []
        self.tids = list(tids or [])
        self.reads = 0

    def add_to_print_queue(self, zpl):
        jobs = zpl if isinstance(zpl, list) else [zpl]
        ids = [f"id{len(self.queue) + i}" for i in range(len(jobs))]
        self.queue.extend(zip(ids, jobs))
        return ids if isinstance(zpl, list) else ids[0]

    def clear_print_queue(self):
        dropped = len(self.queue)
        self.queue.clear()
        return dropped

    async def read_rfid(self, areas=("epc",), option="NO"):
        self.reads += 1
        if not self.tids:
            return {"tid": None, "error": True}
        tid = self.tids.pop(0)
        return None if tid is None else {"tid": tid, "error": False}

    def emit(self, event_type, data=None):
        self.on_event({"name": self.name, "serial_number": self.serial_number}, event_type, data)

    def finish_all(self):
        for print_id, _ in self.queue:
            self.emit("print_sent", {"id": print_id})
            self.emit("print_success", {"id": print_id})


@pytest.fixture
def setup(tmp_path):
    received = []
    manager = DeviceManager(devices_path=str(tmp_path), event_func=lambda *args: received.append(args))
    printer = FakePrinter()
    manager.devices.append(printer)
    jobs = PrintJobManager(manager)
    return manager, printer, jobs, received


@pytest.mark.asyncio
async def test_job_follows_device_events_and_device_manager_still_receives_them(setup):
    manager, printer, jobs, received = setup
    seen = []
    jobs.add_listener(lambda job, event, data: seen.append(event))

    job = await jobs.print_epcs("zebra", TEMPLATE, ["AAAA0001", "AAAA0002"], fields={"description": "Shirt"})

    assert job.status is JobStatus.QUEUED
    assert [p for _, p in printer.queue] == [
        "^XA^RFW,H,,,A^FDAAAA0001^FS^FO30,30^A0N,30,30^FDShirt^FS^XZ",
        "^XA^RFW,H,,,A^FDAAAA0002^FS^FO30,30^A0N,30,30^FDShirt^FS^XZ",
    ]
    assert [item.print_id for item in job.items] == ["id0", "id1"]

    printer.emit("print_sent", {"id": "id0"})
    assert job.items[0].status is ItemStatus.SENT and job.status is JobStatus.PRINTING
    printer.emit("print_success", {"id": "id0"})
    printer.emit("print_sent", {"id": "id1"})
    printer.emit("print_success", {"id": "id1"})

    assert job.status is JobStatus.COMPLETED and job.succeeded == 2 and job.is_finished
    assert (await job.wait(1)) is job
    assert seen == [
        PrintJobEvent.JOB_QUEUED,
        PrintJobEvent.ITEM_SENT,
        PrintJobEvent.ITEM_SUCCESS,
        PrintJobEvent.ITEM_SENT,
        PrintJobEvent.ITEM_SUCCESS,
        PrintJobEvent.JOB_FINISHED,
    ]
    # The event_func of the DeviceManager received every device event as before.
    assert [event for _, event, _ in received] == ["print_sent", "print_success", "print_sent", "print_success"]


@pytest.mark.asyncio
async def test_partial_and_failed_jobs(setup):
    _, printer, jobs, _ = setup
    job = await jobs.print_epcs("zebra", TEMPLATE, ["AAAA0001", "AAAA0002"], fields={"description": "x"})
    printer.emit("print_success", {"id": "id0"})
    printer.emit("print_error", {"id": "id1", "error": "paused", "errors": ["media out"]})
    assert job.status is JobStatus.PARTIAL
    assert job.errors == [(2, "paused")]
    assert job.items[1].info["errors"] == ["media out"]

    failed = await jobs.print_epcs("zebra", TEMPLATE, ["AAAA0003"], fields={"description": "x"})
    printer.emit("print_sent_error", {"id": failed.items[0].print_id, "error": "Failed to send print data."})
    assert failed.status is JobStatus.FAILED
    assert failed.errors == [(1, "Failed to send print data.")]


@pytest.mark.asyncio
async def test_wait_blocks_until_done_and_times_out(setup):
    _, printer, jobs, _ = setup
    job = await jobs.print_epcs("zebra", TEMPLATE, ["AAAA0001"], fields={"description": "x"})
    with pytest.raises(TimeoutError):
        await job.wait(0.05)
    asyncio.get_running_loop().call_later(0.05, printer.finish_all)
    await job.wait(2)
    assert job.status is JobStatus.COMPLETED


@pytest.mark.asyncio
async def test_events_of_other_prints_are_ignored(setup):
    _, printer, jobs, _ = setup
    job = await jobs.print_epcs("zebra", TEMPLATE, ["AAAA0001"], fields={"description": "x"})
    printer.emit("print_success", {"id": "not-ours"})
    printer.emit("print_success", "not a dict")
    printer.emit("status", "ready")
    assert job.status is JobStatus.QUEUED


@pytest.mark.asyncio
async def test_disconnect_fails_labels_waiting_for_confirmation(setup):
    _, printer, jobs, _ = setup
    job = await jobs.print_epcs("zebra", TEMPLATE, ["AAAA0001", "AAAA0002"], fields={"description": "x"})
    printer.emit("print_sent", {"id": "id0"})
    printer.emit("connection", False)
    assert job.items[0].status is ItemStatus.ERROR and "disconnected" in job.items[0].error
    assert job.items[1].status is ItemStatus.QUEUED  # still in the queue, prints after reconnecting


@pytest.mark.asyncio
async def test_validation_happens_before_anything_is_queued(setup):
    _, printer, jobs, _ = setup
    with pytest.raises(TemplateError):  # {description} missing
        await jobs.print_epcs("zebra", TEMPLATE, ["AAAA0001"])
    with pytest.raises(SerializationError):
        await jobs.print_epcs("zebra", TEMPLATE, ["AAAA0001", "nothex"], fields={"description": "x"})
    with pytest.raises(TemplateError):
        await jobs.print_epcs("zebra", TEMPLATE, ["AAAA0001"], fields={"description": "bad^XZ"})
    with pytest.raises(PrintJobValidationError):
        await jobs.print_epcs("zebra", TEMPLATE, [], fields={"description": "x"})
    assert printer.queue == []
    assert jobs.list_jobs() == []


@pytest.mark.asyncio
async def test_printer_checks(setup):
    manager, printer, jobs, _ = setup
    with pytest.raises(PrinterUnavailableError, match="not found"):
        await jobs.print_copies("missing", "^XA^XZ")
    printer.is_connected = False
    with pytest.raises(PrinterUnavailableError, match="not connected"):
        await jobs.print_copies("zebra", "^XA^XZ")
    printer.is_connected = True
    printer.device_type = "rfid"
    with pytest.raises(PrinterUnavailableError, match="not a printer"):
        await jobs.print_copies("zebra", "^XA^XZ")


@pytest.mark.asyncio
async def test_print_copies_has_index_and_total(setup):
    _, printer, jobs, _ = setup
    job = await jobs.print_copies("zebra", "^XA^FD{index}/{total}^FS^XZ", 3)
    assert [p for _, p in printer.queue] == ["^XA^FD1/3^FS^XZ", "^XA^FD2/3^FS^XZ", "^XA^FD3/3^FS^XZ"]
    with pytest.raises(PrintJobValidationError):
        await jobs.print_copies("zebra", "^XA^XZ", 0)
    assert job.total == 3


@pytest.mark.asyncio
async def test_print_epc_range(setup):
    _, printer, jobs, _ = setup
    job = await jobs.print_epc_range("zebra", "{epc}", "E2000000000000000000000A", count=3, metadata={"order": 42})
    assert [p for _, p in printer.queue] == [
        "E2000000000000000000000A",
        "E2000000000000000000000B",
        "E2000000000000000000000C",
    ]
    assert job.metadata == {"order": 42}


@pytest.mark.asyncio
async def test_print_gtin_and_range(setup):
    _, printer, jobs, _ = setup
    job = await jobs.print_gtin("zebra", "{epc}|{serial}|{gtin}", "7891234567895", [188736049667])
    assert printer.queue[0][1] == "3035E1A48837756BF18B9203|188736049667|7891234567895"
    assert job.items[0].values["serial"] == "188736049667"

    printer.queue.clear()
    await jobs.print_gtin_range("zebra", "{serial}", "7891234567895", 1, end_serial=3)
    assert [p for _, p in printer.queue] == ["1", "2", "3"]


@pytest.mark.asyncio
async def test_print_split_and_range(setup):
    _, printer, jobs, _ = setup
    await jobs.print_split("zebra", "{epc}", "12345", [678, 679])
    assert [p for _, p in printer.queue] == ["000000012345000000000678", "000000012345000000000679"]

    printer.queue.clear()
    await jobs.print_split_range("zebra", "{epc}", "12345678", 1, count=2, product_code_length=8)
    assert [p for _, p in printer.queue] == ["123456780000000000000001", "123456780000000000000002"]


@pytest.mark.asyncio
async def test_print_rows(setup):
    _, printer, jobs, _ = setup
    await jobs.print_rows(
        "zebra",
        "{sku}:{color}:{shop}",
        [{"sku": "A1", "color": "red"}, {"sku": "B2", "color": "blue", "shop": "override"}],
        fields={"shop": "main"},
    )
    assert [p for _, p in printer.queue] == ["A1:red:main", "B2:blue:override"]


@pytest.mark.asyncio
async def test_print_from_tids_with_and_without_serializer(setup):
    _, printer, jobs, _ = setup
    await jobs.print_from_tids("zebra", "{tid}|{serial}|{epc}", [TID_A], serializer=GtinSerializer("7891234567895"))
    assert printer.queue[0][1] == f"{TID_A}|188736049667|3035E1A48837756BF18B9203"

    printer.queue.clear()
    await jobs.print_from_tids("zebra", "{serial}", [TID_A.lower()])
    assert printer.queue[0][1] == "188736049667"

    with pytest.raises(TemplateError):  # {epc} without a serializer
        await jobs.print_from_tids("zebra", "{epc}", [TID_A])
    with pytest.raises(SerializationError):
        await jobs.print_from_tids("zebra", "{serial}", ["E280"])


@pytest.mark.asyncio
async def test_print_from_tid_reads_every_tag_before_queuing(setup):
    _, printer, jobs, _ = setup
    printer.tids = [TID_A, TID_B]
    job = await jobs.print_from_tid("zebra", "{epc}", quantity=2, serializer=GtinSerializer("7891234567895"))
    assert printer.reads == 2 and job.total == 2
    serializer = GtinSerializer("7891234567895")
    assert [p for _, p in printer.queue] == [
        serializer(serial_from_tid(TID_A)),
        serializer(serial_from_tid(TID_B)),
    ]
    assert job.items[0].values["tid"] == TID_A


@pytest.mark.asyncio
async def test_print_from_tid_failure_prints_nothing(setup):
    _, printer, jobs, _ = setup
    printer.tids = [TID_A, None, None]  # second tag never answers (2 attempts)
    with pytest.raises(TidReadError, match="2/2"):
        await jobs.print_from_tid("zebra", "{serial}", quantity=2)
    assert printer.queue == [] and jobs.list_jobs() == []


@pytest.mark.asyncio
async def test_print_from_tid_rejects_the_same_tag_twice(setup):
    _, printer, jobs, _ = setup
    printer.tids = [TID_A, TID_A]
    with pytest.raises(TidReadError, match="same tag twice"):
        await jobs.print_from_tid("zebra", "{serial}", quantity=2)
    assert printer.queue == []


@pytest.mark.asyncio
async def test_print_from_tid_needs_a_printer_that_reads(setup):
    manager, _, jobs, _ = setup

    class NoReadPrinter(FakePrinter):
        read_rfid = None

    manager.devices.append(NoReadPrinter(name="plain"))
    with pytest.raises(PrinterUnavailableError, match="cannot read"):
        await jobs.print_from_tid("plain", "{serial}")


@pytest.mark.asyncio
async def test_cancel_queue_marks_only_dropped_labels(setup):
    _, printer, jobs, _ = setup
    job = await jobs.print_epcs("zebra", "{epc}", ["AAAA0001", "AAAA0002", "AAAA0003"])
    # The first label already left the queue and is being printed.
    in_flight = printer.queue.pop(0)
    printer.emit("print_sent", {"id": in_flight[0]})

    assert jobs.cancel_queue("zebra") == 2
    assert [item.status for item in job.items] == [ItemStatus.SENT, ItemStatus.CANCELLED, ItemStatus.CANCELLED]
    printer.emit("print_success", {"id": in_flight[0]})
    assert job.status is JobStatus.PARTIAL


@pytest.mark.asyncio
async def test_preview_does_not_need_a_printer(setup):
    _, printer, jobs, _ = setup
    printer.is_connected = False
    assert jobs.preview("{epc}-{index}", [{"epc": "AA"}, {"epc": "BB"}]) == ["AA-1", "BB-2"]
    assert printer.queue == []


@pytest.mark.asyncio
async def test_history_is_pruned_and_close_detaches(setup):
    manager, printer, jobs, _ = setup
    jobs.max_history = 1
    first = await jobs.print_epcs("zebra", "{epc}", ["AAAA0001"])
    printer.finish_all()
    printer.queue.clear()
    second = await jobs.print_epcs("zebra", "{epc}", ["AAAA0002"])
    printer.emit("print_success", {"id": second.items[0].print_id})
    assert jobs.get_job(first.id) is None and jobs.get_job(second.id) is second

    jobs.close()
    assert jobs.handle_event not in manager._event_listeners


@pytest.mark.asyncio
async def test_listener_errors_do_not_break_tracking(setup):
    _, printer, jobs, _ = setup

    def broken(job, event, data):
        raise RuntimeError("boom")

    async def async_listener(job, event, data):
        events.append(event)

    events = []
    jobs.add_listener(broken)
    jobs.add_listener(async_listener)
    job = await jobs.print_epcs("zebra", "{epc}", ["AAAA0001"])
    printer.emit("print_success", {"id": "id0"})
    await asyncio.sleep(0)
    assert job.status is JobStatus.COMPLETED
    assert PrintJobEvent.JOB_FINISHED in events


# --------------------------------------------------------------------------- #
# DeviceManager event listeners
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_device_manager_listeners_keep_event_func(tmp_path):
    received, observed = [], []
    manager = DeviceManager(devices_path=str(tmp_path), event_func=lambda *a: received.append(a[1]))
    printer = FakePrinter()
    manager.devices.append(printer)

    manager.add_event_listener(lambda device, event, data=None: observed.append(event))
    printer.emit("status", "ready")
    assert received == ["status"] and observed == ["status"]

    # A failing listener never stops the other observers or event_func.
    manager.add_event_listener(lambda *a: 1 / 0)
    printer.emit("connection", True)
    assert received == ["status", "connection"] and observed == ["status", "connection"]


@pytest.mark.asyncio
async def test_device_manager_listener_without_event_func(tmp_path):
    manager = DeviceManager(devices_path=str(tmp_path))
    printer = FakePrinter()
    manager.devices.append(printer)
    observed = []
    listener = lambda device, event, data=None: observed.append(event)  # noqa: E731
    manager.add_event_listener(listener)
    printer.emit("status", "ready")
    assert observed == ["status"]

    manager.remove_event_listener(listener)
    manager.remove_event_listener(listener)  # no-op
    assert manager._event_listeners == []
