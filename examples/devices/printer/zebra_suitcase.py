"""Zebra ZD621R "suitcase": interactive menu with every printer function.

Run, choose the function by number and follow the prompts::

    python examples/devices/printer/zebra_suitcase.py 192.168.1.120

The IP (optionally ``ip:port``) can also be given with the ``ZEBRA_IP`` environment variable. Menu ``0`` leaves.

Notes:
- RFID reads use a ZPL format (``^RFR`` + ``^HV``) and feed one label while reading.
- The ``^RU`` diagnostic returns a 38-bit hexadecimal serial derived from the TID; it is not the full TID and can advance media.
- RFID writes use ``^RS8,,,<attempts>,P``: if the tag cannot be written the printer pauses; use
  the "Pausar / retomar" option (or ``resume()``) to continue.
"""

import asyncio
import logging
import os
import sys

from smartx_rfid.devices import ZebraPrinter
from smartx_rfid.devices.printer.ZEBRA.protocol import build_write_epc_format

logging.basicConfig(level=logging.WARNING, format="%(asctime)s - %(levelname)s - %(message)s", datefmt="%H:%M:%S")

# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #
LIVE_EVENTS = {"status", "print_sent", "print_success", "print_error", "print_sent_error", "message"}
job_results: dict[str, tuple[str, object]] = {}
job_done = asyncio.Event()


def on_event(device: dict, event_type: str, event_data=None):
    if event_type in ("print_success", "print_error", "print_sent_error"):
        job_results[event_data["id"]] = (event_type, event_data)
        job_done.set()
    if event_type in LIVE_EVENTS:
        print(f"      [evento] {event_type}: {event_data}")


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


def show(title: str, data) -> None:
    print(f"\n  {title}")
    if isinstance(data, dict):
        for key, value in data.items():
            print(f"    {key:<22} {value}")
    else:
        print(f"    {data}")


def ok(result: bool) -> None:
    print("  Enviado." if result else "  Falhou (impressora desconectada?).")


async def wait_job(print_id: str, timeout: float = 60.0) -> None:
    """Wait for the result of a tracked job."""
    try:
        async with asyncio.timeout(timeout):
            while print_id not in job_results:
                job_done.clear()
                await job_done.wait()
    except TimeoutError:
        print("  Tempo esgotado aguardando a impressora.")
        return
    kind, data = job_results.pop(print_id)
    if kind == "print_success":
        print("  Concluido com sucesso.")
    else:
        print(f"  Erro: {data}")
        print("  Se a impressora pausou, use a opcao de retomar (ou cancelar) no menu.")


# --------------------------------------------------------------------------- #
# Functions
# --------------------------------------------------------------------------- #
async def info(printer: ZebraPrinter) -> None:
    device_info = await printer.get_device_info() or {}
    serial = await printer.get_serial_number()
    show("Impressora", {"serial": serial, **device_info, "ip": f"{printer.ip}:{printer.port}"})


async def status(printer: ZebraPrinter) -> None:
    current = await printer.get_printer_status()
    if current is None:
        print("  Sem resposta da impressora.")
        return
    show("Status", current.as_dict())


async def read_rfid(printer: ZebraPrinter) -> None:
    area = (await ask("Ler qual dado? (epc/tid)", "epc")).lower()
    if area not in ("epc", "tid"):
        print("  Escolha invalida. Digite epc ou tid.")
        return
    print("  Posicione a etiqueta na antena. A impressora vai avancar uma etiqueta...")
    tag = await printer.read_rfid((area,))
    if tag is None:
        print("  Sem resposta (tempo esgotado).")
        return
    show("Tag lida" + (" (com falha)" if tag["error"] else ""), {k: v for k, v in tag.items() if k != "error"})


