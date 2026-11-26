"""Single entry point to talk to different ERPs through one standardized API.

Usage::

    async with ERPManager("omie", {"app_key": "...", "app_secret": "..."}) as erp:
        order = await erp.get_order("12345")          # standardized -> Order
        raw = await erp.get_raw_order("12345")        # original ERP payload
        await erp.call("financas/contareceber", "ListarContasReceber", {})  # provider-specific

Attributes that are not part of the standard contract are forwarded to the
underlying adapter (``erp.adapter``), so provider-specific methods stay available.
"""

from __future__ import annotations

import importlib
from collections.abc import AsyncIterator, Mapping
from typing import Any

import httpx

from .base import BaseERP, Credentials, CustomerLookup, OrderLookup, ProductLookup
from .exceptions import ERPConfigurationError
from .models import (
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

# Built-in providers are imported lazily ("module:Class") so optional/heavy
# adapters are only loaded when requested.
_BUILTIN_PROVIDERS: dict[str, str] = {
    "omie": "smartx_rfid.erp.omie:OmieERP",
    "onclick": "smartx_rfid.erp.onclick:OnClickERP",
}
_ALIASES: dict[str, str] = {"on_click": "onclick"}
_CUSTOM_PROVIDERS: dict[str, type[BaseERP]] = {}


def _normalize_name(provider: str) -> str:
    return str(provider).strip().lower().replace("-", "_").replace(" ", "_")


class ERPManager:
    def __init__(
        self,
        provider: str,
        credentials: Credentials,
        *,
        url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 3,
        http_client: httpx.AsyncClient | None = None,
        **provider_options: Any,
    ) -> None:
        """
        Args:
            provider: ERP name (see :meth:`available_providers`), e.g. ``"omie"``.
            credentials: ``str`` for single-secret ERPs (token/key) or ``dict`` when several
                values are needed (user/password, app_key/app_secret, tenant...).
            url: API base URL. Optional when the ERP has a public default (e.g. Omie);
                mandatory for self-hosted ERPs (e.g. OnClick).
            timeout: HTTP timeout in seconds.
            max_retries: retries for transient failures (network, 429, 502-504).
            http_client: optional shared ``httpx.AsyncClient`` (not closed by the manager).
            provider_options: extra keyword arguments forwarded to the adapter.
        """
        adapter_cls = self.get_provider_class(provider)
        self.provider = adapter_cls.name or _normalize_name(provider)
        self.adapter: BaseERP = adapter_cls(
            credentials,
            base_url=url,
            timeout=timeout,
            max_retries=max_retries,
            http_client=http_client,
            **provider_options,
        )

    # ------------------------------------------------------------------ #
    # Provider registry
    # ------------------------------------------------------------------ #
    @classmethod
    def register_provider(cls, adapter_cls: type[BaseERP], name: str | None = None) -> None:
        """Register a custom adapter so it can be used by name."""
        key = _normalize_name(name or adapter_cls.name)
        if not key:
            raise ERPConfigurationError("Adapter needs a non-empty 'name'")
        _CUSTOM_PROVIDERS[key] = adapter_cls

    @classmethod
    def available_providers(cls) -> list[str]:
        return sorted(set(_BUILTIN_PROVIDERS) | set(_CUSTOM_PROVIDERS))

    @classmethod
    def get_provider_class(cls, provider: str) -> type[BaseERP]:
        key = _normalize_name(provider)
        key = _ALIASES.get(key, key)
        if key in _CUSTOM_PROVIDERS:
            return _CUSTOM_PROVIDERS[key]
        target = _BUILTIN_PROVIDERS.get(key)
        if target is None:
            raise ERPConfigurationError(
                f"Unknown ERP provider '{provider}'. Available: {', '.join(cls.available_providers())}"
            )
        module_name, _, class_name = target.partition(":")
        adapter_cls = getattr(importlib.import_module(module_name), class_name)
        return adapter_cls

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def aclose(self) -> None:
        await self.adapter.aclose()

    async def __aenter__(self) -> "ERPManager":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    def __repr__(self) -> str:
        return f"<ERPManager provider={self.provider!r}>"

    @property
    def capabilities(self) -> frozenset[Capability]:
        return self.adapter.capabilities

    def supports(self, capability: Capability) -> bool:
        return self.adapter.supports(capability)

    async def ping(self) -> bool:
        """Validate credentials/connectivity (raises a standard ERP error on failure)."""
        return await self.adapter.ping()

    def __getattr__(self, item: str) -> Any:
        # Only reached for attributes missing on the manager: provider-specific API.
        if item.startswith("_") or item == "adapter":
            raise AttributeError(item)
        return getattr(self.adapter, item)

    # ------------------------------------------------------------------ #
    # Orders
    # ------------------------------------------------------------------ #
    async def get_order(self, identifier: str | int, *, by: OrderLookup = "id") -> Order:
        return await self.adapter.get_order(identifier, by=by)

    async def get_raw_order(self, identifier: str | int, *, by: OrderLookup = "id") -> dict[str, Any]:
        return await self.adapter.get_raw_order(identifier, by=by)

    async def list_orders(
        self,
        filters: OrderFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> Page[Order]:
        return await self.adapter.list_orders(filters, page=page, page_size=page_size)

    async def list_raw_orders(
        self,
        filters: OrderFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        return await self.adapter.list_raw_orders(filters, page=page, page_size=page_size)

    def iter_orders(
        self, filters: OrderFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[Order]:
        return self.adapter.iter_orders(filters, page_size=page_size)

    def iter_raw_orders(
        self, filters: OrderFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        return self.adapter.iter_raw_orders(filters, page_size=page_size)

    # ------------------------------------------------------------------ #
    # Products
    # ------------------------------------------------------------------ #
    async def get_product(self, identifier: str | int, *, by: ProductLookup = "id") -> Product:
        return await self.adapter.get_product(identifier, by=by)

    async def get_raw_product(self, identifier: str | int, *, by: ProductLookup = "id") -> dict[str, Any]:
        return await self.adapter.get_raw_product(identifier, by=by)

    async def list_products(
        self,
        filters: ProductFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> Page[Product]:
        return await self.adapter.list_products(filters, page=page, page_size=page_size)

    async def list_raw_products(
        self,
        filters: ProductFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        return await self.adapter.list_raw_products(filters, page=page, page_size=page_size)

    def iter_products(
        self, filters: ProductFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[Product]:
        return self.adapter.iter_products(filters, page_size=page_size)

    def iter_raw_products(
        self, filters: ProductFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        return self.adapter.iter_raw_products(filters, page_size=page_size)

    # ------------------------------------------------------------------ #
    # Customers
    # ------------------------------------------------------------------ #
    async def get_customer(self, identifier: str | int, *, by: CustomerLookup = "id") -> Customer:
        return await self.adapter.get_customer(identifier, by=by)

    async def get_raw_customer(self, identifier: str | int, *, by: CustomerLookup = "id") -> dict[str, Any]:
        return await self.adapter.get_raw_customer(identifier, by=by)

    async def list_customers(
        self,
        filters: CustomerFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> Page[Customer]:
        return await self.adapter.list_customers(filters, page=page, page_size=page_size)

    async def list_raw_customers(
        self,
        filters: CustomerFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        return await self.adapter.list_raw_customers(filters, page=page, page_size=page_size)

    def iter_customers(
        self, filters: CustomerFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[Customer]:
        return self.adapter.iter_customers(filters, page_size=page_size)

    def iter_raw_customers(
        self, filters: CustomerFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        return self.adapter.iter_raw_customers(filters, page_size=page_size)

    # ------------------------------------------------------------------ #
    # Stock (optional capability)
    # ------------------------------------------------------------------ #
    async def get_stock(self, product_id: str | int, *, location_id: str | int | None = None) -> StockBalance:
        return await self.adapter.get_stock(product_id, location_id=location_id)

    async def get_raw_stock(self, product_id: str | int, *, location_id: str | int | None = None) -> dict[str, Any]:
        return await self.adapter.get_raw_stock(product_id, location_id=location_id)
