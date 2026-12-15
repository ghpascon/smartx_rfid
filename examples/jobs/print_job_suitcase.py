"""Print jobs "suitcase": interactive menu with every PrintJobManager function on a Zebra ZD621R.

    python examples/jobs/print_job_suitcase.py 192.168.1.120

The IP (optionally ``ip:port``) can also come from the ``ZEBRA_IP`` environment variable. Menu ``0`` leaves.
Each option asks for the values, shows the rendered ZPL of the first labels and only prints after you confirm.
Option 1 (preview) works without printing. The code of each option shows how to call the API; the same calls are
documented in ``smartx_rfid/jobs/print_job/examples.py``.

How it is wired (see ``connect``):
    DeviceManager      owns the ZebraPrinter and keeps sending every event to ``on_device_event``.
    PrintJobManager    receives the DeviceManager, validates and queues the labels and follows each one.
"""

import asyncio
import json
import logging
import os
import sys
import tempfile
from pathlib import Path

from smartx_rfid.devices import DeviceManager
from smartx_rfid.jobs.print_job import (
    GtinSerializer,
    PrintJob,
    PrintJobError,
    PrintJobEvent,
    PrintJobManager,
    SplitSerializer,
    serial_from_tid,
)
from smartx_rfid.jobs.print_job.examples import GTIN, TEMPLATE_RFID, TEMPLATE_TEXT

logging.basicConfig(level=logging.WARNING, format="%(asctime)s - %(levelname)s - %(message)s", datefmt="%H:%M:%S")

PRINTER = "zebra"
PREVIEW_LABELS = 3


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #
def on_device_event(device: dict, event_type: str, event_data=None):
    """``event_func`` of the DeviceManager: it keeps receiving every device event."""
    if event_type in ("status", "connection", "print_error", "print_sent_error"):
        print(f"      [impressora] {event_type}: {event_data}")


def on_job_event(job: PrintJob, event_type: str, data: dict):
    """Job listener: called by the PrintJobManager for every change of a job."""
    tag = f"[job {job.id[:8]}]"
    if event_type == PrintJobEvent.JOB_QUEUED:
        print(f"      {tag} na fila: {job.total} etiquetas")
    elif event_type == PrintJobEvent.ITEM_SUCCESS:
        print(f"      {tag} etiqueta {data['index']}/{job.total} impressa")
    elif event_type == PrintJobEvent.ITEM_ERROR:
        print(f"      {tag} etiqueta {data['index']} falhou: {data['error']}")
    elif event_type == PrintJobEvent.JOB_FINISHED:
        print(f"      {tag} finalizado: {job.status.value} ({job.succeeded}/{job.total})")


# --------------------------------------------------------------------------- #
# Input helpers
# --------------------------------------------------------------------------- #
async def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = await asyncio.to_thread(input, f"  {prompt}{suffix}: ")
    return value.strip() or default


async def ask_int(prompt: str, default: int) -> int:
    while True:
        try:
            return int(await ask(prompt, str(default)))
        except ValueError:
            print("  Digite um numero inteiro.")


async def confirm(prompt: str = "Imprimir?") -> bool:
    return (await ask(f"{prompt} (s/n)", "n")).lower() == "s"


def show(title: str, data) -> None:
    print(f"\n  {title}")
    if isinstance(data, dict):
        for key, value in data.items():
            print(f"    {key:<14} {value}")
    else:
        print(f"    {data}")


def show_job(job: PrintJob, with_labels: bool = False) -> None:
    show(
        f"Job {job.id}",
        {
            "impressora": job.device_name,
            "status": job.status.value,
            "etiquetas": f"{job.succeeded}/{job.total} impressas, {job.failed} com erro",
            "criado": job.created_at.strftime("%H:%M:%S"),
            "metadata": job.metadata or "-",
        },
    )
    if with_labels:
        for item in job.items:
            detail = item.values.get("epc") or item.values.get("tid") or ""
            print(f"    {item.index:>4}  {item.status.value:<9} {detail} {item.error or ''}")


