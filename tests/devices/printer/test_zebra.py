import asyncio
import re

import pytest
import pytest_asyncio

from smartx_rfid.devices import DeviceManager, ZebraPrinter
from smartx_rfid.devices.printer.ZEBRA.protocol import (
    backfeed_sequence,
    build_read_format,
    build_ru_serial_format,
    build_write_epc_format,
    build_write_memory_format,
    command,
    extract_messages,
    parse_error_status,
    parse_host_identification,
    parse_hs,
    parse_rfid_line,
    parse_serial_number,
    parse_sgd_value,
    sgd_execute,
    sgd_get,
    sgd_set,
    split_hs_fields,
)

STX = b"\x02"
ETX = b"\x03"

HS1_READY = "030,0,0,1245,000,0,0,0,000,0,0,0"
HS2_READY = "000,0,0,0,0,2,6,0,00000000,0,000"


# --------------------------------------------------------------------------- #
# Protocol: builders
# --------------------------------------------------------------------------- #
def test_command_and_sgd_builders():
    assert command("~HS") == b"~HS\r\n"
    assert sgd_get("rfid.reader_1.power.read") == b'! U1 getvar "rfid.reader_1.power.read"\r\n'
    assert sgd_set("rfid.reader_1.power.read", 20) == b'! U1 setvar "rfid.reader_1.power.read" "20"\r\n'
    assert sgd_execute("rfid.tag.read.execute") == b'! U1 setvar "rfid.tag.read.execute"\r\n'


def test_backfeed_sequence_builder():
    assert backfeed_sequence("a") == b"~JSA\r\n"
    assert backfeed_sequence("B") == b"~JSB\r\n"
    assert backfeed_sequence("N") == b"~JSN\r\n"
    assert backfeed_sequence("o") == b"~JSO\r\n"
    assert backfeed_sequence(50) == b"~JS50\r\n"
    for invalid in ("", "X", 0, 5, 15, 100):
        with pytest.raises(ValueError):
            backfeed_sequence(invalid)


def test_sgd_validation():
    with pytest.raises(ValueError):
        sgd_get('bad name"')
    with pytest.raises(ValueError):
        sgd_get("")
    with pytest.raises(ValueError):
        sgd_set("media.type", 'x"\r\n! U1 do "device.reset"')
    assert parse_sgd_value('"22"\r') == "22"
    assert parse_sgd_value("plain") == "plain"


def test_read_format_epc_and_tid():
    assert build_read_format(("epc", "tid")) == (
        "^XA^RS8,,,1,N"
        "^RFR,H,,,E^FN1^FS^FH_^HV1,128,EPC[,]_0D_0A,F^FS"
        "^RFR,H,0,12,2^FN2^FS^FH_^HV2,128,TID[,]_0D_0A,F^FS"
        "^XZ"
    )


def test_read_format_user_and_validation():
    job = build_read_format(("user",), user_bytes=8, user_block=2)
    assert "^RFR,H,2,8,3^FN1^FS" in job and "USR[" in job
    assert build_read_format(("epc", "epc")).count("^RFR") == 1
    with pytest.raises(ValueError):
        build_read_format(("bogus",))
    with pytest.raises(ValueError):
        build_read_format(())
    with pytest.raises(ValueError):
        build_read_format(("tid",), tid_bytes=0)


def test_ru_serial_format():
    job = build_ru_serial_format()
    assert "^RU" in job and "^FN1^FD#H^FS" in job and "RU[" in job
    assert "^RFW" not in job


def test_write_epc_format():
    assert build_write_epc_format("e2000000aaaa000000000001") == (
        "^XA^RS8,,,1,P^RFW,H,,,A^FDE2000000AAAA000000000001^FS^XZ"
    )
    job = build_write_epc_format("E2000000AAAA", "Hello", attempts=3, on_error="n")
    assert job.startswith("^XA^RS8,,,3,N^RFW,H,,,A^FDE2000000AAAA^FS")
    assert "^FO30,30^A0N,30,30^FDHello^FS" in job


