"""Omie ERP adapter (https://developer.omie.com.br/service-list/).

Authentication: ``app_key`` + ``app_secret`` sent in the JSON body of every call.
Credentials accepted by :class:`OmieERP`:

* ``{"app_key": "...", "app_secret": "..."}``
* ``"app_key:app_secret"`` (compact string form)

Every Omie call is ``POST {base_url}/{service}/`` with the body
``{"call": <Method>, "app_key": ..., "app_secret": ..., "param": [{...}]}``.
Business errors come back as ``{"faultstring": "...", "faultcode": "..."}`` and
are translated to the standard exceptions.

Official limits: max 100 records per page; 960 req/min per IP and 4 concurrent
requests per IP + app_key + method. Concurrency is capped by ``max_concurrency``.
"""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from collections.abc import Mapping
from datetime import date
from typing import Any, ClassVar

import httpx

from ..base import BaseERP, CustomerLookup, OrderLookup, ProductLookup
from ..exceptions import (
    ERPAuthenticationError,
    ERPConfigurationError,
    ERPError,
    ERPNotFoundError,
    ERPNotSupportedError,
    ERPRateLimitError,
    ERPResponseError,
    ERPValidationError,
)
from ..models import (
    Capability,
    Customer,
    CustomerFilters,
    Order,
    OrderFilters,
    Page,
    Product,
    ProductFilters,
    RawPage,
    StockBalance,
)
from . import mappers

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://app.omie.com.br/api/v1/"

# Service endpoints
EP_ORDERS = "produtos/pedido"
EP_PRODUCTS = "geral/produtos"
EP_CUSTOMERS = "geral/clientes"
EP_STOCK = "estoque/consulta"
EP_STAGES = "produtos/etapafat"

# Markers matched against the accent-folded, lowercase ``faultstring``.
_NOT_FOUND_MARKERS = ("nao cadastrado", "nao encontrad", "nao existem registros", "nao existe ")
_AUTH_MARKERS = ("app_key", "app_secret", "app key", "application key", "chave de acesso")
_RATE_LIMIT_MARKERS = ("redundante", "too many requests", "bloqueada por consumo", "limite de requisi")


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()


