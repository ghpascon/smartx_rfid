"""ERPManager + Omie: read-only walkthrough of the standardized API.

Credentials come from a ``.env`` file (never hard-code them)::

    OMIE_APP_KEY=your_app_key
    OMIE_APP_SECRET=your_app_secret

Run (all sections)::

    python examples/erp/omie_example.py

Run only some sections / customize lookups::

    python examples/erp/omie_example.py --only orders products --days 15
    python examples/erp/omie_example.py --only order --order-number 1234
    python examples/erp/omie_example.py --only product --sku SMTX-001
    python examples/erp/omie_example.py --only customer --document 00.000.000/0001-00

Sections: ping, orders, order, products, product, customers, customer, stock, raw, iterate, errors, custom
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from typing import Any

from dotenv import load_dotenv

from smartx_rfid.erp import (
    Capability,
    ERPAuthenticationError,
    ERPConfigurationError,
    ERPError,
    ERPManager,
    ERPNotFoundError,
    ERPRateLimitError,
    OrderFilters,
    ProductFilters,
)

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("erp-example")

SECTIONS = [
    "ping",
    "orders",
    "order",
    # "products",
    # "product",
    # "customers",
    # "customer",
    # "stock",
    # "raw",
    # "iterate",
    # "errors",
    # "custom",
]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def title(text: str) -> None:
    print(f"\n{'=' * 78}\n{text}\n{'=' * 78}")


def show(data: Any, limit: int = 5000) -> None:
    """Pretty print pydantic models / dicts, truncated to keep the console readable."""
    if hasattr(data, "model_dump"):
        data = data.model_dump(mode="json")
    text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
    print(text if len(text) <= limit else f"{text[:limit]}\n... (truncated, {len(text)} chars)")


async def get_sample_product(erp: ERPManager, args: argparse.Namespace) -> Any:
    sample = getattr(args, "sample_product", None)
    if sample is None:
        page = await erp.list_products(ProductFilters(active=True), page=1, page_size=1)
        sample = args.sample_product = page.items[0] if page.items else None
    return sample


def load_credentials() -> dict[str, str]:
    app_key, app_secret = os.getenv("OMIE_APP_KEY"), os.getenv("OMIE_APP_SECRET")
    if not app_key or not app_secret:
        log.error("Set OMIE_APP_KEY and OMIE_APP_SECRET in your .env file.")
        sys.exit(1)
    return {"app_key": app_key, "app_secret": app_secret}


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #
async def section_ping(erp: ERPManager, args: argparse.Namespace) -> None:
    title("1) Connectivity / credentials check")
    await erp.ping()
    print(f"OK - provider={erp.provider!r} capabilities={sorted(c.value for c in erp.capabilities)}")


async def section_orders(erp: ERPManager, args: argparse.Namespace) -> None:
    title(f"2) List orders (standardized) - created/changed in the last {args.days} days")
    since = date.today() - timedelta(days=args.days)
    page = await erp.list_orders(OrderFilters(updated_from=since), page=1, page_size=5)
    print(f"page={page.page}/{page.total_pages} total={page.total_items} has_more={page.has_more}")
    for order in page.items:
        print(
            f"- #{order.number} id={order.id} status={order.status.value} (raw={order.status_raw}) "
            f"customer={order.customer_name!r} items={len(order.items)} total={order.total}"
        )
    if page.items:
        args.sample_order = page.items[0]
        show(page.items[0])


async def section_order(erp: ERPManager, args: argparse.Namespace) -> None:
    title("3) Single order: standardized vs raw")
    number = args.order_number or getattr(getattr(args, "sample_order", None), "number", None)
    if not number:
        page = await erp.list_orders(page=1, page_size=1)
        number = page.items[0].number if page.items else None
    if not number:
        print("No order available. Pass --order-number.")
        return
    order = await erp.get_order(number, by="number")
    print("Standardized (get_order):")
    show(order)
    raw = await erp.get_raw_order(number, by="number")
    print("\nRaw (get_raw_order) - exactly what Omie sent:")
    show(raw, limit=9000)


async def section_products(erp: ERPManager, args: argparse.Namespace) -> None:
    title("4) List products (active only)")
    page = await erp.list_products(ProductFilters(active=True), page=1, page_size=5)
    print(f"page={page.page}/{page.total_pages} total={page.total_items}")
    for product in page.items:
        print(f"- id={product.id} sku={product.sku} price={product.price} {product.name!r}")
    if page.items:
        args.sample_product = page.items[0]


async def section_product(erp: ERPManager, args: argparse.Namespace) -> None:
    title("5) Single product by SKU and by id")
    sample = await get_sample_product(erp, args)
    sku = args.sku or (sample.sku if sample else None)
    if not sku:
        print("No product available. Pass --sku.")
        return
    by_sku = await erp.get_product(sku, by="sku")
    show(by_sku)
    by_id = await erp.get_product(by_sku.id)  # default lookup is the ERP internal id
    print(f"\nSame record by id: {by_id.id == by_sku.id}")


async def section_customers(erp: ERPManager, args: argparse.Namespace) -> None:
    title("6) List customers")
    page = await erp.list_customers(page=1, page_size=5)
    print(f"page={page.page}/{page.total_pages} total={page.total_items}")
    for customer in page.items:
        print(f"- id={customer.id} {customer.name!r} document={customer.document}")
    if page.items:
        args.sample_customer = page.items[0]


async def section_customer(erp: ERPManager, args: argparse.Namespace) -> None:
    title("7) Single customer by id and by document")
    sample = getattr(args, "sample_customer", None)
    if sample is None:
        page = await erp.list_customers(page=1, page_size=1)
        sample = page.items[0] if page.items else None
    if sample:
        show(await erp.get_customer(sample.id))
    document = args.document or (sample.document if sample else None)
    if document:
        found = await erp.get_customer(document, by="document")
        print(f"\nLookup by document {document!r} -> id={found.id} name={found.name!r}")


async def section_stock(erp: ERPManager, args: argparse.Namespace) -> None:
    title("8) Stock position (optional capability)")
    if not erp.supports(Capability.STOCK):
        print(f"Provider {erp.provider!r} does not support stock.")
        return
    sample = await get_sample_product(erp, args)
    if not sample:
        print("No product available.")
        return
    show(await erp.get_stock(sample.id))


async def section_raw(erp: ERPManager, args: argparse.Namespace) -> None:
    title("9) Raw listing - no normalization at all")
    page = await erp.list_raw_orders(page=1, page_size=2)
    print(f"{len(page.items)} raw records; keys of the first record: {list(page.items[0]) if page.items else '-'}")


async def section_iterate(erp: ERPManager, args: argparse.Namespace) -> None:
    title("10) Iterate across pages automatically (async generator)")
    count = 0
    async for product in erp.iter_products(ProductFilters(active=True), page_size=100):
        count += 1
        if count >= 250:  # keep the demo short
            break
    print(f"Iterated {count} products across pages")


async def section_errors(erp: ERPManager, args: argparse.Namespace) -> None:
    title("11) Standard exceptions (same for every ERP)")
    try:
        await erp.get_order("999999999", by="number")
    except ERPNotFoundError as exc:
        print(f"ERPNotFoundError -> {exc}")

    try:
        async with ERPManager("omie", {"app_key": "invalid", "app_secret": "invalid"}) as bad:
            await bad.ping()
    except ERPAuthenticationError as exc:
        print(f"ERPAuthenticationError -> {exc}")
    except ERPError as exc:  # Omie may answer a generic fault for bad keys
        print(f"{type(exc).__name__} -> {exc}")

    try:
        ERPManager("omie", "not-in-the-right-format")
    except ERPConfigurationError as exc:
        print(f"ERPConfigurationError -> {exc}")


async def section_custom(erp: ERPManager, args: argparse.Namespace) -> None:
    title("12) Omie-specific features (outside the standard contract)")
    stages = await erp.list_order_stages()  # forwarded to the Omie adapter
    for group in (stages.get("cadastros") or [])[:2]:
        names = [f"{s.get('cCodigo')}={s.get('cDescricao')}" for s in group.get("etapas", [])]
        print(f"- {group.get('cDescOperacao')}: {', '.join(names)}")

    print("\nAny Omie method is reachable through call():")
    body = await erp.call("geral/empresas", "ListarEmpresas", {"pagina": 1, "registros_por_pagina": 1})
    show(body, limit=600)


SECTION_FUNCS: dict[str, Callable[[ERPManager, argparse.Namespace], Awaitable[None]]] = {
    "ping": section_ping,
    "orders": section_orders,
    "order": section_order,
    "products": section_products,
    "product": section_product,
    "customers": section_customers,
    "customer": section_customer,
    "stock": section_stock,
    "raw": section_raw,
    "iterate": section_iterate,
    "errors": section_errors,
    "custom": section_custom,
}


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
async def main(args: argparse.Namespace) -> int:
    credentials = load_credentials()
    selected = args.only or SECTIONS
    failures = 0

    # `async with` closes the shared HTTP connection pool on exit.
    # `include_customer_name` is an Omie option: orders only carry the customer id, so the adapter
    # fetches the name (cached) to fill `Order.customer_name`. Disable it to save API calls.
    async with ERPManager("omie", credentials, include_customer_name=not args.no_customer_name) as erp:
        for name in selected:
            try:
                await SECTION_FUNCS[name](erp, args)
            except ERPRateLimitError as exc:
                failures += 1
                log.error("[%s] rate limited by Omie; retry later (%s)", name, exc)
            except ERPError as exc:
                failures += 1
                log.error("[%s] %s: %s", name, type(exc).__name__, exc)

    print(f"\nDone. {len(selected) - failures}/{len(selected)} sections succeeded.")
    return 1 if failures else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="+", choices=SECTIONS, help="Sections to run (default: all).")
    parser.add_argument("--days", type=int, default=30, help="Look-back window for the orders section.")
    parser.add_argument("--order-number", help="Order number for the 'order' section.")
    parser.add_argument("--sku", help="Product code (SKU) for the 'product' section.")
    parser.add_argument("--document", help="Customer CPF/CNPJ for the 'customer' section.")
    parser.add_argument(
        "--no-customer-name", action="store_true", help="Do not fetch the customer name for orders (fewer requests)."
    )
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