def test_write_epc_validation():
    for invalid in ("", "XYZ1", "E20", "E2000000AAAA0"):
        with pytest.raises(ValueError):
            build_write_epc_format(invalid)
    with pytest.raises(ValueError):
        build_write_epc_format("E2000000AAAA", "bad^text")
    with pytest.raises(ValueError):
        build_write_epc_format("E2000000AAAA", on_error="X")
    with pytest.raises(ValueError):
        build_write_epc_format("E2000000AAAA", attempts=0)


def test_write_memory_format():
    assert build_write_memory_format("aabbccdd", "user", start_block=1) == "^XA^RS8,,,1,P^RFW,H,1,4,3^FDAABBCCDD^FS^XZ"
    with pytest.raises(ValueError):
        build_write_memory_format("AABB", "tid")


# --------------------------------------------------------------------------- #
# Protocol: stream splitting and parsers
# --------------------------------------------------------------------------- #
def test_extract_messages_frames_lines_and_partial():
    buf = bytearray(b'"22"\r\n' + STX + b"030,0" + ETX + b"EPC[AB]\r\n" + STX + b"par")
    assert extract_messages(buf) == [("line", '"22"'), ("frame", "030,0"), ("line", "EPC[AB]")]
    assert bytes(buf) == STX + b"par"
    buf.extend(b"tial" + ETX)
    assert extract_messages(buf) == [("frame", "partial")]
    assert not buf


def test_extract_messages_keeps_incomplete_line():
    buf = bytearray(b"EPC[AB")
    assert extract_messages(buf) == []
    buf.extend(b"CD]\r\n")
    assert extract_messages(buf) == [("line", "EPC[ABCD]")]


def test_extract_messages_unterminated_quoted_sgd_reply():
    buf = bytearray(b'"E280.1170:Impinj"')
    assert extract_messages(buf) == [("line", '"E280.1170:Impinj"')]
    assert not buf


def test_split_hs_fields():
    assert len(split_hs_fields(HS1_READY)) == 12
    assert len(split_hs_fields("\r\n" + HS2_READY + "\r\n")) == 11
    assert split_hs_fields("ZD621R-203dpi,V93,8,8192KB") is None
    assert split_hs_fields("nocomma") is None


def test_parse_hs_ready():
    status = parse_hs(split_hs_fields(HS1_READY), split_hs_fields(HS2_READY))
    assert status.label == "ready"
    assert status.can_print and not status.has_error and not status.is_busy
    assert status.label_length == 1245


def test_parse_hs_states():
    def status(hs1: str, hs2: str = HS2_READY):
        return parse_hs(split_hs_fields(hs1), split_hs_fields(hs2))

    assert status("030,1,0,1245,000,0,0,0,000,0,0,0").label == "error: paper_out"
    assert status("030,0,1,1245,000,0,0,0,000,0,0,0").label == "paused"
    assert status("030,0,0,1245,000,1,0,0,000,0,0,0").label == "busy: receive_buffer_full"
    assert status("030,0,0,1245,000,0,0,0,000,0,0,1").label == "error: over_temp"
    assert status("030,0,0,1245,000,0,0,0,000,0,1,0").label == "warning: under_temp"
    assert status("030,0,0,1245,000,0,0,0,000,1,0,0").label == "error: corrupt_ram"
    assert status(HS1_READY, "000,0,1,0,0,2,6,0,00000000,0,000").label == "error: head_open"
    assert status(HS1_READY, "000,0,0,1,1,2,6,0,00000000,0,000").label == "error: ribbon_out"
    # ribbon flag is ignored in direct thermal mode
    assert status(HS1_READY, "000,0,0,1,0,2,6,0,00000000,0,000").label == "ready"
    assert status(HS1_READY, "000,0,0,0,0,2,6,1,00000000,0,000").label == "waiting: label_present"

    printing = status("030,0,0,1245,001,0,0,0,000,0,0,0", "000,0,0,0,0,2,6,0,00000001,1,000")
    assert printing.label == "printing"
    assert printing.is_busy and printing.can_print and printing.labels_remaining == 1


def test_parse_hs_invalid():
    with pytest.raises(ValueError):
        parse_hs(["1", "2"], ["3"])


