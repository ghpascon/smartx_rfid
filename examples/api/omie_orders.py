import logging
import os
from smartx_rfid.api.omie import ApiOmie
import asyncio
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO)

OMIE_APP_KEY = os.getenv("OMIE_APP_KEY")
OMIE_APP_SECRET = os.getenv("OMIE_APP_SECRET")

omie = ApiOmie(
    app_key=OMIE_APP_KEY,
    app_secret=OMIE_APP_SECRET,
)


async def main():
    omie_orders = await omie.get_all_orders(start_date="01/09/2026")
    orders = omie_orders.get("orders", [])
    logging.info(f"Total orders fetched: {len(orders)}")
    logging.info("Sample order data:")
    logging.info(orders[0].keys() if orders else "No orders found")
    logging.info(orders[:5])


asyncio.run(main())