async def read_ru_serial(printer: ZebraPrinter) -> None:
    print("  ^RU gera um serial hexadecimal de 38 bits derivado do TID; nao retorna o TID completo nem grava no EPC.")
    if (await ask("Executar leitura ^RU? Pode avancar uma etiqueta (s/n)", "n")).lower() != "s":
        print("  Leitura ^RU cancelada.")
        return
    result = await printer.read_unique_rfid_serial()
    if result is None:
        print("  Sem resposta da impressora.")
        return
    show("Serial unico derivado do TID (^RU/#H)", result)


async def write_epc(printer: ZebraPrinter) -> None:
    epc = await ask("EPC em hexadecimal (multiplo de 4 caracteres)", "E2000000000000000000000A")
    text = await ask("Texto impresso na etiqueta (vazio = nenhum)", epc)
    attempts = await ask_int("Tentativas por etiqueta", 1)
    success, result = printer.write_epc(epc, text or None, attempts=attempts)
    if not success:
        print(f"  Nao enviado: {result}")
        return
    print(f"  Gravando (id {result[:8]})...")
    await wait_job(result)


async def print_label(printer: ZebraPrinter) -> None:
    text = await ask("Texto da etiqueta", "Ola, Zebra!")
    copies = await ask_int("Copias", 1)
    zpl = f"^XA^FO40,40^A0N,50,50^FD{text.replace('^', '')}^FS^PQ{max(copies, 1)}^XZ"
    success, result = printer.print(zpl)
    if not success:
        print(f"  Nao enviado: {result}")
        return
    print(f"  Imprimindo (id {result[:8]})...")
    await wait_job(result)


async def print_list(printer: ZebraPrinter) -> None:
    start = await ask("EPC inicial em hexadecimal", "E20000000000000000000001")
    count = await ask_int("Quantidade de etiquetas", 3)
    prefix = start[:-4]
    sequence = int(start[-4:], 16)
    jobs = []
    for i in range(count):
        epc = f"{prefix}{(sequence + i) & 0xFFFF:04X}"
        jobs.append(build_write_epc_format(epc, epc))
    ids = printer.add_to_print_queue(jobs)
    print(f"  {len(ids)} etiquetas na fila. Acompanhe pelos eventos acima.")
    for print_id in ids:
        await wait_job(print_id, timeout=120)


async def write_user(printer: ZebraPrinter) -> None:
    data = await ask("Dados em hexadecimal (multiplo de 4 caracteres)", "AABBCCDD")
    block = await ask_int("Bloco inicial (palavra de 16 bits)", 0)
    success, result = printer.write_user_memory(data, "user", start_block=block)
    if not success:
        print(f"  Nao enviado: {result}")
        return
    await wait_job(result)


async def queue(printer: ZebraPrinter) -> None:
    print(f"  Jobs na fila: {printer.print_queue_size}")
    if printer.print_queue_size and (await ask("Limpar a fila? (s/n)", "n")).lower() == "s":
        print(f"  Removidos: {printer.clear_print_queue()}")


async def pause_resume(printer: ZebraPrinter) -> None:
    action = await ask("1 = pausar, 2 = retomar", "2")
    ok(await (printer.pause() if action == "1" else printer.resume()))


async def cancel(printer: ZebraPrinter) -> None:
    ok(await printer.cancel_print())


async def feed(printer: ZebraPrinter) -> None:
    ok(await printer.feed())


async def backfeed_sequence(printer: ZebraPrinter) -> None:
    print("  A=depois, B=antes, N=normal, O=desativado ou percentual 10-90.")
    print("  ~JS configura o backfeed automatico; nao recua a etiqueta imediatamente.")
    value = await ask("Sequencia de backfeed", "N")
    try:
        ok(await printer.set_backfeed_sequence(value))
    except ValueError as e:
        print(f"  Valor invalido: {e}")


async def calibrate(printer: ZebraPrinter) -> None:
    action = await ask("1 = calibrar midia, 2 = calibrar RFID", "1")
    ok(await (printer.calibrate() if action == "1" else printer.calibrate_rfid()))


