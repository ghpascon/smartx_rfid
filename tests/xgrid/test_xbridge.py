import asyncio
from typing import Any

import httpx
import pytest

from smartx_rfid.devices import DeviceManager
from smartx_rfid.xgrid import XbridgeConfig, XgridAPIError, XgridManager
from smartx_rfid.xgrid.xbridge import Xbridge


async def _manager(handler, **kwargs: Any) -> XgridManager:
    manager = XgridManager(
        "https://xgrid.test",
        "user",
        "password",
        **kwargs,
    )
    await manager._client.aclose()
    manager._client = httpx.AsyncClient(
        base_url="https://xgrid.test/",
        transport=httpx.MockTransport(handler),
    )
    return manager


def test_xbridge_batches_dict_and_flushes_as_list():
    sent_payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        sent_payloads.append(request.read())
        return httpx.Response(200, json={"ok": True})

    async def run():
        manager = await _manager(
            handler,
            xbridge_config=XbridgeConfig(batch_limit=2, tags_batch_time=10),
        )
        try:
            assert await manager.xbridge_tags({"epc": "one"}) == 1
            assert await manager.flush_xbridge_tags() is True
            assert len(sent_payloads) == 1
            assert httpx.Response(200, content=sent_payloads[0]).json() == [{"epc": "one"}]
        finally:
            await manager.aclose()

    asyncio.run(run())


def test_xbridge_retries_transient_payload_failure():
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, json={"error": "temporarily unavailable"})
        return httpx.Response(200, json={"ok": True})

    async def run():
        manager = await _manager(handler, payload_max_retries=1, payload_retry_backoff=0)
        try:
            result = await manager.xbridge_tags({"epc": "one"})
            assert result == {"ok": True}
            assert attempts == 2
        finally:
            await manager.aclose()

    asyncio.run(run())