async def submit(jobs: PrintJobManager, preview_rows: list[dict], template, create) -> None:
    """Show the first labels, ask for confirmation, create the job and wait for the result.

    ``create`` is a coroutine function that calls one of the ``jobs.print_*`` methods.
    """
    zpl = jobs.preview(template, preview_rows)
    print(f"\n  {len(zpl)} etiqueta(s). Primeiras {min(PREVIEW_LABELS, len(zpl))}:")
    for number, label in enumerate(zpl[:PREVIEW_LABELS], start=1):
        print(f"    {number:>3}: {label}")
    if not await confirm():
        print("  Cancelado, nada foi enviado.")
        return
    job = await create()
    print(f"  Job {job.id[:8]} criado. Aguardando a impressora (Ctrl+C para voltar ao menu)...")
    try:
        await job.wait(timeout=300)
    except (TimeoutError, asyncio.CancelledError):
        print("  Ainda imprimindo; acompanhe em 'Listar jobs'.")
        return
    for number, reason in job.errors:
        print(f"    etiqueta {number}: {reason}")
    if job.errors:
        print("  Se a impressora pausou, use 'Status / retomar impressora'.")


# --------------------------------------------------------------------------- #
# Functions
# --------------------------------------------------------------------------- #
async def preview(jobs: PrintJobManager) -> None:
    """jobs.preview(template, rows, fields): renders the labels, never prints."""
    gtin = await ask("GTIN", GTIN)
    first = await ask_int("Serial inicial", 1)
    count = await ask_int("Quantidade", 3)
    serializer = GtinSerializer(gtin)
    rows = [{"serial": s, "epc": serializer(s)} for s in range(first, first + count)]
    for number, zpl in enumerate(jobs.preview(TEMPLATE_RFID, rows, {"description": "Preview"}), start=1):
        print(f"    {number:>3}: {zpl}")


async def copies(jobs: PrintJobManager) -> None:
    """jobs.print_copies(device, template, quantity, fields=...)"""
    sku = await ask("SKU", "SHIRT-01")
    color = await ask("Cor", "blue")
    quantity = await ask_int("Copias", 3)
    fields = {"sku": sku, "color": color}
    await submit(
        jobs,
        [{}] * quantity,
        TEMPLATE_TEXT,
        lambda: jobs.print_copies(PRINTER, TEMPLATE_TEXT, quantity, fields=fields),
    )


async def epc_list(jobs: PrintJobManager) -> None:
    """jobs.print_epcs(device, template, epcs, fields=...)"""
    raw = await ask("EPCs separados por virgula", "E2000000000000000000000A,E2000000000000000000000B")
    epcs = [e.strip() for e in raw.split(",") if e.strip()]
    fields = {"description": await ask("Descricao", "Lista de EPCs"), "serial": "-"}
    await submit(
        jobs,
        [{"epc": e.upper()} for e in epcs],
        TEMPLATE_RFID,
        lambda: jobs.print_epcs(PRINTER, TEMPLATE_RFID, epcs, fields=fields),
    )


async def epc_range(jobs: PrintJobManager) -> None:
    """jobs.print_epc_range(device, template, start_epc, count=... | end_epc=...)"""
    start = await ask("EPC inicial", "E2000000000000000000000A")
    count = await ask_int("Quantidade", 5)
    fields = {"description": await ask("Descricao", "Faixa de EPCs"), "serial": "-"}
    await submit(
        jobs,
        [{"epc": start}],
        TEMPLATE_RFID,
        lambda: jobs.print_epc_range(PRINTER, TEMPLATE_RFID, start, count=count, fields=fields),
    )


async def gtin_list(jobs: PrintJobManager) -> None:
    """jobs.print_gtin(device, template, gtin, serials, fields=...)"""
    gtin = await ask("GTIN (8 a 14 digitos)", GTIN)
    serials = [int(s) for s in (await ask("Seriais separados por virgula", "1,2,3")).split(",") if s.strip()]
    fields = {"description": await ask("Descricao", "GTIN")}
    serializer = GtinSerializer(gtin)
    await submit(
        jobs,
        [{"serial": s, "epc": serializer(s)} for s in serials],
        TEMPLATE_RFID,
        lambda: jobs.print_gtin(PRINTER, TEMPLATE_RFID, gtin, serials, fields=fields, metadata={"origem": "suitcase"}),
    )


