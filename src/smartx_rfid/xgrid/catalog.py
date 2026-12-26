from typing import Any
from urllib.parse import quote

from .endpoint_base import XgridEndpointMixin


class CatalogAPI(XgridEndpointMixin):
    """Leituras de filiais, locais, categorias e modelos."""

    async def get_branches(
        self,
        limit: int = 100,
        offset: int = 0,
    ) -> Any:
        """Lista filiais visíveis para o usuário.

        Args:
            limit: Máximo de resultados (1–500; padrão 100).
            offset: Quantos registros ignorar (padrão 0).
        Exemplo de item retornado: ``{"id": 5, "name": "Principal",
        "description": null}``.
        """
        return await self._request(
            "GET",
            "api/branches/get_branches",
            params={"limit": limit, "offset": offset},
        )

    async def get_locations(self, branch_id: int | None = None, limit: int = 100, offset: int = 0) -> Any:
        """Lista locais acessíveis ao usuário.

        Args:
            branch_id: ID da filial (opcional).
            limit: Máximo de resultados (1–500; padrão 100).
            offset: Quantos registros ignorar (padrão 0).

        Exemplo de item retornado: ``{"id": 10, "name": "Sala", "description": null,
        "branch_id": 5, "branch_name": "Principal",
        "latitude": -23.6415, "longitude": -46.6652}``.
        """
        return await self._request(
            "GET",
            "api/locations/get_locations",
            params=self._clean_params({"branch_id": branch_id, "limit": limit, "offset": offset}),
        )

    async def get_location_by_id(self, location_id: int) -> Any:
        """Busca um local pelo ID (``location_id``). Retorna o objeto do local."""
        return await self._request("GET", f"api/locations/get_location_by_id/{location_id}")

    async def get_location_by_name(self, name: str) -> Any:
        """Busca local pelo nome; caracteres especiais são codificados na URL."""
        return await self._request("GET", f"api/locations/get_locations_by_name/{quote(name, safe='')}")

    async def get_categories(self, limit: int = 100, offset: int = 0) -> Any:
        """Lista categorias.

        Args:
            limit: Máximo de resultados (1–500; padrão 100).
            offset: Quantos registros ignorar (padrão 0).

        Exemplo de item: ``{"id": 3, "name": "Eletrônicos", "description": null}``.
        """
        return await self._request(
            "GET",
            "api/categories/get_categories",
            params={"limit": limit, "offset": offset},
        )

    async def get_category_by_id(self, category_id: int) -> Any:
        """Busca uma categoria pelo ID."""
        return await self._request("GET", f"api/categories/get_category_by_id/{category_id}")

    async def get_category_by_name(self, name: str) -> Any:
        """Busca categoria pelo nome; caracteres especiais são codificados na URL."""
        return await self._request("GET", f"api/categories/get_category_by_name/{quote(name, safe='')}")

    async def get_models(
        self,
        category_id: int | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Any:
        """Lista modelos, opcionalmente filtrados por categoria.

        Args:
            category_id: ID da categoria (opcional).
            limit: Máximo de resultados (1–500; padrão 100).
            offset: Quantos registros ignorar (padrão 0).

        Exemplo de item: ``{"id": 20, "name": "Camisa", "sku": "CAM-01",
        "category_id": 3, "description": null}``.
        """
        return await self._request(
            "GET",
            "api/models/get_models",
            params=self._clean_params({"category_id": category_id, "limit": limit, "offset": offset}),
        )

    async def get_model_by_id(self, model_id: int) -> Any:
        """Busca modelo pelo ID."""
        return await self._request("GET", f"api/models/get_model_by_id/{model_id}")

    async def get_model_by_name(self, name: str) -> Any:
        """Busca modelo pelo nome; caracteres especiais são codificados na URL."""
        return await self._request("GET", f"api/models/get_model_by_name/{quote(name, safe='')}")

    async def get_model_by_sku(self, sku: str) -> Any:
        """Busca modelo pelo SKU."""
        return await self._request("GET", f"api/models/get_model_by_sku/{quote(sku, safe='')}")

    async def get_model_by_code(self, code: str) -> Any:
        """Resolve SKU ou código auxiliar (EAN/código de fornecedor) para um modelo."""
        return await self._request("GET", f"api/models/get_model_by_code/{quote(code, safe='')}")

    async def get_model_by_aux_code(self, code: str) -> Any:
        """Busca modelo por um código auxiliar cadastrado."""
        return await self._request("GET", f"api/models/get_model_by_aux_code/{quote(code, safe='')}")

    async def get_statuses(self, limit: int = 100, offset: int = 0) -> Any:
        """Lista status."""
        return await self._request(
            "GET",
            "api/statuses/get_statuses",
            params={"limit": limit, "offset": offset},
        )
