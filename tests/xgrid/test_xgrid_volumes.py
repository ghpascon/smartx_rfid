import json

import httpx
import pytest

from smartx_rfid.xgrid import XgridManager


async def make_manager(handler):
    manager = XgridManager("https://xgrid.test", "user", "password")
    await manager._client.aclose()
    manager._client = httpx.AsyncClient(
        base_url="https://xgrid.test/",
        transport=httpx.MockTransport(handler),
    )
    manager._token = "test-token"
    return manager


@pytest.mark.asyncio
async def test_volume_creation_list_detail_and_events_routes():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"items": [], "count": 0})

    manager = await make_manager(handler)
    try:
        await manager.create_box("CX-000123", ["e20000000000000000000001"])
        await manager.create_pallet("PAL-000045", [71, 72])
        await manager.get_volumes(
            volume_type="box",
            status="all",
            search="CX-001",
            limit=50,
            offset=10,
        )
        await manager.get_volume(71)
        await manager.get_volume_by_code("CX / 000123")
        await manager.get_volume_events(71)
        await manager.get_volume_events_by_code("CX / 000123")

        assert [request.url.path for request in requests] == [
            "/api/volumes/boxes",
            "/api/volumes/pallets",
            "/api/volumes",
            "/api/volumes/71",
            "/api/volumes/by-code/CX / 000123",
            "/api/volumes/71/events",
            "/api/volumes/by-code/CX / 000123/events",
        ]
        assert requests[4].url.raw_path == b"/api/volumes/by-code/CX%20%2F%20000123"
        assert requests[6].url.raw_path == b"/api/volumes/by-code/CX%20%2F%20000123/events"
        assert json.loads(requests[0].content) == {
            "code": "CX-000123",
            "epcs": ["e20000000000000000000001"],
        }
        assert json.loads(requests[1].content) == {"code": "PAL-000045", "box_ids": [71, 72]}
        assert dict(requests[2].url.params) == {
            "volume_type": "box",
            "status": "all",
            "search": "CX-001",
            "limit": "50",
            "offset": "10",
        }
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_volume_checks_and_dismantle_send_documented_payloads():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/check"):
            return httpx.Response(200, json={"check": {"status": "ok", "event_id": 123}})
        return httpx.Response(200, json={"message": "Volume desmontado"})

    manager = await make_manager(handler)
    tags = [{"epc": "e20000000000000000000001", "device_serial_number": "READER-DOCA-01"}]
    try:
        result = await manager.check_volume(71, tags)
        assert result == {"check": {"status": "ok", "event_id": 123}}
        await manager.check_volume_by_code("CX 000123", tags)
        await manager.dismantle_volume(71, confirmed=True)
        await manager.dismantle_volume_by_code("CX 000123", confirmed=False)
        await manager.check_virtual_box("READER-DOCA-01", tags)

        assert [request.url.path for request in requests] == [
            "/api/volumes/71/check",
            "/api/volumes/by-code/CX 000123/check",
            "/api/volumes/71/dismantle",
            "/api/volumes/by-code/CX 000123/dismantle",
            "/api/devices/check_virtual_box",
        ]
        assert requests[1].url.raw_path == b"/api/volumes/by-code/CX%20000123/check"
        assert requests[3].url.raw_path == b"/api/volumes/by-code/CX%20000123/dismantle"
        assert json.loads(requests[0].content) == {"tags": tags}
        assert json.loads(requests[1].content) == {"tags": tags}
        assert json.loads(requests[2].content) == {"confirmed": True}
        assert json.loads(requests[3].content) == {"confirmed": False}
        assert json.loads(requests[4].content) == {
            "device_serial_number": "READER-DOCA-01",
            "tags": tags,
        }
    finally:
        await manager.aclose()
