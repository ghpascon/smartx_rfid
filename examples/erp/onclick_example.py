"""ERPManager + OnClick: read-only walkthrough of the standardized API.

Settings come from a ``.env`` file (never hard-code them)::

    ON_CLICK_URL=https://your-onclick-host/api
    ON_CLICK_TOKEN=your_token

OnClick only needs a token, so it is passed as a plain string. The URL is mandatory
because OnClick has no public default (Omie, for instance, does).

Run (all sections)::

    python examples/erp/onclick_example.py --order-number 1234 --product-id 10 --aux-code 7891234567890

Run only some sections::

    python examples/erp/onclick_example.py --only ping order --order-number 1234

Sections: ping, order, product, unsupported, custom
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from dotenv import load_dotenv

from smartx_rfid.erp import (
    ERPError,
    ERPManager,
    ERPNotFoundError,
    ERPNotSupportedError,
)

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("erp-example")

SECTIONS = ["ping", "order", "product", "unsupported", "custom"]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def title(text: str) -> None:
    print(f"\n{'=' * 78}\n{text}\n{'=' * 78}")


def show(data: Any, limit: int = 1800) -> None:
    """Pretty print pydantic models / dicts, truncated to keep the console readable."""
    if hasattr(data, "model_dump"):
        data = data.model_dump(mode="json")
    text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
    print(text if len(text) <= limit else f"{text[:limit]}\n... (truncated, {len(text)} chars)")


def load_settings() -> tuple[str, str]:
    url, token = os.getenv("ON_CLICK_URL"), os.getenv("ON_CLICK_TOKEN")
    if not url or not token:
        log.error("Set ON_CLICK_URL and ON_CLICK_TOKEN in your .env file.")
        sys.exit(1)
    return url, token


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #
async def section_ping(erp: ERPManager, args: argparse.Namespace) -> None:
    title("1) Connectivity / token check")
    await erp.ping()
    print(f"OK - provider={erp.provider!r} capabilities={sorted(c.value for c in erp.capabilities) or 'none'}")


async def section_order(erp: ERPManager, args: argparse.Namespace) -> None:
    title("2) Single order: standardized vs raw")
    if not args.order_number:
        print("Pass --order-number to run this section.")
        return
    order = await erp.get_order(args.order_number)
    print("Standardized (get_order):")
    show(order)
    print(f"\n{len(order.items)} item(s):")
    for item in order.items:
        print(f"- product={item.product_id} aux={item.sku} qty={item.quantity} {item.description!r}")

    print("\nRaw (get_raw_order) - exactly what OnClick sent:")
    show(await erp.get_raw_order(args.order_number), limit=1200)


async def section_product(erp: ERPManager, args: argparse.Namespace) -> None:
    title("3) Single product by id and by auxiliary code")
    if not (args.product_id or args.aux_code):
        print("Pass --product-id and/or --aux-code to run this section.")
        return
    if args.product_id:
        show(await erp.get_product(args.product_id))
    if args.aux_code:
        show(await erp.get_product(args.aux_code, by="sku"))
        print("\nRaw:")
        show(await erp.get_raw_product(args.aux_code, by="sku"), limit=1200)


async def section_unsupported(erp: ERPManager, args: argparse.Namespace) -> None:
    title("4) What OnClick does not expose (yet)")
    for label, call in (("list_orders", erp.list_orders), ("list_customers", erp.list_customers)):
        try:
            await call()
        except ERPNotSupportedError as exc:
            print(f"{label}: ERPNotSupportedError -> {exc}")

    try:
        await erp.get_order("0")
    except ERPNotFoundError as exc:
        print(f"get_order('0'): ERPNotFoundError -> {exc}")


async def section_custom(erp: ERPManager, args: argparse.Namespace) -> None:
    title("5) Any endpoint through request() (outside the standard contract)")
    if not args.product_id:
        print("Pass --product-id to run this section.")
        return
    show(await erp.request("GET", f"/produto/{args.product_id}"), limit=800)


SECTION_FUNCS: dict[str, Callable[[ERPManager, argparse.Namespace], Awaitable[None]]] = {
    "ping": section_ping,
    "order": section_order,
    "product": section_product,
    "unsupported": section_unsupported,
    "custom": section_custom,
}


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #
async def main(args: argparse.Namespace) -> int:
    url, token = load_settings()
    selected = args.only or SECTIONS
    failures = 0

    # Token-only ERP: credentials can be a plain string. `async with` closes the HTTP pool.
    async with ERPManager("onclick", token, url=url) as erp:
        for name in selected:
            try:
                await SECTION_FUNCS[name](erp, args)
            except ERPError as exc:
                failures += 1
                log.error("[%s] %s: %s", name, type(exc).__name__, exc)

    print(f"\nDone. {len(selected) - failures}/{len(selected)} sections succeeded.")
    return 1 if failures else 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", nargs="+", choices=SECTIONS, help="Sections to run (default: all).")
    parser.add_argument("--order-number", help="Order number (nrpedido) for the 'order' section.")
    parser.add_argument("--product-id", help="Product id (codprod) for the 'product'/'custom' sections.")
    parser.add_argument("--aux-code", help="Product auxiliary code for the 'product' section.")
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse_args())))
