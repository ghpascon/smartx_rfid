from typing import Any
from urllib.parse import quote

from .endpoint_base import XgridEndpointMixin
from .payloads import EncodingRuleCreatePayload, EncodingRulePayload


class EncodingRulesAPI(XgridEndpointMixin):
    """Consulta e manutenção de regras de codificação de produto."""

    async def get_encoding_types(self) -> Any:
        """Lista os tipos suportados pela API, por exemplo ``["gtin", "renner", "rchlo", "split"]``."""
        return await self._request("GET", "api/encoding_rules/types")

    async def lookup_encoding_rule(self, code: str) -> Any:
        """Resolve um código segundo as regras cadastradas (SKU ou código auxiliar)."""
        return await self._request("GET", f"api/encoding_rules/lookup/{quote(code, safe='')}")

    async def get_encoding_rules(
        self,
        model_id: int | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> Any:
        """Lista regras, opcionalmente filtradas por modelo.

        Args:
            model_id: ID do modelo (opcional).
            limit: Máximo de resultados (1–500; padrão 200).
            offset: Quantos registros ignorar (padrão 0).

        Exemplo de item: ``{"id": 7, "code_type": "sku", "code": "CAM-01",
        "encoding_type": "gtin", "name": "GTIN camisa", "model_id": 20}``.
        """
        return await self._request(
            "GET",
            "api/encoding_rules/get_encoding_rules",
            params=self._clean_params({"model_id": model_id, "limit": limit, "offset": offset}),
        )

    async def add_encoding_rule(self, payload: EncodingRuleCreatePayload) -> Any:
        """Cria uma regra de codificação.

        Campos obrigatórios: ``code_type`` (``sku``/``auxiliary``), ``code``,
        ``encoding_type`` (``gtin``/``renner``/``rchlo``/``split``), ``name`` e
        ``model_id``. ``description`` é opcional.
        """
        return await self._request("POST", "api/encoding_rules/add_encoding_rule", json=payload)

    async def update_encoding_rule(self, rule_id: int, payload: EncodingRulePayload) -> Any:
        """Atualiza a regra ``rule_id``; recebe code_type, code, encoding_type, name e description."""
        return await self._request(
            "PUT",
            f"api/encoding_rules/update_encoding_rule/{rule_id}",
            json=payload,
        )

    async def delete_encoding_rule(self, rule_id: int) -> Any:
        """Remove uma regra de codificação pelo ID."""
        return await self._request("DELETE", f"api/encoding_rules/delete_encoding_rule/{rule_id}")
