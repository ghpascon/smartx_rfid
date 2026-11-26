"""Base contract every ERP adapter must implement.

Design (template method):

* Each adapter implements, per entity (order / product / customer):
    - ``get_raw_<entity>``   -> original ERP payload, untouched
    - ``list_raw_<entities>`` -> one page of original ERP records
    - ``parse_<entity>``     -> converts ONE raw record to the standard model
* The base class derives the standardized API from those building blocks:
    ``get_<entity>``, ``list_<entities>`` and ``iter_<entities>`` (+ raw iterators).

Standardized and raw calls never share code paths in the public API: raw calls
return exactly what the ERP sent, standardized calls always return the models
from :mod:`smartx_rfid.erp.models`.

Optional features (e.g. stock) are advertised through ``capabilities`` and
raise :class:`ERPNotSupportedError` when the adapter does not provide them.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any, ClassVar, Literal, TypeVar

import httpx

from .exceptions import ERPConfigurationError, ERPNotSupportedError, ERPValidationError
from .http import ERPHttpClient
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

Credentials = str | Mapping[str, Any]
OrderLookup = Literal["id", "number"]
ProductLookup = Literal["id", "sku"]
CustomerLookup = Literal["id", "document"]

F = TypeVar("F")


class BaseERP(ABC):
    #: Registry name (lowercase), e.g. ``"omie"``.
    name: ClassVar[str] = ""
    #: Credential keys that must be present.
    required_credentials: ClassVar[tuple[str, ...]] = ()
    #: Credential keys that may be present.
    optional_credentials: ClassVar[tuple[str, ...]] = ()
    #: Optional features implemented by the adapter.
    capabilities: ClassVar[frozenset[Capability]] = frozenset()
    #: Hard limit of records per page accepted by the ERP.
    max_page_size: ClassVar[int] = 100
    default_page_size: ClassVar[int] = 50
    #: Public API URL used when none is given. ``None`` means the URL is mandatory (self-hosted ERPs).
    default_base_url: ClassVar[str | None] = None

    def __init__(
        self,
        credentials: Credentials,
        *,
        base_url: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 3,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._credentials = self.parse_credentials(credentials)
        url = (base_url or self.default_base_url or "").strip().rstrip("/")
        if not url:
            raise ERPConfigurationError(
                f"Provider '{self.name}' has no default URL; pass the ERP url", provider=self.name
            )
        #: API root without trailing slash.
        self.base_url = url
        self.http = ERPHttpClient(self.name, timeout=timeout, max_retries=max_retries, client=http_client)

    # ------------------------------------------------------------------ #
    # Credentials
    # ------------------------------------------------------------------ #
    @classmethod
    def credentials_from_string(cls, value: str) -> dict[str, Any]:
        """Convert a single-string credential to a dict.

        Default: valid only for providers with exactly one required credential
        (e.g. an API token). Providers with several secrets may override this to
        accept a documented compact format.
        """
        if len(cls.required_credentials) == 1:
            return {cls.required_credentials[0]: value}
        keys = ", ".join(cls.required_credentials) or "<none>"
        raise ERPConfigurationError(
            f"Provider '{cls.name}' needs a dict with the keys: {keys}",
            provider=cls.name,
        )

    @classmethod
    def parse_credentials(cls, credentials: Credentials) -> dict[str, Any]:
        if isinstance(credentials, str):
            value = credentials.strip()
            if not value:
                raise ERPConfigurationError("Credentials must not be empty", provider=cls.name)
            data = cls.credentials_from_string(value)
        elif isinstance(credentials, Mapping):
            data = dict(credentials)
        else:
            raise ERPConfigurationError("Credentials must be a str or a dict", provider=cls.name)

        missing = [key for key in cls.required_credentials if not data.get(key)]
        if missing:
            raise ERPConfigurationError(f"Missing credentials: {', '.join(missing)}", provider=cls.name)

        allowed = set(cls.required_credentials) | set(cls.optional_credentials)
        unknown = sorted(set(data) - allowed) if allowed else []
        if unknown:
            raise ERPConfigurationError(
                f"Unknown credentials: {', '.join(unknown)} (allowed: {', '.join(sorted(allowed))})",
                provider=cls.name,
            )
        return data

    def __repr__(self) -> str:
        return f"<{type(self).__name__} credentials=***>"

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    async def aclose(self) -> None:
        await self.http.aclose()

    async def __aenter__(self) -> "BaseERP":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    def supports(self, capability: Capability) -> bool:
        return capability in self.capabilities

    async def ping(self) -> bool:
        """Cheap request that validates credentials and connectivity (raises on failure)."""
        await self.list_raw_products(page=1, page_size=1)
        return True

    # ------------------------------------------------------------------ #
    # Helpers for adapters
    # ------------------------------------------------------------------ #
    def normalize_page(self, page: int, page_size: int | None) -> tuple[int, int]:
        if page < 1:
            raise ERPValidationError("page must be >= 1", provider=self.name)
        size = page_size or self.default_page_size
        if size < 1:
            raise ERPValidationError("page_size must be >= 1", provider=self.name)
        return page, min(size, self.max_page_size)

    @staticmethod
    def coerce_filters(filters: F | Mapping[str, Any] | None, model: type[F]) -> F:
        if filters is None:
            return model()
        if isinstance(filters, model):
            return filters
        if isinstance(filters, Mapping):
            return model(**filters)  # type: ignore[call-arg]
        raise ERPValidationError(f"filters must be {model.__name__}, dict or None")

    @staticmethod
    async def _iterate(
        fetch: Callable[[int], Awaitable[Page[Any]]],
    ) -> AsyncIterator[Any]:
        page_number = 1
        while True:
            page = await fetch(page_number)
            for item in page.items:
                yield item
            if not page.has_more:
                return
            page_number += 1

    # ------------------------------------------------------------------ #
    # ORDERS
    # ------------------------------------------------------------------ #
    @abstractmethod
    async def get_raw_order(self, identifier: str | int, *, by: OrderLookup = "id") -> dict[str, Any]:
        """Original ERP payload of one order. ``by``: ERP internal ``id`` or business ``number``."""

    @abstractmethod
    async def list_raw_orders(
        self,
        filters: OrderFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        """One page of original ERP order records."""

    @abstractmethod
    def parse_order(self, raw: dict[str, Any]) -> Order:
        """Convert one raw order (as returned by ``get_raw_order``/``list_raw_orders``) to ``Order``."""

    async def get_order(self, identifier: str | int, *, by: OrderLookup = "id") -> Order:
        return self.parse_order(await self.get_raw_order(identifier, by=by))

    async def list_orders(
        self,
        filters: OrderFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> Page[Order]:
        raw_page = await self.list_raw_orders(filters, page=page, page_size=page_size)
        return raw_page.map_items(self.parse_order)

    async def iter_orders(
        self, filters: OrderFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[Order]:
        async for item in self._iterate(lambda n: self.list_orders(filters, page=n, page_size=page_size)):
            yield item

    async def iter_raw_orders(
        self, filters: OrderFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        async for item in self._iterate(lambda n: self.list_raw_orders(filters, page=n, page_size=page_size)):
            yield item

    # ------------------------------------------------------------------ #
    # PRODUCTS
    # ------------------------------------------------------------------ #
    @abstractmethod
    async def get_raw_product(self, identifier: str | int, *, by: ProductLookup = "id") -> dict[str, Any]:
        """Original ERP payload of one product. ``by``: ERP internal ``id`` or ``sku`` (business code)."""

    @abstractmethod
    async def list_raw_products(
        self,
        filters: ProductFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        """One page of original ERP product records."""

    @abstractmethod
    def parse_product(self, raw: dict[str, Any]) -> Product:
        """Convert one raw product to ``Product``."""

    async def get_product(self, identifier: str | int, *, by: ProductLookup = "id") -> Product:
        return self.parse_product(await self.get_raw_product(identifier, by=by))

    async def list_products(
        self,
        filters: ProductFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> Page[Product]:
        raw_page = await self.list_raw_products(filters, page=page, page_size=page_size)
        return raw_page.map_items(self.parse_product)

    async def iter_products(
        self, filters: ProductFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[Product]:
        async for item in self._iterate(lambda n: self.list_products(filters, page=n, page_size=page_size)):
            yield item

    async def iter_raw_products(
        self, filters: ProductFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        async for item in self._iterate(lambda n: self.list_raw_products(filters, page=n, page_size=page_size)):
            yield item

    # ------------------------------------------------------------------ #
    # CUSTOMERS
    # ------------------------------------------------------------------ #
    @abstractmethod
    async def get_raw_customer(self, identifier: str | int, *, by: CustomerLookup = "id") -> dict[str, Any]:
        """Original ERP payload of one customer. ``by``: ERP internal ``id`` or tax ``document``."""

    @abstractmethod
    async def list_raw_customers(
        self,
        filters: CustomerFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> RawPage:
        """One page of original ERP customer records."""

    @abstractmethod
    def parse_customer(self, raw: dict[str, Any]) -> Customer:
        """Convert one raw customer to ``Customer``."""

    async def get_customer(self, identifier: str | int, *, by: CustomerLookup = "id") -> Customer:
        return self.parse_customer(await self.get_raw_customer(identifier, by=by))

    async def list_customers(
        self,
        filters: CustomerFilters | Mapping[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int | None = None,
    ) -> Page[Customer]:
        raw_page = await self.list_raw_customers(filters, page=page, page_size=page_size)
        return raw_page.map_items(self.parse_customer)

    async def iter_customers(
        self, filters: CustomerFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[Customer]:
        async for item in self._iterate(lambda n: self.list_customers(filters, page=n, page_size=page_size)):
            yield item

    async def iter_raw_customers(
        self, filters: CustomerFilters | Mapping[str, Any] | None = None, *, page_size: int | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        async for item in self._iterate(lambda n: self.list_raw_customers(filters, page=n, page_size=page_size)):
            yield item

    # ------------------------------------------------------------------ #
    # STOCK (optional capability)
    # ------------------------------------------------------------------ #
    async def get_raw_stock(self, product_id: str | int, *, location_id: str | int | None = None) -> dict[str, Any]:
        raise ERPNotSupportedError("Stock is not supported by this provider", provider=self.name)

    def parse_stock(self, raw: dict[str, Any]) -> StockBalance:
        raise ERPNotSupportedError("Stock is not supported by this provider", provider=self.name)

    async def get_stock(self, product_id: str | int, *, location_id: str | int | None = None) -> StockBalance:
        return self.parse_stock(await self.get_raw_stock(product_id, location_id=location_id))
