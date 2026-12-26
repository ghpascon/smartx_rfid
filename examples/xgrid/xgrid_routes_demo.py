"""Demonstra cadastro de objeto e rotas de codificação do XGRID local.

Execute da raiz do projeto com `poetry run python examples/xgrid/xgrid_routes_demo.py`.
As operações de cadastro alteram os dados do servidor; o exemplo pede confirmação.
"""

import asyncio
from getpass import getpass
import json
import os
from typing import Any, cast

import httpx

from smartx_rfid.xgrid import (
    EncodingCodeType,
    EncodingRuleCreatePayload,
    EncodingType,
    ObjectPayload,
    XgridAPIError,
    XgridManager,
)

XGRID_URL = "http://localhost:8000"
ENCODING_CODE_TYPES = ("sku", "auxiliary")
ENCODING_TYPES = ("gtin", "renner", "rchlo", "split")


def print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


def as_records(response: Any, *preferred_keys: str) -> list[dict[str, Any]]:
    """Normalize common list/data/content wrappers from API list responses."""
    current = response
    keys = (*preferred_keys, "items", "data", "content", "results")
    for _ in range(5):
        if isinstance(current, list):
            return [item for item in current if isinstance(item, dict)]
        if not isinstance(current, dict):
            return []
        nested = next((current[key] for key in keys if key in current), None)
        if nested is None:
            return [current] if "id" in current else []
        current = nested
    return []


def record_id(record: dict[str, Any]) -> int | None:
    value = record.get("id")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def choose_record(records: list[dict[str, Any]], label: str) -> dict[str, Any] | None:
    usable = [(record_id(record), record) for record in records]
    usable = [(item_id, record) for item_id, record in usable if item_id is not None]
    if not usable:
        print(f"Nenhum(a) {label} com ID foi encontrado(a) no XGRID.")
        return None

    print(f"\n{label.capitalize()} disponíveis:")
    for item_id, record in usable:
        name = record.get("name") or record.get("description") or "(sem nome)"
        extra = f" | SKU: {record['sku']}" if record.get("sku") else ""
        print(f"  ID {item_id}: {name}{extra}")

    valid_ids = {item_id for item_id, _ in usable}
    while True:
        answer = input(f"Informe o ID do(a) {label} (ou Enter para cancelar): ").strip()
        if not answer:
            return None
        try:
            selected_id = int(answer)
        except ValueError:
            print("Digite um ID numérico.")
            continue
        if selected_id not in valid_ids:
            print("Esse ID não está na lista carregada do XGRID.")
            continue
        return next(record for item_id, record in usable if item_id == selected_id)


def ask_text(prompt: str, *, max_length: int, optional: bool = False) -> str | None:
    while True:
        value = input(prompt).strip()
        if not value and optional:
            return None
        if not value:
            print("Esse campo é obrigatório.")
            continue
        if len(value) > max_length:
            print(f"Use no máximo {max_length} caracteres.")
            continue
        return value


def ask_choice(prompt: str, choices: tuple[str, ...]) -> str:
    options = "/".join(choices)
    while True:
        value = input(f"{prompt} ({options}): ").strip().lower()
        if value in choices:
            return value
        print(f"Escolha uma opção válida: {options}.")


def confirm(prompt: str) -> bool:
    return input(f"{prompt} [s/N]: ").strip().casefold() in {"s", "sim", "y", "yes"}


async def simulate_object_registration(xgrid: XgridManager) -> None:
    """Load IDs from the server, collect the remaining fields, then create an object."""
    print("\nCarregando categorias, modelos e locais cadastrados no XGRID...")
    categories = as_records(await xgrid.get_categories(limit=500), "categories")
    category = choose_record(categories, "categoria")
    if category is None:
        print("Cadastro cancelado: escolha de categoria não concluída.")
        return

    category_id = record_id(category)
    assert category_id is not None
    models = as_records(
        await xgrid.get_models(category_id=category_id, limit=500),
        "models",
    )
    model = choose_record(models, "modelo")
    if model is None:
        print("Cadastro cancelado: não há modelo selecionado.")
        return

    locations = as_records(await xgrid.get_locations(limit=500), "locations")
    location = choose_record(locations, "local base")
    if location is None:
        print("Cadastro cancelado: não há local selecionado.")
        return

    model_id = record_id(model)
    base_location_id = record_id(location)
    assert model_id is not None and base_location_id is not None

    print("\nInforme os identificadores do objeto (campos opcionais; limites do OpenAPI).")
    unique_code = ask_text("Código único [Enter para pular]: ", max_length=100, optional=True)
    epc = ask_text("EPC [Enter para pular]: ", max_length=24, optional=True)
    tid = ask_text("TID [Enter para pular]: ", max_length=24, optional=True)

    payload: ObjectPayload = {
        "model_id": model_id,
        "base_location_id": base_location_id,
    }
    if unique_code:
        payload["unique_code"] = unique_code
    if epc:
        payload["epc"] = epc
    if tid:
        payload["tid"] = tid

    print("\nPayload que será enviado para POST /api/objects/add_object:")
    print_json(payload)
    if not confirm("Confirmar cadastro real no servidor local?"):
        print("Cadastro cancelado; nenhuma chamada de criação foi enviada.")
        return

    result = await xgrid.add_object(payload)
    print("\nResposta do cadastro:")
    print_json(result)