async def gtin_range(jobs: PrintJobManager) -> None:
    """jobs.print_gtin_range(device, template, gtin, start_serial, count=... | end_serial=...)"""
    gtin = await ask("GTIN (8 a 14 digitos)", GTIN)
    first = await ask_int("Serial inicial", 1)
    count = await ask_int("Quantidade", 5)
    fields = {"description": await ask("Descricao", "GTIN")}
    serializer = GtinSerializer(gtin)
    await submit(
        jobs,
        [{"serial": first, "epc": serializer(first)}],
        TEMPLATE_RFID,
        lambda: jobs.print_gtin_range(PRINTER, TEMPLATE_RFID, gtin, first, count=count, fields=fields),
    )


async def split_range(jobs: PrintJobManager) -> None:
    """jobs.print_split_range(device, template, product_code, start_serial, count=..., product_code_length=...)"""
    code = await ask("Codigo do produto (hex)", "12345")
    length = await ask_int("Tamanho do codigo (caracteres)", 12)
    first = await ask_int("Serial inicial", 1)
    count = await ask_int("Quantidade", 5)
    fields = {"description": await ask("Descricao", "Split")}
    serializer = SplitSerializer(code, length)
    await submit(
        jobs,
        [{"serial": first, "epc": serializer(first)}],
        TEMPLATE_RFID,
        lambda: jobs.print_split_range(
            PRINTER, TEMPLATE_RFID, code, first, count=count, product_code_length=length, fields=fields
        ),
    )


async def known_tids(jobs: PrintJobManager) -> None:
    """jobs.print_from_tids(device, template, tids, serializer=...): the serial comes from the TID."""
    raw = await ask("TIDs separados por virgula", "E280119020006BF18B92032A,E280119020006BF18B92133A")
    tids = [t.strip() for t in raw.split(",") if t.strip()]
    gtin = await ask("GTIN para serializar o EPC", GTIN)
    serializer = GtinSerializer(gtin)
    fields = {"description": "Por TID"}
    rows = [{"serial": (s := serial_from_tid(t)), "epc": serializer(s)} for t in tids]
    await submit(
        jobs,
        rows,
        TEMPLATE_RFID,
        lambda: jobs.print_from_tids(PRINTER, TEMPLATE_RFID, tids, serializer=serializer, fields=fields),
    )


async def read_tids(jobs: PrintJobManager) -> None:
    """jobs.print_from_tid(device, template, quantity=..., serializer=...)

    Reads the TID of each tag with the printer BEFORE queueing; if a read fails nothing is printed.
    On Zebra each read feeds one label.
    """
    quantity = await ask_int("Quantas etiquetas ler", 1)
    gtin = await ask("GTIN para serializar o EPC", GTIN)
    print("  Cada leitura avanca uma etiqueta. Coloque a etiqueta virgem sobre a antena.")
    if not await confirm("Ler agora?"):
        return
    job = await jobs.print_from_tid(
        PRINTER,
        TEMPLATE_RFID,
        quantity=quantity,
        serializer=GtinSerializer(gtin),
        fields={"description": "Por TID"},
    )
    print(f"  TIDs lidos, job {job.id[:8]} criado. Aguardando a impressora...")
    try:
        await job.wait(timeout=300)
    except TimeoutError:
        print("  Ainda imprimindo; acompanhe em 'Listar jobs'.")
    show_job(job, with_labels=True)


async def list_jobs(jobs: PrintJobManager) -> None:
    """jobs.list_jobs(device=None, active_only=False)"""
    only_active = (await ask("Somente ativos? (s/n)", "n")).lower() == "s"
    found = jobs.list_jobs(active_only=only_active)
    if not found:
        print("  Nenhum job.")
    for job in found:
        print(f"    {job.id[:8]}  {job.status.value:<10} {job.succeeded}/{job.total}  {job.created_at:%H:%M:%S}")


async def job_details(jobs: PrintJobManager) -> None:
    """jobs.get_job(job_id) / job.to_dict()"""
    known = jobs.list_jobs()
    if not known:
        print("  Nenhum job.")
        return
    prefix = await ask("Inicio do id do job", known[-1].id[:8])
    job = next((j for j in known if j.id.startswith(prefix)), None)
    if job is None:
        print("  Job nao encontrado.")
        return
    show_job(job, with_labels=True)
    if await ask("Ver como dict/JSON? (s/n)", "n") == "s":
        print(json.dumps(job.to_dict(), indent=2, ensure_ascii=False))


