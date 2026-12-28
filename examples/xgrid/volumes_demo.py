"""Read-only demo for querying XGRID virtual volumes.

Run from the repository root with ``poetry run python examples/xgrid/volumes_demo.py``.
Set ``XGRID_URL``, ``XGRID_USER``, and ``XGRID_PASSWORD`` in the environment.

Typical list response::

    {"items": [{"id": 71, "code": "CX-000123", "type": "box",
                "status": "active", "object_count": 2,
                "check_status": "pending", "objects": [], "boxes": []}],
     "limit": 100, "offset": 0, "count": 1}

This example only reads data; it does not create, check, or dismantle volumes.
"""

import asyncio
from getpass import getpass
import json
import os
from typing import Any

import httpx

from smartx_rfid.xgrid import XgridAPIError, XgridManager


def print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, default=str))


async def main() -> None:
    url = os.getenv("XGRID_URL", "http://localhost:8000")
    username = os.getenv("XGRID_USER") or input("Usuário XGRID: ").strip()
    password = os.getenv("XGRID_PASSWORD") or getpass("Senha XGRID: ")
    if not username or not password:
        print("Usuário e senha são necessários para continuar.")
        return

    async with XgridManager(url=url, user=username, password=password) as xgrid:
        print("Volumes ativos (GET /api/volumes):")
        result = await xgrid.get_volumes(limit=100, offset=0)
        print_json(result)

        code = input("Código de um volume para consultar detalhes/eventos [Enter para pular]: ").strip()
        if code:
            try:
                print("\nDetalhes (GET /api/volumes/by-code/{volume_code}):")
                print_json(await xgrid.get_volume_by_code(code))
                print("\nEventos (GET /api/volumes/by-code/{volume_code}/events):")
                print_json(await xgrid.get_volume_events_by_code(code))
            except XgridAPIError as exc:
                print(f"Consulta retornou HTTP {exc.status_code}:")
                print_json(exc.to_dict())


def run() -> None:
    try:
        asyncio.run(main())
    except XgridAPIError as exc:
        print(f"Erro HTTP retornado pelo XGRID ({exc.status_code}):")
        print_json(exc.to_dict())
    except httpx.RequestError as exc:
        print(f"Não foi possível conectar ao XGRID: {exc}")


if __name__ == "__main__":
    run()
