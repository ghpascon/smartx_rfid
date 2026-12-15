from smartx_rfid.xgrid import XgridManager
from dotenv import load_dotenv
import asyncio
import os

load_dotenv()

xgrid = XgridManager(url="http://localhost:8000", user=os.getenv("XGRID_USER"), password=os.getenv("XGRID_PASSWORD"))


async def validate_login():
    is_valid = await xgrid.test_auth()
    print("Login valid:", is_valid)


asyncio.run(validate_login())
