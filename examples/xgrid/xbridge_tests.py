from smartx_rfid.xgrid import XgridManager, XbridgeConfig
from smartx_rfid.utils import TagList
from smartx_rfid.devices import DeviceManager
import asyncio
import logging
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO)


def normalize_device(device) -> dict:
    """
    Normalize a device identifier into a dict ``{"name": ..., "serial_number": ...}``.

    Accepts a dict (extra keys are preserved) or a plain string, which is
    treated as the device name.
    """
    if isinstance(device, dict):
        result = dict(device)
        result["name"] = result.get("name") or "UNKNOWN"
        result.setdefault("serial_number", None)
        return result
    name = "UNKNOWN" if device is None else str(device)
    return {"name": name, "serial_number": None}


tags = TagList(unique_identifier="tid")
xgrid: XgridManager


def event_handler(device: dict, event_type: str, event_data):
    if event_type == "tag":
        device = normalize_device(device)
        new_tag, tag = tags.add(event_data, device=device)
        if new_tag:
            asyncio.create_task(xgrid.xbridge_tags(tag))

    # logging.info(f"Device: {device}, Event Type: {event_type}, Event Data: {event_data}")


DEVICES_PATH = Path(__file__).parent / "devices"
devices = DeviceManager(devices_path=str(DEVICES_PATH), event_func=event_handler)


async def main():
    # Created inside the running loop: Xbridge (and keepalive) starts automatically.
    global xgrid
    xgrid = XgridManager(
        url="http://localhost:8000",
        user=os.getenv("XGRID_USER"),
        password=os.getenv("XGRID_PASSWORD"),
        xbridge_config=XbridgeConfig(
            keepalive_data=lambda: devices.get_device_info(include_config=True), keepalive_interval=10
        ),
    )
    await devices.connect_devices()
    while True:
        await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(main())
