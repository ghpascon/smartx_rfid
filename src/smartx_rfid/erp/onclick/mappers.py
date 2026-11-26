"""Conversion of raw OnClick records to the standard ERP models.

Only the fields confirmed by the (partial) OnClick documentation are mapped:

* order: ``nrpedido``, ``nome``, ``dtpedido``, ``statuspedido`` and ``iped[]``
  (``codprod``, ``produto_codauxiliar``, ``descricao``, ``qtde``, ``basecalculo``).
* product: ``codprod``, ``descricao``, ``codauxiliar`` (best effort, see ``map_product``).

Add new fields here as the documentation grows. The complete payload is always
available through ``get_raw_*``.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from ..models import Order, OrderItem, OrderStatus, Product

PROVIDER = "onclick"

# ``statuspedido`` (int sent to the API) -> normalized status.
# Fill it when the OnClick status table is known; the raw value is always kept in ``status_raw``.
STATUS_MAP: dict[str, OrderStatus] = {}


def to_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def to_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def parse_datetime(value: Any) -> datetime | None:
    text = to_str(value)
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        pass
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def map_order(raw: dict[str, Any]) -> Order:
    status_raw = to_str(raw.get("statuspedido"))
    items = [
        OrderItem(
            product_id=to_str(item.get("codprod")),
            sku=to_str(item.get("produto_codauxiliar")),
            description=to_str(item.get("descricao")),
            quantity=to_decimal(item.get("qtde")) or Decimal("0"),
            unit_price=to_decimal(item.get("basecalculo")),
        )
        for item in (raw.get("iped") or [])
        if isinstance(item, dict)
    ]
    order_id = to_str(raw.get("nrpedido")) or ""
    return Order(
        provider=PROVIDER,
        id=order_id,
        number=order_id or None,
        status=STATUS_MAP.get(status_raw or "", OrderStatus.UNKNOWN),
        status_raw=status_raw,
        customer_name=to_str(raw.get("nome")),
        currency="BRL",
        items=items,
        created_at=parse_datetime(raw.get("dtpedido")),
    )


def map_product(raw: dict[str, Any]) -> Product:
    """Best effort: only ``codprod``, ``descricao`` and the auxiliary code are known."""
    return Product(
        provider=PROVIDER,
        id=to_str(raw.get("codprod")) or "",
        sku=to_str(raw.get("codauxiliar") or raw.get("produto_codauxiliar")),
        name=to_str(raw.get("descricao")),
    )
