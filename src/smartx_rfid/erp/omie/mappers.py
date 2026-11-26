"""Conversion of raw Omie records to the standard ERP models.

Omie formats: dates ``dd/mm/aaaa``, hours ``hh:mm:ss``, flags ``"S"``/``"N"``,
numeric ids as integers.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from ..models import (
    Address,
    Customer,
    Order,
    OrderItem,
    OrderStatus,
    Product,
    StockBalance,
)

PROVIDER = "omie"

# Order stage ("etapa") -> normalized status.
# Stage names are customizable per company in Omie; the original value is always
# kept in ``Order.status_raw`` and ``OmieERP.list_order_stages()`` returns the
# stages configured for the account.
ETAPA_TO_STATUS: dict[str, OrderStatus] = {
    "10": OrderStatus.OPEN,
    "20": OrderStatus.PROCESSING,
    "30": OrderStatus.PROCESSING,
    "40": OrderStatus.PROCESSING,
    "50": OrderStatus.PROCESSING,
    "60": OrderStatus.INVOICED,
    "70": OrderStatus.SHIPPED,
    "80": OrderStatus.DELIVERED,
}

STATUS_TO_ETAPA: dict[OrderStatus, str] = {
    OrderStatus.OPEN: "10",
    OrderStatus.INVOICED: "60",
    OrderStatus.SHIPPED: "70",
    OrderStatus.DELIVERED: "80",
}


# --------------------------------------------------------------------------- #
# Primitive helpers
# --------------------------------------------------------------------------- #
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


def parse_date(value: Any) -> date | None:
    text = to_str(value)
    if not text:
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_datetime(day: Any, hour: Any = None) -> datetime | None:
    parsed = parse_date(day)
    if parsed is None:
        return None
    text = to_str(hour)
    if text:
        for fmt in ("%H:%M:%S", "%H:%M"):
            try:
                return datetime.combine(parsed, datetime.strptime(text, fmt).time())
            except ValueError:
                continue
    return datetime.combine(parsed, datetime.min.time())


def format_date(value: date) -> str:
    return value.strftime("%d/%m/%Y")


def active_from_flag(inactive_flag: Any) -> bool | None:
    flag = to_str(inactive_flag)
    if flag is None:
        return None
    return flag.upper() != "S"


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


# --------------------------------------------------------------------------- #
# Orders
# --------------------------------------------------------------------------- #
def map_order_status(etapa: Any, info: dict[str, Any]) -> tuple[OrderStatus, str | None]:
    raw = to_str(etapa)
    if str(info.get("cancelado", "")).upper() == "S":
        return OrderStatus.CANCELED, raw
    status = ETAPA_TO_STATUS.get(raw or "")
    if status is None:
        status = OrderStatus.INVOICED if str(info.get("faturado", "")).upper() == "S" else OrderStatus.UNKNOWN
    return status, raw


def map_order(raw: dict[str, Any]) -> Order:
    # ConsultarPedido wraps the record in {"pedido_venda_produto": {...}}.
    record = raw.get("pedido_venda_produto") if isinstance(raw.get("pedido_venda_produto"), dict) else raw
    header = _dict(record.get("cabecalho"))
    totals = _dict(record.get("total_pedido"))
    info = _dict(record.get("infoCadastro"))
    freight = _dict(record.get("frete"))
    notes = _dict(record.get("observacoes"))

    status, status_raw = map_order_status(header.get("etapa"), info)

    items: list[OrderItem] = []
    for det in record.get("det") or []:
        product = _dict(_dict(det).get("produto"))
        items.append(
            OrderItem(
                product_id=to_str(product.get("codigo_produto")),
                sku=to_str(product.get("codigo")),
                description=to_str(product.get("descricao")),
                quantity=to_decimal(product.get("quantidade")) or Decimal("0"),
                unit=to_str(product.get("unidade")),
                unit_price=to_decimal(product.get("valor_unitario")),
                discount=to_decimal(product.get("valor_desconto")),
                total=to_decimal(product.get("valor_total")),
            )
        )

    return Order(
        provider=PROVIDER,
        id=to_str(header.get("codigo_pedido")) or "",
        number=to_str(header.get("numero_pedido")),
        status=status,
        status_raw=status_raw,
        customer_id=to_str(header.get("codigo_cliente")),
        currency="BRL",
        items=items,
        subtotal=to_decimal(totals.get("valor_mercadorias")),
        discount=to_decimal(totals.get("valor_descontos")),
        shipping=to_decimal(freight.get("valor_frete")),
        total=to_decimal(totals.get("valor_total_pedido")),
        notes=to_str(notes.get("obs_venda")),
        expected_date=parse_date(header.get("data_previsao")),
        created_at=parse_datetime(info.get("dInc"), info.get("hInc")),
        updated_at=parse_datetime(info.get("dAlt"), info.get("hAlt")),
    )


# --------------------------------------------------------------------------- #
# Products
# --------------------------------------------------------------------------- #
def map_product(raw: dict[str, Any]) -> Product:
    info = _dict(raw.get("info"))
    return Product(
        provider=PROVIDER,
        id=to_str(raw.get("codigo_produto")) or "",
        sku=to_str(raw.get("codigo")),
        barcode=to_str(raw.get("ean")),
        name=to_str(raw.get("descricao")),
        description=to_str(raw.get("descr_detalhada")),
        unit=to_str(raw.get("unidade")),
        price=to_decimal(raw.get("valor_unitario")),
        brand=to_str(raw.get("marca")),
        category=to_str(raw.get("descricao_familia")),
        ncm=to_str(raw.get("ncm")),
        weight_net=to_decimal(raw.get("peso_liq")),
        weight_gross=to_decimal(raw.get("peso_bruto")),
        active=active_from_flag(raw.get("inativo")),
        created_at=parse_datetime(info.get("dInc"), info.get("hInc")),
        updated_at=parse_datetime(info.get("dAlt"), info.get("hAlt")),
    )


# --------------------------------------------------------------------------- #
# Customers
# --------------------------------------------------------------------------- #
def _phone(ddd: Any, number: Any) -> str | None:
    area, digits = to_str(ddd), to_str(number)
    if not digits:
        return None
    return f"({area}) {digits}" if area else digits


def map_customer(raw: dict[str, Any]) -> Customer:
    info = _dict(raw.get("info"))
    address = Address(
        street=to_str(raw.get("endereco")),
        number=to_str(raw.get("endereco_numero")),
        complement=to_str(raw.get("complemento")),
        district=to_str(raw.get("bairro")),
        city=to_str(raw.get("cidade")),
        state=to_str(raw.get("estado")),
        postal_code=to_str(raw.get("cep")),
        country=to_str(raw.get("codigo_pais")),
    )
    return Customer(
        provider=PROVIDER,
        id=to_str(raw.get("codigo_cliente_omie")) or "",
        code=to_str(raw.get("codigo_cliente_integracao")),
        name=to_str(raw.get("razao_social")),
        trade_name=to_str(raw.get("nome_fantasia")),
        document=to_str(raw.get("cnpj_cpf")),
        email=to_str(raw.get("email")),
        phone=_phone(raw.get("telefone1_ddd"), raw.get("telefone1_numero")),
        address=address if address.model_dump(exclude_none=True) else None,
        active=active_from_flag(raw.get("inativo")),
        created_at=parse_datetime(info.get("dInc"), info.get("hInc")),
        updated_at=parse_datetime(info.get("dAlt"), info.get("hAlt")),
    )


# --------------------------------------------------------------------------- #
# Stock
# --------------------------------------------------------------------------- #
def map_stock(raw: dict[str, Any]) -> StockBalance:
    """Accepts the ``ListarPosEstoque`` body (first entry of ``produtos``) or one entry."""
    products = raw.get("produtos")
    record = _dict(products[0]) if isinstance(products, list) and products else raw
    return StockBalance(
        provider=PROVIDER,
        product_id=to_str(record.get("nCodProd")) or "",
        sku=to_str(record.get("cCodigo")),
        description=to_str(record.get("cDescricao")),
        location_id=to_str(record.get("codigo_local_estoque")),
        physical=to_decimal(record.get("fisico")),
        reserved=to_decimal(record.get("reservado")),
        available=to_decimal(record.get("nSaldo")),
        minimum=to_decimal(record.get("estoque_minimo")),
        average_cost=to_decimal(record.get("nCMC")),
        as_of=parse_date(raw.get("dDataPosicao")),
    )