def test_tag_409_exposes_structured_server_error(caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        return httpx.Response(
            409,
            json={
                "error": "Um ou mais EPCs já estão registrados em outra conferência desta empresa",
                "conflicts": [
                    {"epc": "300000000000000000000001", "conference_id": "CONF-ANTIGA-01"},
                    {"epc": "300000000000000000000002", "conference_id": "CONF-ANTIGA-02"},
                ],
            },
        )

    async def run():
        manager = await _manager(handler)
        try:
            with pytest.raises(XgridAPIError) as error:
                await manager.xbridge_tags({"tid": "missing-epc"})
            assert "2 conflito(s)" in str(error.value)
            assert error.value.error_data["conflicts"][0]["conference_id"] == "CONF-ANTIGA-01"
            assert error.value.to_dict() == {
                "error": "Um ou mais EPCs já estão registrados em outra conferência desta empresa",
                "conflicts": [
                    {"epc": "300000000000000000000001", "conference_id": "CONF-ANTIGA-01"},
                    {"epc": "300000000000000000000002", "conference_id": "CONF-ANTIGA-02"},
                ],
                "status_code": 409,
            }
        finally:
            await manager.aclose()

    asyncio.run(run())
    assert "Xbridge tag batch rejected: status=409" in caplog.text
    assert "Um ou mais EPCs já estão registrados" in caplog.text


def test_keepalive_worker_reads_device_manager_periodically():
    keepalive_sent = asyncio.Event()
    second_provider_call = asyncio.Event()
    payloads = []

    class TrackingDeviceManager(DeviceManager):
        def __init__(self):
            super().__init__(devices_path="")
            self.provider_calls = 0

        def get_device_info(self, name=None, include_config=False):
            self.provider_calls += 1
            if self.provider_calls >= 2:
                second_provider_call.set()
            return [{"sequence": self.provider_calls}]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        if request.url.path == "/api/xbridge/keepalive":
            payloads.append(httpx.Response(200, content=request.read()).json())
            keepalive_sent.set()
        return httpx.Response(200, json={"ok": True})

    async def run():
        device_manager = TrackingDeviceManager()
        manager = await _manager(
            handler,
            xbridge_config=XbridgeConfig(
                device_manager=device_manager,
                keepalive_interval=0.01,
            ),
        )
        try:
            await manager.start_xbridge()
            await asyncio.wait_for(keepalive_sent.wait(), timeout=1)
            await asyncio.wait_for(second_provider_call.wait(), timeout=1)
            assert device_manager.provider_calls >= 2
        finally:
            await manager.aclose()

    asyncio.run(run())


def test_keepalive_config_reader_job_updates_device_matching_serial(tmp_path):
    job_applied = asyncio.Event()
    job_device_names = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        if request.url.path == "/api/xbridge/keepalive":
            return httpx.Response(
                200,
                json={
                    "message": "Keepalive recebido",
                    "jobs": [
                        {
                            "serial_number": "SIMULATOR-0002",
                            "type": "config_reader",
                            "data": {
                                "reader": "SIMULATOR",
                                "epc_start": "000000000000000000000010",
                                "tid_start": "e28000000000000000000010",
                                "send_interval": 2,
                                "serial_number": "SIMULATOR-0002",
                                "start_reading": True,
                            },
                        }
                    ],
                },
            )
        return httpx.Response(200, json={"ok": True})

    async def run():
        device_manager = DeviceManager(devices_path=str(tmp_path))
        await device_manager.create_device_config(
            "simulator_one",
            {"READER": "SIMULATOR", "SERIAL_NUMBER": "SIMULATOR-0001", "EXTRA": "preserve"},
        )
        await device_manager.create_device_config(
            "simulator_two",
            {"READER": "SIMULATOR", "SERIAL_NUMBER": "SIMULATOR-0002", "SEND_INTERVAL": 1},
        )

        original_update = device_manager.update_device_config

        async def track_update(name, data):
            job_device_names.append(name)
            result = await original_update(name, data)
            job_applied.set()
            return result

        device_manager.update_device_config = track_update
        manager = await _manager(
            handler,
            xbridge_config=XbridgeConfig(
                device_manager=device_manager,
                keepalive_interval=10,
            ),
        )
        try:
            await manager.start_xbridge()
            await asyncio.wait_for(job_applied.wait(), timeout=1)

            updated = device_manager.get_device_config("simulator_two")
            unchanged = device_manager.get_device_config("simulator_one")
            assert job_device_names == ["simulator_two"]
            assert updated is not None
            assert updated["send_interval"] == 2
            assert updated["epc_start"] == "000000000000000000000010"
            assert unchanged is not None
            assert unchanged["extra"] == "preserve"
        finally:
            await manager.aclose()

    asyncio.run(run())


def test_unknown_keepalive_job_type_is_logged_and_skipped(caplog):
    async def unused_sender(_payload):
        return None

    async def run():
        device_manager = DeviceManager(devices_path="")
        bridge = Xbridge(
            XbridgeConfig(device_manager=device_manager, keepalive_interval=10),
            send_tags=unused_sender,
            send_keepalive=unused_sender,
        )

        assert bridge.device_manager is device_manager
        assert "config_reader" in bridge._job_handlers
        await bridge._handle_keepalive_jobs({"jobs": [{"type": "future_job"}]})

    asyncio.run(run())
    assert "Nenhum handler registrado para job Xbridge" in caplog.text


def test_plain_xgrid_does_not_batch_or_start_xbridge():
    sent_payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/login":
            return httpx.Response(200, json={"content": {"token": "token"}})
        sent_payloads.append(request.read())
        return httpx.Response(200, json={"ok": True})

    async def run():
        manager = await _manager(handler)
        try:
            assert await manager.xbridge_tags({"epc": "one"}) == {"ok": True}
            assert len(sent_payloads) == 1
            assert httpx.Response(200, content=sent_payloads[0]).json() == [{"epc": "one"}]
        finally:
            await manager.aclose()

    asyncio.run(run())


def test_xbridge_tag_upload_can_be_disabled():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    async def run():
        manager = await _manager(
            handler,
            xbridge_config=XbridgeConfig(send_tags=False),
        )
        try:
            assert await manager.xbridge_tags({"epc": "not-uploaded"}) is False
            await manager.start_xbridge()
            assert requests == []
            assert manager._xbridge is not None
            assert manager._xbridge._tags_task is None
        finally:
            await manager.aclose()

    asyncio.run(run())
