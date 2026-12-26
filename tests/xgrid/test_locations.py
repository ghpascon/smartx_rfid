import asyncio

import httpx

from smartx_rfid.xgrid import XgridManager


def test_get_locations_with_pagination():
    calls = []
    locations = [
        {
            "id": 10,
            "name": "Sala",
            "description": None,
            "branch_id": 5,
            "branch_name": "Principal",
            "company_id": 2,
            "latitude": -23.6415,
            "longitude": -46.6652,
            "company_name": "Smartx",
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "test-token"}})
        calls.append(request)
        return httpx.Response(200, json=locations)

    async def run():
        manager = XgridManager("https://xgrid.test", "user", "password")
        await manager._client.aclose()
        manager._client = httpx.AsyncClient(
            base_url="https://xgrid.test/",
            transport=httpx.MockTransport(handler),
        )
        try:
            result = await manager.get_locations(limit=100, offset=0)

            assert result == locations
            assert len(calls) == 1
            assert calls[0].method == "GET"
            assert calls[0].url.path == "/api/locations/get_locations"
            assert calls[0].url.params.get("limit") == "100"
            assert calls[0].url.params.get("offset") == "0"
            assert calls[0].headers["Authorization"] == "Bearer test-token"
        finally:
            await manager.aclose()

    asyncio.run(run())