async def test_encoding_routes(xgrid: XgridManager) -> None:
    """Exercise encoding type/list/lookup routes, with optional rule creation."""
    print("\nTipos de codificação disponíveis (GET /api/encoding_rules/types):")
    print_json(await xgrid.get_encoding_types())

    print("\nRegras existentes (GET /api/encoding_rules/get_encoding_rules):")
    rules = await xgrid.get_encoding_rules(limit=500)
    print_json(rules)

    code = ask_text(
        "Código para testar lookup (SKU ou código auxiliar; Enter para pular): ",
        max_length=100,
        optional=True,
    )
    if code:
        try:
            result = await xgrid.lookup_encoding_rule(code)
        except XgridAPIError as exc:
            print(f"Lookup retornou HTTP {exc.status_code}:")
            print_json(exc.to_dict())
        else:
            print("Resposta de GET /api/encoding_rules/lookup/{code}:")
            print_json(result)

    if not confirm("Também deseja testar POST de criação de regra de codificação?"):
        return

    models = as_records(await xgrid.get_models(limit=500), "models")
    model = choose_record(models, "modelo para a regra")
    if model is None:
        print("Criação da regra cancelada: nenhum modelo selecionado.")
        return
    model_id = record_id(model)
    assert model_id is not None

    payload: EncodingRuleCreatePayload = {
        "code_type": cast(EncodingCodeType, ask_choice("Tipo de código", ENCODING_CODE_TYPES)),
        "code": cast(str, ask_text("Código da regra: ", max_length=100)),
        "encoding_type": cast(EncodingType, ask_choice("Tipo de codificação", ENCODING_TYPES)),
        "name": cast(str, ask_text("Nome da regra: ", max_length=100)),
        "model_id": model_id,
    }
    description = ask_text("Descrição [Enter para pular]: ", max_length=255, optional=True)
    if description:
        payload["description"] = description

    print("\nPayload que será enviado para POST /api/encoding_rules/add_encoding_rule:")
    print_json(payload)
    if not confirm("Confirmar criação real da regra no servidor local?"):
        print("Criação cancelada; nenhuma chamada de cadastro da regra foi enviada.")
        return

    result = await xgrid.add_encoding_rule(payload)
    print("\nResposta da criação da regra:")
    print_json(result)


async def main() -> None:
    print(f"Exemplo interativo do XGRID em {XGRID_URL}")
    print("Credenciais: use XGRID_USER/XGRID_PASSWORD no ambiente ou informe-as abaixo.")
    username = os.getenv("XGRID_USER") or input("Usuário XGRID: ").strip()
    password = os.getenv("XGRID_PASSWORD") or getpass("Senha XGRID: ")
    if not username or not password:
        print("Usuário e senha são necessários para continuar.")
        return

    async with XgridManager(url=XGRID_URL, user=username, password=password) as xgrid:
        print("\nValidando autenticação...")
        print_json(await xgrid.test_auth())

        print("\nEscolha o teste:")
        print("  1 - Simular cadastro de objeto (cria registro após confirmação)")
        print("  2 - Testar consultas de codificação e, opcionalmente, criar regra")
        action = input("Opção [1/2]: ").strip()
        if action == "1":
            await simulate_object_registration(xgrid)
        elif action == "2":
            await test_encoding_routes(xgrid)
        else:
            print("Opção não selecionada; encerrando sem alterações.")


def run() -> None:
    try:
        asyncio.run(main())
    except XgridAPIError as exc:
        print(f"\nErro HTTP retornado pelo XGRID ({exc.status_code}):")
        print_json(exc.to_dict())
    except httpx.RequestError as exc:
        print(f"\nNão foi possível conectar ao XGRID em {XGRID_URL}: {exc}")


if __name__ == "__main__":
    run()
