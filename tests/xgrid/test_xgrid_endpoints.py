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
async def test_catalog_calls_use_openapi_routes_and_query_parameters():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=[])

    manager = await make_manager(handler)
    try:
        await manager.get_branches(limit=40, offset=10)
        await manager.get_models(category_id=3, limit=25, offset=5)

        assert requests[0].url.path == "/api/branches/get_branches"
        assert dict(requests[0].url.params) == {"limit": "40", "offset": "10"}
        assert requests[1].url.path == "/api/models/get_models"
        assert dict(requests[1].url.params) == {"category_id": "3", "limit": "25", "offset": "5"}
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_object_page_omits_none_filters_and_keeps_false_boolean():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"items": [], "total": 0})

    manager = await make_manager(handler)
    try:
        result = await manager.get_objects_page(category_id=3, q="camera", no_status=False)

        assert result == {"items": [], "total": 0}
        assert requests[0].url.path == "/api/objects/get_objects_page"
        assert dict(requests[0].url.params) == {
            "category_id": "3",
            "no_status": "false",
            "q": "camera",
            "limit": "25",
            "offset": "0",
        }
        assert "company_id" not in requests[0].url.params
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_object_registration_sends_payload_and_unique_code_list():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True, "id": 12})

    manager = await make_manager(handler)
    payload = {
        "model_id": 20,
        "base_location_id": 10,
        "unique_code": "PATRIMONIO-0001",
        "epc": "000000000000000000000001",
        "tid": None,
    }
    try:
        assert await manager.add_object(payload) == {"ok": True, "id": 12}
        assert await manager.get_objects_by_unique_codes(["A-1", "A-2"]) == {"ok": True, "id": 12}

        assert requests[0].url.path == "/api/objects/add_object"
        assert json.loads(requests[0].content) == payload
        assert requests[1].url.path == "/api/objects/get_objects_by_unique_codes"
        assert json.loads(requests[1].content) == ["A-1", "A-2"]
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_text_path_segments_are_url_encoded():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": 1})

    manager = await make_manager(handler)
    try:
        await manager.get_category_by_name("Câmera / A")
        assert requests[0].url.raw_path == b"/api/categories/get_category_by_name/C%C3%A2mera%20%2F%20A"
    finally:
        await manager.aclose()


@pytest.mark.asyncio
async def test_encoding_rule_routes_send_expected_payload():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"id": 7})

    manager = await make_manager(handler)
    payload = {
        "code_type": "sku",
        "code": "CAM-01",
        "encoding_type": "gtin",
        "name": "GTIN camisa",
        "model_id": 20,
    }
    try:
        await manager.add_encoding_rule(payload)
        assert requests[0].url.path == "/api/encoding_rules/add_encoding_rule"
        assert json.loads(requests[0].content) == payload
    finally:
        await manager.aclose()
