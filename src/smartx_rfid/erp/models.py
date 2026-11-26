"""Provider-agnostic data models returned by the standard ERP methods.

Rules every adapter must follow when filling these models:

* Identifiers are always ``str`` (even if the ERP uses integers).
* Money and quantities are ``Decimal`` (never ``float``).
* Dates are ``date``; timestamps are ``datetime`` (naive, local to the ERP,
  unless the ERP provides a timezone).
* Anything the ERP does not provide is ``None`` - never an empty placeholder.
* The original ERP status/value is preserved next to the normalized one
  (``status_raw``). For the complete payload use the ``get_raw_*`` methods.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class ERPModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OrderStatus(str, Enum):
    """Normalized order life-cycle. ``UNKNOWN`` when the ERP status cannot be mapped."""

    UNKNOWN = "desconhecido"
    DRAFT = "rascunho"
    OPEN = "aberto"
    PROCESSING = "processando"
    INVOICED = "faturado"
    SHIPPED = "enviado"
    DELIVERED = "entregue"
    CANCELED = "cancelado"


class Capability(str, Enum):
    """Optional features. Core features (orders/products/customers) are mandatory."""

    STOCK = "estoque"


class Address(ERPModel):
    street: str | None = None
    number: str | None = None
    complement: str | None = None
    district: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None


class Customer(ERPModel):
    provider: str
    id: str
    code: str | None = None
    name: str | None = None
    trade_name: str | None = None
    document: str | None = Field(default=None, description="CPF/CNPJ or equivalent tax id.")
    email: str | None = None
    phone: str | None = None
    address: Address | None = None
    active: bool | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class Product(ERPModel):
    provider: str
    id: str
    sku: str | None = None
    barcode: str | None = None
    name: str | None = None
    description: str | None = None
    unit: str | None = None
    price: Decimal | None = None
    brand: str | None = None
    category: str | None = None
    ncm: str | None = None
    weight_net: Decimal | None = Field(default=None, description="Net weight in kg.")
    weight_gross: Decimal | None = Field(default=None, description="Gross weight in kg.")
    active: bool | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class OrderItem(ERPModel):
    product_id: str | None = None
    sku: str | None = None
    description: str | None = None
    quantity: Decimal = Decimal("0")
    unit: str | None = None
    unit_price: Decimal | None = None
    discount: Decimal | None = None
    total: Decimal | None = None


class Order(ERPModel):
    provider: str
    id: str
    number: str | None = None
    status: OrderStatus = OrderStatus.UNKNOWN
    status_raw: str | None = Field(default=None, description="Status/stage exactly as sent by the ERP.")
    customer_id: str | None = None
    customer_name: str | None = None
    currency: str | None = None
    items: list[OrderItem] = Field(default_factory=list)
    subtotal: Decimal | None = None
    discount: Decimal | None = None
    shipping: Decimal | None = None
    total: Decimal | None = None
    notes: str | None = None
    expected_date: date | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class StockBalance(ERPModel):
    provider: str
    product_id: str
    sku: str | None = None
    description: str | None = None
    location_id: str | None = None
    physical: Decimal | None = Field(default=None, description="Quantity physically in stock.")
    reserved: Decimal | None = None
    available: Decimal | None = Field(default=None, description="Sellable quantity (ERP-defined).")
    minimum: Decimal | None = None
    average_cost: Decimal | None = None
    as_of: date | None = None


class Page(ERPModel, Generic[T]):
    """One page of results. ``items`` hold models (standard) or dicts (raw)."""

    items: list[T] = Field(default_factory=list)
    page: int = 1
    page_size: int = 0
    total_pages: int | None = None
    total_items: int | None = None

    @property
    def has_more(self) -> bool:
        if self.total_pages is not None:
            return self.page < self.total_pages
        return bool(self.page_size) and len(self.items) >= self.page_size

    def map_items(self, func: Any) -> "Page[Any]":
        return Page(
            items=[func(item) for item in self.items],
            page=self.page,
            page_size=self.page_size,
            total_pages=self.total_pages,
            total_items=self.total_items,
        )


RawPage = Page[dict[str, Any]]


class OrderFilters(ERPModel):
    """Common order filters. Unsupported combinations raise ``ERPNotSupportedError``.

    ``extra`` is merged as-is into the provider request for ERP-specific filters.
    """

    number: str | None = None
    status: OrderStatus | None = None
    customer_id: str | None = None
    created_from: date | None = None
    created_to: date | None = None
    updated_from: date | None = None
    updated_to: date | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class ProductFilters(ERPModel):
    query: str | None = Field(default=None, description="Free text matched against the description.")
    sku: str | None = None
    barcode: str | None = None
    active: bool | None = None
    updated_from: date | None = None
    updated_to: date | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class CustomerFilters(ERPModel):
    query: str | None = Field(default=None, description="Free text matched against name/trade name.")
    document: str | None = None
    active: bool | None = None
    updated_from: date | None = None
    updated_to: date | None = None
    extra: dict[str, Any] = Field(default_factory=dict)