def test_status_as_dict():
    data = parse_hs(split_hs_fields(HS1_READY), split_hs_fields(HS2_READY)).as_dict()
    assert data["status"] == "ready" and data["can_print"] is True


def test_parse_host_identification_and_serial():
    info = parse_host_identification("ZD621R-203dpi,V93.21.18Z,8,8192KB")
    assert info == {"model": "ZD621R-203dpi", "firmware": "V93.21.18Z", "dots_per_mm": 8, "memory": "8192KB"}
    assert parse_host_identification("garbage") is None
    assert parse_serial_number("\r\nSERIAL NUMBER\r\n    D2J123456\r\n") == "D2J123456"
    assert parse_serial_number("SERIAL NUMBER") is None


def test_parse_error_status():
    text = "\r\nPRINTER STATUS\r\n ERRORS: 1 00000000 00000005\r\n WARNINGS: 1 00000000 00000008\r\n"
    result = parse_error_status(text)
    assert result["errors"] == ["media_out", "head_open"]
    assert result["warnings"] == ["paper_near_end"]
    assert result["has_error"] and result["has_warning"]

    clean = parse_error_status("PRINTER STATUS\r\n ERRORS: 0 00000000 00000000\r\n WARNINGS: 0 00000000 00000000")
    assert clean["errors"] == [] and not clean["has_error"]


def test_parse_rfid_line():
    assert parse_rfid_line("EPC[E2801160 6000]") == ("epc", "e28011606000")
    assert parse_rfid_line("TID[E280]") == ("tid", "e280")
    assert parse_rfid_line("USR[]") == ("user", "")
    assert parse_rfid_line("RU[1234ABCD]") == ("serial", "1234abcd")
    assert parse_rfid_line("something else") is None


# --------------------------------------------------------------------------- #
# Device (offline)
# --------------------------------------------------------------------------- #
def test_device_init():
    printer = ZebraPrinter(ip="127.0.0.1", name="ZD", port=9100)
    assert printer.device_type == "printer"
    assert printer.ip == "127.0.0.1" and printer.port == 9100
    assert not printer.is_connected and not printer.can_print
    assert printer.serial_number is None
    assert printer.print_queue_size == 0


def test_device_print_requires_connection():
    printer = ZebraPrinter(ip="127.0.0.1")
    assert printer.print("^XA^XZ") == (False, "Printer not connected.")


def test_device_registered_in_manager():
    from smartx_rfid.devices.device_manager import _DEVICE_MAP

    assert _DEVICE_MAP["ZEBRAPRINTER"] is ZebraPrinter


def test_prepare_job_utf8_and_encoding():
    printer = ZebraPrinter(ip="127.0.0.1")
    assert printer._prepare_job("^XA^FDAção^FS^XZ") == "^XA^CI28^FDAção^FS^XZ\r\n".encode("utf-8")
    assert printer._prepare_job("^XA^CI27^FDx^FS^XZ") == b"^XA^CI27^FDx^FS^XZ\r\n"
    assert printer._prepare_job(b"~HS") == b"~HS"
    legacy = ZebraPrinter(ip="127.0.0.1", utf8=False)
    assert legacy._prepare_job("^XA^FDAção^FS^XZ") == "^XA^FDAção^FS^XZ\r\n".encode("cp1252")
    with pytest.raises(ValueError):
        printer._prepare_job("   ")


def test_queue_and_clear():
    printer = ZebraPrinter(ip="127.0.0.1")
    first = printer.add_to_print_queue("^XA^FDA^FS^XZ")
    ids = printer.add_to_print_queue(["^XA^FDB^FS^XZ", b"^XA^FDC^FS^XZ"])
    assert isinstance(first, str) and len(ids) == 2
    assert printer.print_queue_size == 3
    assert printer.clear_print_queue() == 3
    assert printer.print_queue_size == 0


def test_write_epc_validates_before_connection_check():
    printer = ZebraPrinter(ip="127.0.0.1")
    ok, msg = printer.write_epc("XYZ")
    assert not ok and msg.startswith("Invalid print data")
    assert printer.write_epc("E2000000AAAA") == (False, "Printer not connected.")


