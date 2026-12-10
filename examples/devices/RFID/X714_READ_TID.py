"""X714 through the DeviceManager: read_tid on -> off -> on.

1. Connect with ``read_tid=True`` and check that the tags come with TID.
2. ``update_device_config`` with ``read_tid=False`` and check that the TID disappeared.
3. ``update_device_config`` with ``read_tid=True`` again and check that the TID came back.

The reader must be connected by serial (port AUTO) with at least one tag in the field.
"""

import asyncio
import logging
import sys
import tempfile
import time

from smartx_rfid.devices import DeviceManager

logging.basicConfig(
    level=logging.WARNING,
    format="%(asctime)s - %(levelname)s - %(message)s",
    datefmt="%H:%M:%S",
)

DEVICE_NAME = "X714"
READ_SECONDS = 6  # how long the tags are collected in each phase
SETTLE_SECONDS = 0  # the reader settings are sent paced after connecting; wait until they are applied
CONNECT_TIMEOUT = 40

BASE_CONFIG = {
    "reader": "X714",
    "connection_type": "SERIAL",
    "port": "AUTO",
    "start_reading": True,
    "read_power": 22,
    "active_ant": [1],
}

# epc -> tag data of the current phase (cleared at the start of every phase)
collected: dict[str, dict] = {}
collecting = False
start_time = time.monotonic()

# Events shown in real time (tags are shown only while collecting)
LOGGED_EVENTS = {
    "connection",
    "reading",
    "setup_done",
    "serial_number",
    "setting",
    "reader_error",
    "tag_operation",
}


def log(message: str):
    print(f"[{time.monotonic() - start_time:6.1f}s] {message}", flush=True)


def on_event(device: dict, event_type: str, event_data=None):
    if event_type == "tag":
        if collecting:
            is_new = event_data["epc"] not in collected
            collected[event_data["epc"]] = event_data
            if is_new:
                log(f"  TAG epc={event_data['epc']} tid={event_data.get('tid') or '-'} rssi={event_data.get('rssi')}")
        return
    if event_type == "receive" and str(event_data).upper().startswith(("#ERROR", "#INVALID")):
        log(f"  READER ERROR (not python): {event_data}")
    elif event_type in LOGGED_EVENTS:
        log(f"  event {event_type}: {event_data}")


async def wait_reading(manager: DeviceManager) -> bool:
    """Wait until the (re)loaded device is connected and reading."""
    log("waiting for the reader to connect and start reading...")
    for _ in range(CONNECT_TIMEOUT * 2):
        device = manager.get_device(DEVICE_NAME)
        if device is not None and device.is_connected and device.is_reading:
            log(f"reader ready (serial number: {device.serial_number})")
            return True
        await asyncio.sleep(0.5)
    return False


async def read_tags() -> dict[str, dict]:
    global collecting
    collected.clear()
    collecting = True
    log(f"collecting tags for {READ_SECONDS}s...")
    await asyncio.sleep(READ_SECONDS)
    collecting = False
    return dict(collected)


async def run_phase(manager: DeviceManager, read_tid: bool) -> bool:
    label = "ON" if read_tid else "OFF"
    print(f"\n=== read_tid {label} ===", flush=True)
    if not await wait_reading(manager):
        log("FAIL: reader did not connect/start reading")
        return False

    log(f"waiting {SETTLE_SECONDS}s for the settings to be applied...")
    await asyncio.sleep(SETTLE_SECONDS)
    tags = await read_tags()
    with_tid = [epc for epc, tag in tags.items() if tag.get("tid")]
    log(f"tags read: {len(tags)} | with TID: {len(with_tid)}")

    if not tags:
        log("FAIL: no tags read (put a tag in front of the reader)")
        return False
    if read_tid and len(with_tid) != len(tags):
        log("FAIL: read_tid is on but some tags came without TID")
        return False
    if not read_tid and with_tid:
        log("FAIL: read_tid is off but tags still came with TID")
        return False
    log(f"OK: read_tid {label} validated")
    return True


async def main() -> int:
    results = []
    with tempfile.TemporaryDirectory() as devices_path:
        manager = DeviceManager(devices_path=devices_path, event_func=on_event)

        log("creating device with read_tid=True")
        ok, error = await manager.create_device_config(DEVICE_NAME, {**BASE_CONFIG, "read_tid": True})
        if not ok:
            log(f"Could not create the device: {error}")
            return 1
        connect_task = asyncio.create_task(manager.connect_devices())

        results.append(await run_phase(manager, read_tid=True))

        # The update rewrites the config, reloads the device and reconnects it.
        for read_tid in (False, True):
            log(f"update_device_config -> read_tid={read_tid}")
            ok, error = await manager.update_device_config(DEVICE_NAME, {**BASE_CONFIG, "read_tid": read_tid})
            if not ok:
                log(f"Could not update the device: {error}")
                results.append(False)
                break
            results.append(await run_phase(manager, read_tid=read_tid))

        await manager.delete_device_config(DEVICE_NAME)
        connect_task.cancel()

    passed = all(results) and len(results) == 3
    print("\nRESULT:", "PASSED" if passed else "FAILED", results)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
