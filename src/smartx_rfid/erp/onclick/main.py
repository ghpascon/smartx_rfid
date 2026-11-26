"""OnClick ERP adapter.

Authentication: ``Authorization: Bearer <token>``. The only credential is the token, so it
can be passed as a plain string::

    ERPManager("onclick", "my-token", url="https://onclick.example.com/api")

OnClick has no public URL: ``url`` is mandatory.

Endpoints used (from the partial documentation available so far):

* ``GET /``                                  health check
* ``GET /pedido?nrpedido={n}``               order (204 when it does not exist)
* ``GET /produto/{codprod}``                 product by id
* ``GET /produto/codauxiliar/{codauxiliar}`` product by auxiliary code (``by="sku"``)

Listing endpoints and customers are not known yet, so those standard methods raise
``ERPNotSupportedError``. Add them here as the documentation grows.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, NoReturn
from urllib.parse import quote

from ..base import BaseERP, CustomerLookup, OrderLookup, ProductLookup
from ..exceptions import ERPNotFoundError, ERPNotSupportedError, ERPResponseError
from ..models import Capability, Customer, CustomerFilters, Order, OrderFilters, Product, ProductFilters, RawPage
from . import mappers


class OnClickERP(BaseERP):
    name: ClassVar[str] = "onclick"
    required_credentials: ClassVar[tuple[str, ...]] = ("token",)
    capabilities: ClassVar[frozenset[Capability]] = frozenset()
    default_base_url: ClassVar[str | None] = None  # self-hosted: url is mandatory

    # ------------------------------------------------------------------ #
    # Low-level access (escape hatch for any OnClick endpoint)
    # ------------------------------------------------------------------ #
    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any | None:
        """Call ANY OnClick endpoint and return the decoded JSON (``None`` on HTTP 204).

        await onclick.request("GET", "/produto/123")
        """
        response = await self.http.send(
            method.upper(),
            f"{self.base_url}/{path.lstrip('/')}",
            params=params,
            json=json,
            headers={"Authorization": f"Bearer {self._credentials['token']}", "Accept": "application/json"},
        )
        if response.status_code == 204:
            return None
        self.http.raise_for_status(response)
        return self.http.parse_json(response, self.name)

    async def _get_record(self, path: str, *, params: dict[str, Any] | None = None, what: str) -> dict[str, Any]:
        payload = await self.request("GET", path, params=params)
        if payload is None:
            raise ERPNotFoundError(f"{what} not found", provider=self.name)
        if not isinstance(payload, dict):
            raise ERPResponseError(
                f"Unexpected OnClick response for {what}", provider=self.name, payload=str(payload)[:500]
            )
        return payload

    def _unsupported(self, what: str) -> NoReturn:
        raise ERPNotSupportedError(f"OnClick does not expose {what} yet", provider=self.name)

    async def ping(self) -> bool:
        response = await self.http.send(
            "GET",
            f"{self.base_url}/",
            headers={"Authorization": f"Bearer {self._credentials['token']}"},
        )
        self.http.raise_for_status(response)
        return True

    # ------------------------------------------------------------------ #
    # ORDERS
    # ------------------------------------------------------------------ #
    async def get_raw_order(self, identifier: str | int, *, by: OrderLookup = "id") -> dict[str, Any]:
        # In OnClick the order id and the order number are the same (``nrpedido``).
        return await self._get_record("/pedido", params={"nrpedido": str(identifier)}, what=f"Order {identifier}")

    async def list_raw_orders(
        self,
        filters: OrderFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        self._unsupported("order listing")

    def parse_order(self, raw: dict[str, Any]) -> Order:
        return mappers.map_order(raw)

    # ------------------------------------------------------------------ #
    # PRODUCTS
    # ------------------------------------------------------------------ #
    async def get_raw_product(self, identifier: str | int, *, by: ProductLookup = "id") -> dict[str, Any]:
        value = quote(str(identifier), safe="")
        path = f"/produto/codauxiliar/{value}" if by == "sku" else f"/produto/{value}"
        return await self._get_record(path, what=f"Product {identifier}")

    async def list_raw_products(
        self,
        filters: ProductFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        self._unsupported("product listing")

    def parse_product(self, raw: dict[str, Any]) -> Product:
        return mappers.map_product(raw)

    # ------------------------------------------------------------------ #
    # CUSTOMERS
    # ------------------------------------------------------------------ #
    async def get_raw_customer(self, identifier: str | int, *, by: CustomerLookup = "id") -> dict[str, Any]:
        self._unsupported("customers")

    async def list_raw_customers(
        self,
        filters: CustomerFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        self._unsupported("customers")

    def parse_customer(self, raw: dict[str, Any]) -> Customer:
        self._unsupported("customers")