# --------------------------------------------------------------------------- #
# Device (against a fake Zebra over TCP)
# --------------------------------------------------------------------------- #
class FakeZebra:
    """Minimal ZPL printer emulation (~HS/~HI/~HQ, SGD, RFID read/write formats)."""

    def __init__(self, print_time: float = 0.3):
        self.print_time = print_time
        self.printing = False
        self.paused = False
        self.fail_jobs = False
        self.jobs: list[str] = []
        self.commands: list[str] = []
        self.variables = {
            "rfid.reader_1.power.read": "22",
            "rfid.reader_1.power.write": "24",
            "rfid.tag.read.content": "epc",
            "rfid.tag.read.result_line1": "NO DATA",
        }
        self.tag = {"EPC": "E28011606000020B8F3A1B2C", "TID": "E2801160600002040A8B4D3F", "USR": "00000000"}
        self.hide_serial_frame = False
        self.server: asyncio.AbstractServer | None = None
        self.port = 0
        self._tasks: list[asyncio.Task] = []

    async def start(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self.server.close()
        await self.server.wait_closed()

    @staticmethod
    def _frame(text: str) -> bytes:
        return STX + text.encode("latin-1") + ETX

    def _host_status(self) -> bytes:
        hs1 = f"030,0,{int(self.paused)},1245,00{int(self.printing)},0,0,0,000,0,0,0"
        hs2 = f"000,0,0,0,0,2,6,0,0000000{int(self.printing)},{int(self.printing)},000"
        return self._frame(hs1) + self._frame(hs2) + self._frame("0001,0")

    def _error_status(self) -> bytes:
        bits = 0x10000 if self.paused else 0
        return self._frame(
            "\r\nPRINTER STATUS\r\n"
            f"   ERRORS:   {int(bool(bits))} 00000000 {bits:08X}\r\n"
            "   WARNINGS: 0 00000000 00000000\r\n"
        )

    async def _finish_job(self):
        await asyncio.sleep(self.print_time)
        self.printing = False
        if self.fail_jobs:
            self.paused = True

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        buf = bytearray()
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                buf.extend(data)
                await self._process(buf, writer)
        except ConnectionError:
            pass
        finally:
            writer.close()

    async def _process(self, buf: bytearray, writer: asyncio.StreamWriter):
        while True:
            text = buf.decode("latin-1").lstrip()
            del buf[: len(buf) - len(text)]
            if not text:
                return
            if text.startswith("^XA"):
                end = text.find("^XZ")
                if end < 0:
                    return
                job, size = text[: end + 3], end + 3
                del buf[:size]
                writer.write(self._job(job))
            else:
                end = text.find("\n")
                if end < 0:
                    return
                line, size = text[:end].strip(), end + 1
                del buf[:size]
                writer.write(self._command(line))
            await writer.drain()

    def _job(self, job: str) -> bytes:
        self.jobs.append(job)
        headers = re.findall(r"\^HV\d+,\d+,(EPC|TID|USR|RU)\[", job)
        if headers:
            return "".join(
                f"{header}[{self.tag[header] if header in self.tag else '1234ABCD12'}]\r\n" for header in headers
            ).encode()
        self.printing = True
        self._tasks.append(asyncio.create_task(self._finish_job()))
        return b""

    def _command(self, line: str) -> bytes:
        self.commands.append(line)
        if line == "~HS":
            return self._host_status()
        if line == "~HI":
            return self._frame("ZD621R-203dpi,V93.21.18Z,8,8192KB")
        if line == "~HQSN":
            if self.hide_serial_frame:
                return b""
            return self._frame("\r\nSERIAL NUMBER\r\n    D2J123456\r\n")
        if line == "~HQES":
            return self._error_status()
        if line == "~PP":
            self.paused = True
        elif line == "~PS":
            self.paused = False
        elif line == "~JA":
            self.printing = False
        match = re.fullmatch(r'! U1 getvar "(.+)"', line)
        if match:
            suffix = "" if match[1] == "rfid.tag.read.result_line1" else "\r\n"
            return f'"{self.variables.get(match[1], "?")}"{suffix}'.encode()
        match = re.fullmatch(r'! U1 setvar "(.+)" "(.*)"', line)
        if match:
            self.variables[match[1]] = match[2]
        if line == '! U1 setvar "rfid.tag.read.execute"':
            content = self.variables.get("rfid.tag.read.content", "epc")
            area = "EPC" if content == "epc" else "TID"
            value = self.tag[area]
            if content == "tid information":
                value = value[:8]
            self.variables["rfid.tag.read.result_line1"] = value or "NO DATA"
        return b""


class Events:
    def __init__(self):
        self.items: list[tuple[str, object]] = []

    def __call__(self, device, event_type, event_data=None):
        self.items.append((event_type, event_data))

    def get(self, event_type):
        return [data for kind, data in self.items if kind == event_type]


async def wait_for(condition, timeout: float = 5.0):
    async def _poll():
        while not condition():
            await asyncio.sleep(0.02)

    await asyncio.wait_for(_poll(), timeout)


@pytest_asyncio.fixture
async def fake():
    printer = FakeZebra()
    await printer.start()
    yield printer
    await printer.stop()


@pytest_asyncio.fixture
async def device(fake):
    events = Events()
    zebra = ZebraPrinter(
        ip="127.0.0.1",
        name="ZEBRA-TEST",
        port=fake.port,
        poll_interval=0.05,
        reconnection_time=0.2,
        print_settle_time=0.1,
        rfid_read_settle_time=0.01,
    )
    zebra.on_event = events
    zebra.events = events
    task = asyncio.create_task(zebra.connect())
    await wait_for(lambda: zebra.can_print and zebra.serial_number)
    yield zebra
    await zebra.close()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_connect_reads_device_info_and_status(device):
    assert device.is_connected
    assert device.serial_number == "D2J123456"
    assert device.model == "ZD621R-203dpi"
    assert device.events.get("connection")[0] is True
    assert "ready" in device.events.get("status")
    info = device.events.get("device_info")[0]
    assert info["serial_number"] == "D2J123456" and info["firmware"] == "V93.21.18Z"
    assert device.last_status.can_print


@pytest.mark.asyncio
async def test_serial_number_falls_back_to_sgd(fake):
    fake.hide_serial_frame = True
    fake.variables["device.unique_id"] = "FALLBACK-SN"
    zebra = ZebraPrinter(ip="127.0.0.1", port=fake.port, poll_interval=0.05, reconnection_time=0.2)
    task = asyncio.create_task(zebra.connect())
    try:
        await wait_for(lambda: zebra.serial_number, timeout=10)
        assert zebra.serial_number == "FALLBACK-SN"
    finally:
        await zebra.close()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_print_success(device, fake):
    ok, print_id = device.print("^XA^FO10,10^A0N,30,30^FDHELLO^FS^XZ")
    assert ok
    assert device.print("^XA^XZ") == (False, "Printer busy.")

    await wait_for(lambda: device.events.get("print_success"))
    assert device.events.get("print_sent") == [{"id": print_id}]
    assert device.events.get("print_success") == [{"id": print_id}]
    assert "^FDHELLO^FS" in fake.jobs[0] and "^CI28" in fake.jobs[0]
    assert "printing" in device.events.get("status")
    await wait_for(lambda: device.can_print)


@pytest.mark.asyncio
async def test_write_epc_is_tracked(device, fake):
    ok, print_id = device.write_epc("E2000000AAAA000000000001", "SKU 1")
    assert ok
    await wait_for(lambda: device.events.get("print_success"))
    assert device.events.get("print_success") == [{"id": print_id}]
    assert "^RFW,H,,,A^FDE2000000AAAA000000000001^FS" in fake.jobs[0]
    assert "^FDSKU 1^FS" in fake.jobs[0]


@pytest.mark.asyncio
async def test_print_error_when_printer_pauses(device, fake):
    fake.fail_jobs = True
    ok, print_id = device.write_epc("E2000000AAAA")
    assert ok
    await wait_for(lambda: device.events.get("print_error"))
    event = device.events.get("print_error")[0]
    assert event == {"id": print_id, "error": "paused", "errors": ["paused"]}
    assert not device.can_print

    fake.fail_jobs = False
    assert await device.resume()
    await wait_for(lambda: device.can_print)
    assert "~PS" in fake.commands


@pytest.mark.asyncio
async def test_print_queue_is_processed_in_order(device, fake):
    fake.print_time = 0.15
    ids = device.add_to_print_queue(["^XA^FDONE^FS^XZ", "^XA^FDTWO^FS^XZ"])
    await wait_for(lambda: len(device.events.get("print_success")) == 2, timeout=10)
    assert device.events.get("print_success") == [{"id": print_id} for print_id in ids]
    assert "^FDONE^FS" in fake.jobs[0] and "^FDTWO^FS" in fake.jobs[1]
    assert device.print_queue_size == 0


@pytest.mark.asyncio
async def test_queries(device):
    status = await device.get_printer_status()
    assert status is not None and status.label in ("ready", "printing")
    assert (await device.get_device_info())["dots_per_mm"] == 8
    assert await device.get_serial_number() == "D2J123456"
    assert (await device.get_error_status())["errors"] == []
    assert await device.get_variable("rfid.reader_1.power.read") == "22"


@pytest.mark.asyncio
async def test_read_rfid(device, fake):
    tag = await device.read_rfid(("epc", "tid"))
    assert tag == {"epc": "e28011606000020b8f3a1b2c", "tid": "e2801160600002040a8b4d3f", "error": False}
    assert "^RFR,H,0,12,2" in fake.jobs[-1]
    assert await device.read_rfid("user") == {"user": "00000000", "error": False}
    with pytest.raises(ValueError):
        await device.read_rfid(("bogus",))


@pytest.mark.asyncio
async def test_read_unique_rfid_serial(device, fake):
    result = await device.read_unique_rfid_serial()
    assert result == {"serial": "1234abcd12", "error": False}
    assert "^RU" in fake.jobs[-1] and "^RFW" not in fake.jobs[-1]


@pytest.mark.asyncio
async def test_read_rfid_without_tag_reports_error(device, fake):
    fake.tag["EPC"] = ""
    tag = await device.read_rfid(("epc",))
    assert tag == {"epc": None, "error": True}
    assert "^RFR" in fake.jobs[-1]


@pytest.mark.asyncio
async def test_status_info_only_emitted_on_change(device):
    await asyncio.sleep(0.4)  # several polls on an unchanged printer
    assert len(device.events.get("status_info")) == 1


@pytest.mark.asyncio
async def test_manager_read_rfid(device):
    manager = DeviceManager(devices_path="unused")
    manager.devices = [device]
    ok, tag = await manager.read_rfid("ZEBRA-TEST", ("epc",))
    assert ok and tag["epc"] == "e28011606000020b8f3a1b2c"
    ok, msg = await manager.read_rfid("missing")
    assert not ok and "not found" in msg


@pytest.mark.asyncio
async def test_control_commands(device, fake):
    assert await device.pause()
    await wait_for(lambda: device.last_status.paused)
    assert device.last_status.label == "paused" and not device.can_print
    assert await device.resume()
    await wait_for(lambda: device.can_print)
    assert await device.feed()
    assert await device.cancel_print()
    assert await device.calibrate()
    assert await device.print_config_label()
    assert await device.set_backfeed_sequence("A")
    await wait_for(lambda: {"~PP", "~PS", "~PH", "~JA", "~JC", "~WC", "~JSA"} <= set(fake.commands))


@pytest.mark.asyncio
async def test_rfid_power(device, fake):
    assert await device.get_rfid_power() == {"read": "22", "write": "24"}
    assert await device.set_rfid_power(18)
    assert await device.get_rfid_power() == {"read": "18", "write": "18"}
    with pytest.raises(ValueError):
        await device.set_rfid_power(31)


@pytest.mark.asyncio
async def test_set_variable_and_raw_write(device, fake):
    assert await device.set_variable("media.type", "label")
    assert await device.write("^XA^HR^XZ")
    await wait_for(lambda: fake.variables.get("media.type") == "label" and fake.jobs)
