from typing import Any
from urllib.parse import quote

from .endpoint_base import XgridEndpointMixin
from .payloads import ObjectPayload


class ObjectsAPI(XgridEndpointMixin):
    """Consultas e operações principais de objetos RFID."""

    async def get_objects_page(
        self,
        *,
        model_id: int | None = None,
        category_id: int | None = None,
        location_id: int | None = None,
        branch_id: int | None = None,
        status_id: int | None = None,
        no_status: bool = False,
        q: str | None = None,
        unseen_days: int | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> Any:
        """Busca uma página de objetos com filtros combináveis.

        ``q`` aceita texto de pesquisa; ``no_status=True`` limita a objetos sem
        status; ``unseen_days`` filtra objetos não vistos há essa quantidade de
        dias (0–3650). IDs são opcionais e limit/offset paginam o resultado.

        Exemplo de retorno: ``{"items": [{"id": 1, "model_id": 20,
        "unique_code": "PATRIMONIO-0001", "epc": "000000000000000000000001"}],
        "total": 1}``. A forma final segue a resposta atual do servidor.
        """
        return await self._request(
            "GET",
            "api/objects/get_objects_page",
            params=self._clean_params(
                {
                    "model_id": model_id,
                    "category_id": category_id,
                    "location_id": location_id,
                    "branch_id": branch_id,
                    "status_id": status_id,
                    "no_status": no_status,
                    "q": q,
                    "unseen_days": unseen_days,
                    "limit": limit,
                    "offset": offset,
                }
            ),
        )

    async def get_object_by_id(self, object_id: int) -> Any:
        """Busca um objeto pelo ID."""
        return await self._request("GET", f"api/objects/get_object_by_id/{object_id}")

    async def get_object_by_epc(self, epc: str) -> Any:
        """Busca objeto pela EPC (até 24 caracteres conforme o modelo OpenAPI)."""
        return await self._request("GET", f"api/objects/get_object_by_epc/{quote(epc, safe='')}")

    async def get_object_by_tid(self, tid: str) -> Any:
        """Busca objeto pela TID (até 24 caracteres conforme o modelo OpenAPI)."""
        return await self._request("GET", f"api/objects/get_object_by_tid/{quote(tid, safe='')}")

    async def get_object_by_unique_code(self, unique_code: str) -> Any:
        """Busca objeto pelo Código único, que pode ter até 100 caracteres."""
        return await self._request(
            "GET",
            f"api/objects/get_object_by_unique_code/{quote(unique_code, safe='')}",
        )

    async def get_objects_by_unique_codes(self, unique_codes: list[str]) -> Any:
        """Busca vários objetos pelo Código único.

        Args:
            unique_codes: Lista de códigos únicos; o corpo enviado é a própria
                lista JSON, por exemplo ``["PATRIMONIO-0001", "PATRIMONIO-0002"]``.

        Retorna os objetos encontrados e visíveis ao usuário.
        """
        return await self._request(
            "POST",
            "api/objects/get_objects_by_unique_codes",
            json=unique_codes,
        )

    async def add_object(self, payload: ObjectPayload) -> Any:
        """Cadastra um objeto RFID.

        Obrigatórios: ``model_id`` e ``base_location_id``. Opcionais:
        ``current_location_id``, ``status_id``, ``unique_code`` (até 100),
        ``epc``/``tid`` (até 24) e ``extra`` (objeto JSON).

        Exemplo de payload: ``{"model_id": 20, "base_location_id": 10,
        "unique_code": "PATRIMONIO-0001", "epc": "000000000000000000000001",
        "tid": null}``. Retorna o resultado/objeto criado conforme a API.
        """
        return await self._request("POST", "api/objects/add_object", json=payload)

    async def add_objects_bulk(self, objects: list[ObjectPayload]) -> Any:
        """Cadastra vários objetos; envia uma lista JSON de ObjectPayload.

        Cada item precisa de ``model_id`` e ``base_location_id``. Os outros
        campos são os mesmos de ``add_object``. Retorna o resultado do lote.
        """
        return await self._request("POST", "api/objects/add_bulk", json=objects)

    async def register_by_rule(
        self,
        device_serial_number: str,
        tags: list[dict[str, Any]],
    ) -> Any:
        """Cadastra tags desconhecidas usando as regras e a ação configuradas no XGRID.

        O XGRID resolve o modelo de cada EPC. O cliente envia apenas o serial do
        dispositivo e as tags; não envia IDs de regra, modelo ou local base.

        Exemplo de retorno: ``{"created_count": 1, "rules": [...],
        "action": {...}, "tags": [{"epc": "3034257bf7194e4000000001",
        "object_id": 501, "model_id": 42, "rule_id": 8, "status": "created"}]}``.
        """
        return await self._request(
            "POST",
            "api/devices/register_by_rule",
            json={"device_serial_number": device_serial_number, "tags": tags},
        )

    async def update_object(self, object_id: int, payload: ObjectPayload) -> Any:
        """Atualiza um objeto pelo ID, enviando os campos do schema ObjectPayload."""
        return await self._request(
            "PUT",
            f"api/objects/update_object/{object_id}",
            json=payload,
        )

    async def delete_object(self, object_id: int) -> Any:
        """Remove um objeto pelo ID; exige permissão de exclusão no XGRID."""
        return await self._request("DELETE", f"api/objects/delete_object/{object_id}")
