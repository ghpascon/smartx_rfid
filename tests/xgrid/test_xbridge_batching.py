import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal

import httpx

from smartx_rfid.xgrid import XbridgeConfig, XgridManager


async def _manager(handler, config: XbridgeConfig) -> XgridManager:
    manager = XgridManager("https://xgrid.test", "user", "password", xbridge_config=config)
    await manager._client.aclose()
    manager._client = httpx.AsyncClient(
        base_url="https://xgrid.test/",
        transport=httpx.MockTransport(handler),
    )
    return manager


def test_tag_batch_sends_when_limit_is_reached():
    sent = asyncio.Event()
    payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        payloads.append(json.loads(request.read()))
        sent.set()
        return httpx.Response(200, json={"ok": True})

    async def run():
        manager = await _manager(handler, XbridgeConfig(batch_limit=2, tags_batch_time=10))
        try:
            await manager.xbridge_tags({"epc": "one"})
            await manager.xbridge_tags({"epc": "two"})
            await asyncio.wait_for(sent.wait(), timeout=1)
            assert payloads == [[{"epc": "one"}, {"epc": "two"}]]
        finally:
            await manager.aclose()

    asyncio.run(run())


def test_tag_batch_sends_when_time_expires():
    sent = asyncio.Event()
    payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        payloads.append(json.loads(request.read()))
        sent.set()
        return httpx.Response(200, json={"ok": True})

    async def run():
        manager = await _manager(handler, XbridgeConfig(batch_limit=10, tags_batch_time=0.02))
        try:
            await manager.xbridge_tags({"epc": "one"})
            await asyncio.wait_for(sent.wait(), timeout=1)
            assert payloads == [[{"epc": "one"}]]
        finally:
            await manager.aclose()

    asyncio.run(run())


def test_tag_batch_serializes_datetime_and_decimal_when_added():
    payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        payloads.append(json.loads(request.read()))
        return httpx.Response(200, json={"ok": True})

    async def run():
        manager = await _manager(handler, XbridgeConfig(batch_limit=10, tags_batch_time=10))
        tag = {
            "epc": "EPC1",
            "timestamp": datetime(2026, 12, 15, tzinfo=timezone.utc),
            "weight": Decimal("1.25"),
        }
        try:
            await manager.xbridge_tags(tag)
            # The queue owns a serialized snapshot, not references to mutable input.
            tag["timestamp"] = datetime(2030, 1, 1, tzinfo=timezone.utc)
            assert await manager.flush_xbridge_tags() is True
            assert payloads == [[{"epc": "EPC1", "timestamp": "2026-12-15T00:00:00+00:00", "weight": 1.25}]]
        finally:
            await manager.aclose()

    asyncio.run(run())
