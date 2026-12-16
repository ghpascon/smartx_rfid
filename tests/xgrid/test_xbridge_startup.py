import asyncio

import httpx

from smartx_rfid.devices import DeviceManager
from smartx_rfid.xgrid import XbridgeConfig, XgridManager


def _manager(handler) -> XgridManager:
    manager = XgridManager(
        "https://xgrid.test",
        "user",
        "password",
        xbridge_config=XbridgeConfig(
            device_manager=DeviceManager(devices_path=""),
            keepalive_interval=0.01,
        ),
    )
    manager._client = httpx.AsyncClient(
        base_url="https://xgrid.test/",
        transport=httpx.MockTransport(handler),
    )
    return manager


def test_xbridge_auto_starts_when_manager_is_created_inside_running_loop():
    keepalive_sent = asyncio.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        if request.url.path == "/api/xbridge/keepalive":
            keepalive_sent.set()
        return httpx.Response(200, json={"ok": True})

    async def run():
        manager = _manager(handler)
        try:
            await asyncio.wait_for(keepalive_sent.wait(), timeout=1)
        finally:
            await manager.aclose()

    asyncio.run(run())


def test_xbridge_start_fallback_when_manager_was_created_without_loop():
    keepalive_sent = asyncio.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        if request.url.path == "/api/xbridge/keepalive":
            keepalive_sent.set()
        return httpx.Response(200, json={"ok": True})

    manager = _manager(handler)

    async def run():
        try:
            async with manager:
                await asyncio.wait_for(keepalive_sent.wait(), timeout=1)
        finally:
            await manager.aclose()

    asyncio.run(run())