class OmieERP(BaseERP):
    name: ClassVar[str] = "omie"
    required_credentials: ClassVar[tuple[str, ...]] = ("app_key", "app_secret")
    capabilities: ClassVar[frozenset[Capability]] = frozenset({Capability.STOCK})
    max_page_size: ClassVar[int] = 100
    default_base_url: ClassVar[str | None] = DEFAULT_BASE_URL

    def __init__(
        self,
        credentials: str | Mapping[str, Any],
        *,
        base_url: str | None = None,
        max_concurrency: int = 4,
        timeout: float = 30.0,
        max_retries: int = 3,
        http_client: httpx.AsyncClient | None = None,
        include_customer_name: bool = True,
    ) -> None:
        """
        Args:
            include_customer_name: Omie orders only carry the customer id. When ``True`` (default)
                ``get_order``/``list_orders`` fetch the customer (cached, one call per distinct id) to
                fill ``Order.customer_name``. Use ``False`` to skip the extra requests.
        """
        super().__init__(
            credentials, base_url=base_url, timeout=timeout, max_retries=max_retries, http_client=http_client
        )
        self.include_customer_name = include_customer_name
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._customer_names: dict[str, str | None] = {}

    @classmethod
    def credentials_from_string(cls, value: str) -> dict[str, Any]:
        app_key, sep, app_secret = value.partition(":")
        if not sep or not app_key.strip() or not app_secret.strip():
            raise ERPConfigurationError(
                "Omie string credentials must follow the format 'app_key:app_secret' (or pass a dict)",
                provider=cls.name,
            )
        return {"app_key": app_key.strip(), "app_secret": app_secret.strip()}

    # ------------------------------------------------------------------ #
    # Low-level access (escape hatch for any Omie method)
    # ------------------------------------------------------------------ #
    async def call(self, service: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Call ANY Omie method and return the original JSON body.

        Use it for Omie-specific features not covered by the standard contract::

            await omie.call("financas/contareceber", "ListarContasReceber", {"pagina": 1})
        """
        body = {
            "call": method,
            "app_key": self._credentials["app_key"],
            "app_secret": self._credentials["app_secret"],
            "param": [params or {}],
        }
        url = f"{self.base_url}/{service.strip('/')}/"
        async with self._semaphore:
            response = await self.http.send("POST", url, json=body, headers={"Content-Type": "application/json"})

        try:
            payload = response.json()
        except ValueError:
            payload = None

        if isinstance(payload, dict) and payload.get("faultstring"):
            raise self._fault_to_error(payload, response.status_code)
        if response.status_code >= 400:
            self.http.raise_for_status(response)
        if not isinstance(payload, dict):
            raise ERPResponseError(
                "Unexpected Omie response",
                provider=self.name,
                status_code=response.status_code,
                payload=response.text[:500],
            )
        return payload

    def _fault_to_error(self, payload: dict[str, Any], status: int) -> ERPError:
        message = str(payload.get("faultstring"))
        folded = _fold(message)
        kwargs: dict[str, Any] = {"provider": self.name, "status_code": status, "payload": payload}
        if any(marker in folded for marker in _RATE_LIMIT_MARKERS):
            return ERPRateLimitError(message, **kwargs)
        if any(marker in folded for marker in _AUTH_MARKERS):
            return ERPAuthenticationError(message, **kwargs)
        if any(marker in folded for marker in _NOT_FOUND_MARKERS):
            return ERPNotFoundError(message, **kwargs)
        return ERPValidationError(message, **kwargs)

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    @staticmethod
    def _to_int(value: str | int, label: str) -> int:
        try:
            return int(str(value).strip())
        except ValueError as exc:
            raise ERPValidationError(f"{label} must be numeric for Omie, got {value!r}", provider="omie") from exc

    async def _list(
        self,
        service: str,
        method: str,
        list_key: str,
        params: dict[str, Any],
        page: int,
        page_size: int | None,
    ) -> RawPage:
        page, size = self.normalize_page(page, page_size)
        request = {"pagina": page, "registros_por_pagina": size, **params}
        try:
            body = await self.call(service, method, request)
        except ERPNotFoundError:
            # Omie answers with a fault when a query has no records.
            return RawPage(items=[], page=page, page_size=size, total_pages=0, total_items=0)
        return RawPage(
            items=body.get(list_key) or [],
            page=int(body.get("pagina") or page),
            page_size=size,
            total_pages=body.get("total_de_paginas"),
            total_items=body.get("total_de_registros"),
        )

    @staticmethod
    def _apply_period(
        params: dict[str, Any],
        *,
        created_from: date | None = None,
        created_to: date | None = None,
        updated_from: date | None = None,
        updated_to: date | None = None,
    ) -> None:
        """Omie shares one date window (``filtrar_por_data_de/ate``) for inclusion/alteration."""
        creation = created_from or created_to
        update = updated_from or updated_to
        if not (creation or update):
            return
        if creation and update:
            raise ERPNotSupportedError("Omie cannot combine created_* and updated_* filters", provider="omie")
        if creation:
            start, end, flag = created_from, created_to, "filtrar_apenas_inclusao"
        else:
            start, end, flag = updated_from, updated_to, "filtrar_apenas_alteracao"
        if start is None:
            raise ERPValidationError("Omie requires the start date when filtering by period", provider="omie")
        params["filtrar_por_data_de"] = mappers.format_date(start)
        params["filtrar_por_data_ate"] = mappers.format_date(end or date.today())
        params[flag] = "S"

    # ------------------------------------------------------------------ #
    # ORDERS (produtos/pedido)
    # ------------------------------------------------------------------ #
    async def get_raw_order(self, identifier: str | int, *, by: OrderLookup = "id") -> dict[str, Any]:
        if by == "id":
            params: dict[str, Any] = {"codigo_pedido": self._to_int(identifier, "order id")}
        elif by == "number":
            params = {"numero_pedido": str(identifier)}
        else:
            raise ERPValidationError(f"Unsupported lookup '{by}' for orders", provider=self.name)
        return await self.call(EP_ORDERS, "ConsultarPedido", params)

    async def list_raw_orders(
        self,
        filters: OrderFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        f = self.coerce_filters(filters, OrderFilters)
        params: dict[str, Any] = {"apenas_importado_api": "N"}
        if f.number:
            number = self._to_int(f.number, "order number")
            params["numero_pedido_de"] = number
            params["numero_pedido_ate"] = number
        if f.customer_id:
            params["filtrar_por_cliente"] = self._to_int(f.customer_id, "customer id")
        if f.status:
            etapa = mappers.STATUS_TO_ETAPA.get(f.status)
            if etapa is None:
                raise ERPNotSupportedError(
                    f"Status '{f.status.value}' maps to several Omie stages; use extra={{'etapa': '..'}}",
                    provider=self.name,
                )
            params["etapa"] = etapa
        self._apply_period(
            params,
            created_from=f.created_from,
            created_to=f.created_to,
            updated_from=f.updated_from,
            updated_to=f.updated_to,
        )
        params.update(f.extra)
        return await self._list(EP_ORDERS, "ListarPedidos", "pedido_venda_produto", params, page, page_size)

    def parse_order(self, raw: dict[str, Any]) -> Order:
        return mappers.map_order(raw)

    async def get_order(self, identifier: str | int, *, by: OrderLookup = "id") -> Order:
        order = await super().get_order(identifier, by=by)
        await self._fill_customer_names([order])
        return order

    async def list_orders(
        self,
        filters: OrderFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> Page[Order]:
        result = await super().list_orders(filters, page=page, page_size=page_size)
        await self._fill_customer_names(result.items)
        return result

    async def _fill_customer_names(self, orders: list[Order]) -> None:
        """Fill ``customer_name`` (Omie orders only have the customer id). Failures never break the order."""
        if not self.include_customer_name:
            return
        missing = {o.customer_id for o in orders if o.customer_id and o.customer_id not in self._customer_names}
        if missing:
            await asyncio.gather(*(self._load_customer_name(customer_id) for customer_id in missing))
        for order in orders:
            if order.customer_id:
                order.customer_name = self._customer_names.get(order.customer_id)

    async def _load_customer_name(self, customer_id: str) -> None:
        try:
            customer = mappers.map_customer(await self.get_raw_customer(customer_id))
        except (ERPError, ValueError) as exc:
            # Not cached: a later call can retry.
            logger.warning("[omie] could not load name of customer %s: %s", customer_id, exc)
            return
        self._customer_names[customer_id] = customer.name or customer.trade_name

    # ------------------------------------------------------------------ #
    # PRODUCTS (geral/produtos)
    # ------------------------------------------------------------------ #
    async def get_raw_product(self, identifier: str | int, *, by: ProductLookup = "id") -> dict[str, Any]:
        if by == "id":
            params: dict[str, Any] = {"codigo_produto": self._to_int(identifier, "product id")}
        elif by == "sku":
            params = {"codigo": str(identifier)}
        else:
            raise ERPValidationError(f"Unsupported lookup '{by}' for products", provider=self.name)
        return await self.call(EP_PRODUCTS, "ConsultarProduto", params)

    async def list_raw_products(
        self,
        filters: ProductFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        f = self.coerce_filters(filters, ProductFilters)
        params: dict[str, Any] = {"apenas_importado_api": "N", "filtrar_apenas_omiepdv": "N"}
        if f.query:
            params["filtrar_apenas_descricao"] = f.query
        if f.sku:
            params["produtosPorCodigo"] = [{"codigo": f.sku}]
        if f.barcode:
            params["ean"] = f.barcode
        if f.active is not None:
            params["inativo"] = "N" if f.active else "S"
        self._apply_period(params, updated_from=f.updated_from, updated_to=f.updated_to)
        params.update(f.extra)
        return await self._list(EP_PRODUCTS, "ListarProdutos", "produto_servico_cadastro", params, page, page_size)

    def parse_product(self, raw: dict[str, Any]) -> Product:
        return mappers.map_product(raw)

    # ------------------------------------------------------------------ #
    # CUSTOMERS (geral/clientes)
    # ------------------------------------------------------------------ #
    async def get_raw_customer(self, identifier: str | int, *, by: CustomerLookup = "id") -> dict[str, Any]:
        if by == "id":
            return await self.call(
                EP_CUSTOMERS, "ConsultarCliente", {"codigo_cliente_omie": self._to_int(identifier, "customer id")}
            )
        if by != "document":
            raise ERPValidationError(f"Unsupported lookup '{by}' for customers", provider=self.name)

        document = str(identifier).strip()
        for candidate in self._document_candidates(document):
            page = await self.list_raw_customers({"document": candidate}, page=1, page_size=1)
            if page.items:
                return page.items[0]
        raise ERPNotFoundError(f"Customer with document {document!r} not found", provider=self.name)

    @staticmethod
    def _document_candidates(document: str) -> list[str]:
        """Omie stores CPF/CNPJ formatted; try the given value and its formatted form."""
        digits = re.sub(r"\D", "", document)
        candidates = [document]
        if len(digits) == 14:
            candidates.append(f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/{digits[8:12]}-{digits[12:]}")
        elif len(digits) == 11:
            candidates.append(f"{digits[:3]}.{digits[3:6]}.{digits[6:9]}-{digits[9:]}")
        return list(dict.fromkeys(candidates))

    async def list_raw_customers(
        self,
        filters: CustomerFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        f = self.coerce_filters(filters, CustomerFilters)
        params: dict[str, Any] = {"apenas_importado_api": "N"}
        customer_filter: dict[str, Any] = {}
        if f.query:
            customer_filter["razao_social"] = f.query
        if f.document:
            customer_filter["cnpj_cpf"] = f.document
        if f.active is not None:
            customer_filter["inativo"] = "N" if f.active else "S"
        if customer_filter:
            params["clientesFiltro"] = customer_filter
        self._apply_period(params, updated_from=f.updated_from, updated_to=f.updated_to)
        params.update(f.extra)
        return await self._list(EP_CUSTOMERS, "ListarClientes", "clientes_cadastro", params, page, page_size)

    def parse_customer(self, raw: dict[str, Any]) -> Customer:
        return mappers.map_customer(raw)

    # ------------------------------------------------------------------ #
    # STOCK (estoque/consulta)
    # ------------------------------------------------------------------ #
    async def get_raw_stock(self, product_id: str | int, *, location_id: str | int | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {
            "nPagina": 1,
            "nRegPorPagina": 1,
            "dDataPosicao": mappers.format_date(date.today()),
            "cExibeTodos": "S",
            "lista_produtos": [{"nCodProd": self._to_int(product_id, "product id")}],
        }
        if location_id is not None:
            params["codigo_local_estoque"] = self._to_int(location_id, "location id")
        body = await self.call(EP_STOCK, "ListarPosEstoque", params)
        if not body.get("produtos"):
            raise ERPNotFoundError(f"No stock position for product {product_id}", provider=self.name)
        return body

    def parse_stock(self, raw: dict[str, Any]) -> StockBalance:
        return mappers.map_stock(raw)

    # ------------------------------------------------------------------ #
    # Omie-specific helpers
    # ------------------------------------------------------------------ #
    async def get_order_status(self, order_id: str | int) -> dict[str, Any]:
        """Raw ``StatusPedido`` (stage, billed/canceled flags and issued NF-e list)."""
        return await self.call(EP_ORDERS, "StatusPedido", {"codigo_pedido": self._to_int(order_id, "order id")})

    async def list_order_stages(self) -> dict[str, Any]:
        """Raw billing stages configured for the account (names can be customized in Omie)."""
        return await self.call(EP_STAGES, "ListarEtapasFaturamento", {"pagina": 1, "registros_por_pagina": 100})