async def rfid_power(printer: ZebraPrinter) -> None:
    show("Potencia RFID (dBm)", await printer.get_rfid_power())
    value = await ask("Nova potencia 0-30 (vazio = manter)")
    if value:
        try:
            ok(await printer.set_rfid_power(int(value)))
        except ValueError as e:
            print(f"  {e}")


async def errors(printer: ZebraPrinter) -> None:
    result = await printer.get_error_status()
    show("Erros e avisos", result if result is not None else "Sem resposta da impressora.")


async def sgd(printer: ZebraPrinter) -> None:
    name = await ask("Variavel SGD", "device.host_status")
    value = await ask("Novo valor (vazio = apenas ler)")
    try:
        if value:
            ok(await printer.set_variable(name, value))
        else:
            show(name, await printer.get_variable(name))
    except ValueError as e:
        print(f"  {e}")


async def config_label(printer: ZebraPrinter) -> None:
    ok(await printer.print_config_label())


async def restart(printer: ZebraPrinter) -> None:
    if (await ask("Reiniciar a impressora? (s/n)", "n")).lower() == "s":
        ok(await printer.restart())


MENU = [
    ("Informacoes e numero de serie", info),
    ("Status atual", status),
    ("Ler EPC / TID da tag", read_rfid),
    ("Ler serial unico derivado do TID (^RU)", read_ru_serial),
    ("Gravar EPC (e imprimir texto)", write_epc),
    ("Imprimir etiqueta de texto", print_label),
    ("Imprimir lista de EPCs sequenciais (fila)", print_list),
    ("Gravar memoria USER", write_user),
    ("Ver / limpar fila de impressao", queue),
    ("Pausar / retomar", pause_resume),
    ("Cancelar todas as impressoes", cancel),
    ("Avancar uma etiqueta", feed),
    ("Configurar backfeed automatico (~JS)", backfeed_sequence),
    ("Calibrar midia / RFID", calibrate),
    ("Potencia RFID (ler / alterar)", rfid_power),
    ("Erros e avisos da impressora", errors),
    ("Variavel SGD (ler / alterar)", sgd),
    ("Imprimir etiqueta de configuracao", config_label),
    ("Reiniciar impressora", restart),
]


def print_menu(printer: ZebraPrinter) -> None:
    state = printer.last_status.label if printer.last_status else "desconectada"
    print("\n" + "=" * 52)
    print(f"  ZEBRA ZD621R  |  {printer.ip}  |  {state}  |  SN {printer.serial_number or '-'}")
    print("=" * 52)
    for number, (title, _) in enumerate(MENU, start=1):
        print(f"  {number:>2}  {title}")
    print("   0  Sair")


async def main():
    target = sys.argv[1] if len(sys.argv) > 1 else os.getenv("ZEBRA_IP", "192.168.1.103")
    ip, _, port = target.partition(":")
    printer = ZebraPrinter(ip=ip, name="ZD621R", port=int(port or 9100), poll_interval=0.5)
    printer.on_event = on_event
    connection = asyncio.create_task(printer.connect())

    print(f"Conectando em {ip}:{printer.port} ...")
    try:
        async with asyncio.timeout(15):
            while not (printer.is_connected and printer.last_status):
                await asyncio.sleep(0.2)
    except TimeoutError:
        print("Nao foi possivel conectar. Verifique o IP e a rede.")
        await printer.close()
        connection.cancel()
        return

    try:
        while True:
            print_menu(printer)
            choice = await ask("Qual funcao?")
            if choice in ("0", "q", "sair"):
                break
            if not choice.isdigit() or not 1 <= int(choice) <= len(MENU):
                print("  Opcao invalida.")
                continue
            try:
                await MENU[int(choice) - 1][1](printer)
            except Exception as e:
                print(f"  Erro: {type(e).__name__}: {e}")
    finally:
        await printer.close()
        connection.cancel()
        await asyncio.gather(connection, return_exceptions=True)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
