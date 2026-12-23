import asyncio

import httpx
import pytest

from smartx_rfid.xgrid import XgridManager


def test_master_role_is_rejected_without_caching_token():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"content": {"role": "master", "token": "must-not-be-saved", "expires_at": None}},
        )

    async def run():
        manager = XgridManager("https://xgrid.test", "user", "password")
        await manager._client.aclose()
        manager._client = httpx.AsyncClient(
            base_url="https://xgrid.test/",
            transport=httpx.MockTransport(handler),
        )
        manager._token = "previous-token"
        manager._token_expires_at = None
        try:
            with pytest.raises(PermissionError, match="role 'master'"):
                await manager.auth()
            assert manager._token is None
            assert manager._token_expires_at is None
            assert manager._auth_content is None
        finally:
            await manager.aclose()

    asyncio.run(run())


def test_master_role_matching_ignores_case_and_whitespace():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"content": {"role": " MASTER ", "token": "blocked"}})

    async def run():
        manager = XgridManager("https://xgrid.test", "user", "password")
        await manager._client.aclose()
        manager._client = httpx.AsyncClient(
            base_url="https://xgrid.test/",
            transport=httpx.MockTransport(handler),
        )
        try:
            with pytest.raises(PermissionError):
                await manager.ensure_token()
            assert manager._token is None
        finally:
            await manager.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status_code", "token_after_request"),
    [(401, None), (409, "cached-token")],
)
def test_request_invalidates_cached_token_only_on_401(status_code, token_after_request):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"error": "request rejected"})

    async def run():
        manager = XgridManager("https://xgrid.test", "user", "password")
        await manager._client.aclose()
        manager._client = httpx.AsyncClient(
            base_url="https://xgrid.test/",
            transport=httpx.MockTransport(handler),
        )
        manager._token = "cached-token"
        manager._token_expires_at = None
        try:
            with pytest.raises(httpx.HTTPStatusError):
                await manager._request("GET", "api/test")
            assert manager._token == token_after_request
        finally:
            await manager.aclose()

    asyncio.run(run())


def test_master_denial_blocks_later_tag_and_keepalive_requests_without_relogin():
    login_calls = 0
    payload_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal login_calls, payload_calls
        if request.url.path == "/api/auth/login":
            login_calls += 1
            return httpx.Response(200, json={"content": {"role": "master", "token": "blocked"}})
        payload_calls += 1
        return httpx.Response(200, json={"ok": True})

    async def run():
        manager = XgridManager("https://xgrid.test", "user", "password")
        await manager._client.aclose()
        manager._client = httpx.AsyncClient(
            base_url="https://xgrid.test/",
            transport=httpx.MockTransport(handler),
        )
        try:
            with pytest.raises(PermissionError, match="role 'master'"):
                await manager.xbridge_tags({"epc": "tag"})
            with pytest.raises(PermissionError, match="role 'master'"):
                await manager._send_xbridge_keepalive({"device": "reader"})
            with pytest.raises(PermissionError, match="role 'master'"):
                await manager.ensure_token()
            assert login_calls == 1
            assert payload_calls == 0
            assert manager._token is None
        finally:
            await manager.aclose()

    asyncio.run(run())