async def cancel_queue(jobs: PrintJobManager) -> None:
    """jobs.cancel_queue(device): drops what is waiting; the label inside the printer cannot be recalled."""
    if await confirm("Cancelar as etiquetas que ainda estao na fila?"):
        print(f"  {jobs.cancel_queue(PRINTER)} etiqueta(s) removida(s) da fila.")


async def printer_status(jobs: PrintJobManager) -> None:
    """Printer status and resume (after a tag write failure the printer pauses)."""
    printer = jobs.device_manager.get_device(PRINTER)
    status = await printer.get_printer_status()
    show("Status", status.as_dict() if status else "sem resposta")
    if status and await ask("Retomar a impressao? (s/n)", "n") == "s":
        print("  Retomado." if await printer.resume() else "  Falhou.")


MENU = [
    ("Pre-visualizar etiquetas (nao imprime)", preview),
    ("Imprimir copias (texto)", copies),
    ("Imprimir lista de EPCs", epc_list),
    ("Imprimir faixa de EPCs", epc_range),
    ("Imprimir por GTIN (lista de seriais)", gtin_list),
    ("Imprimir por GTIN (faixa de seriais)", gtin_range),
    ("Imprimir por split (faixa de seriais)", split_range),
    ("Imprimir a partir de TIDs conhecidos", known_tids),
    ("Ler TID na impressora e imprimir", read_tids),
    ("Listar jobs", list_jobs),
    ("Detalhes de um job", job_details),
    ("Cancelar fila de impressao", cancel_queue),
    ("Status / retomar impressora", printer_status),
]


def print_menu(jobs: PrintJobManager) -> None:
    printer = jobs.device_manager.get_device(PRINTER)
    state = printer.last_status.label if printer and printer.last_status else "desconectada"
    active = len(jobs.list_jobs(active_only=True))
    print("\n" + "=" * 56)
    print(f"  PRINT JOBS  |  {printer.ip}  |  {state}  |  jobs ativos: {active}")
    print("=" * 56)
    for number, (title, _) in enumerate(MENU, start=1):
        print(f"  {number:>2}  {title}")
    print("   0  Sair")


# --------------------------------------------------------------------------- #
# Setup
# --------------------------------------------------------------------------- #
async def connect(target: str, directory: Path) -> PrintJobManager | None:
    """DeviceManager with one ZebraPrinter + PrintJobManager on top of it."""
    host, _, port = target.partition(":")
    config = {"READER": "ZebraPrinter", "ip": host, "port": int(port or 9100)}
    (directory / f"{PRINTER}.json").write_text(json.dumps(config), encoding="utf-8")

    devices = DeviceManager(devices_path=str(directory), event_func=on_device_event)
    jobs = PrintJobManager(devices, listener=on_job_event)
    jobs._connection = asyncio.create_task(devices.connect_devices())  # kept to cancel it on exit

    print(f"Conectando em {target} ...")
    for _ in range(150):
        printer = devices.get_device(PRINTER)
        if printer is not None and printer.is_connected and printer.last_status:
            return jobs
        await asyncio.sleep(0.1)
    print("Nao foi possivel conectar. Verifique o IP e a rede.")
    await devices._disconnect_all_devices()
    jobs._connection.cancel()
    return None


async def main():
    target = sys.argv[1] if len(sys.argv) > 1 else os.getenv("ZEBRA_IP", "192.168.1.103")
    with tempfile.TemporaryDirectory() as tmp:
        jobs = await connect(target, Path(tmp))
        if jobs is None:
            return
        try:
            while True:
                print_menu(jobs)
                choice = await ask("Qual funcao?")
                if choice in ("0", "q", "sair"):
                    break
                if not choice.isdigit() or not 1 <= int(choice) <= len(MENU):
                    print("  Opcao invalida.")
                    continue
                try:
                    await MENU[int(choice) - 1][1](jobs)
                except PrintJobError as e:
                    print(f"  Nada foi impresso - {type(e).__name__}: {e}")
                except Exception as e:
                    print(f"  Erro: {type(e).__name__}: {e}")
        finally:
            jobs.close()
            await jobs.device_manager._disconnect_all_devices()
            jobs._connection.cancel()
            await asyncio.gather(jobs._connection, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
