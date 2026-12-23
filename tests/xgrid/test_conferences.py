import asyncio
from datetime import datetime, timezone

import httpx

from smartx_rfid.xgrid import XgridManager


def test_conference_expected_and_readings_routes():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "test-token"}})
        calls.append(request)
        if request.url.path.endswith("/expected"):
            return httpx.Response(200, json={"conference_id": "CONF-001", "products": []})
        return httpx.Response(200, json={"conference_id": "CONF-001", "status": "missing"})

    async def run():
        manager = XgridManager("https://xgrid.test", "user", "password")
        await manager._client.aclose()
        manager._client = httpx.AsyncClient(
            base_url="https://xgrid.test/",
            transport=httpx.MockTransport(handler),
        )
        try:
            expected = await manager.get_conference_expected("CONF-001")
            result = await manager.submit_conference_readings(
                "CONF-001",
                [
                    {
                        "epc": "3034257BF7194E4000000001",
                        "tid": "E200001",
                        "read_at": datetime(2026, 12, 23, 12, 30, tzinfo=timezone.utc),
                    }
                ],
            )

            assert expected == {"conference_id": "CONF-001", "products": []}
            assert result == {"conference_id": "CONF-001", "status": "missing"}
            assert [request.method for request in calls] == ["GET", "POST"]
            assert [request.url.path for request in calls] == [
                "/api/conferences/CONF-001/expected",
                "/api/conferences/CONF-001/readings",
            ]
            assert calls[1].read() == (
                b'{"tags":[{"epc":"3034257BF7194E4000000001","tid":"E200001","read_at":"2026-12-23T12:30:00+00:00"}]}'
            )
        finally:
            await manager.aclose()

    asyncio.run(run())
