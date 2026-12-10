import json

import httpx
import pytest

from smartx_rfid.devices.RFID.R700_IOT._main import R700_IOT
from smartx_rfid.devices.RFID.R700_IOT.reader_api import ReaderApiError
from smartx_rfid.devices.RFID.R700_IOT.reader_settings import build_reading_config


@pytest.fixture
def reader():
    device = R700_IOT(name="R", ip="reader.local")
    device.events = []
    device.emit_event = lambda event_type, data=None: device.events.append((event_type, data))
    device.is_connected = True
    return device


def mock_session(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://reader.local")


def events_of(reader, event_type):
    return [data for kind, data in reader.events if kind == event_type]


# ------------------------------------------------------------------ config
def test_default_config_matches_previous_behaviour():
    config = build_reading_config()
    assert "startTriggers" not in config
    ant = config["antennaConfigs"][0]
    assert ant["antennaPort"] == 1 and ant["transmitPowerCdbm"] == 3000 and ant["rfMode"] == 4
    assert ant["inventorySearchMode"] == "single-target" and ant["receiveSensitivityDbm"] == -80
    assert "protectedModePinHex" not in ant


def test_invalid_values_fall_back_to_defaults():
    config = build_reading_config(session=9, read_power=5000, read_rssi=10, rf_mode=7, search_mode="x", active_ant=[9])
    ant = config["antennaConfigs"][0]
    assert (ant["inventorySession"], ant["transmitPowerCdbm"], ant["receiveSensitivityDbm"]) == (1, 3000, -80)
    assert ant["rfMode"] == 4 and ant["inventorySearchMode"] == "single-target" and ant["antennaPort"] == 1


def test_power_is_converted_and_rounded_to_step():
    assert build_reading_config(read_power=27)["antennaConfigs"][0]["transmitPowerCdbm"] == 2700
    assert build_reading_config(read_power=2713)["antennaConfigs"][0]["transmitPowerCdbm"] == 2725


def test_advanced_parameters_are_built():
    config = build_reading_config(
        active_ant=[1, 2],
        filters=[{"memory": "epc", "mask": "e280"}],
        filter_link="intersection",
        tag_memory_reads=[{"memory": "user", "word_count": 4}],
        tag_access_password="00000001",
        antenna_names={1: "in"},
        gpi_start=True,
        gpi_pin=2,
        reporting_interval=0,
        event_fields={"frequency": True, "epcHex": False},
        search_mode="dual-target",
    )
    ant1, ant2 = config["antennaConfigs"]
    assert ant1["filtering"]["filters"][0] == {
        "action": "include",
        "tagMemoryBank": "epc",
        "bitOffset": 32,
        "mask": "E280",
        "maskLength": 16,
    }
    assert ant1["filtering"]["filterLink"] == "intersection"
    assert ant1["tagMemoryReads"] == [{"memoryBank": "user", "wordOffset": 0, "wordCount": 4}]
    assert ant1["tagAccessPasswordHex"] == "00000001" and ant1["antennaName"] == "in"
    assert "antennaName" not in ant2 and ant2["inventorySearchMode"] == "dual-target"
    assert config["startTriggers"][0]["gpiTransitionEvent"]["gpi"] == 2
    tag_inventory = config["eventConfig"]["tagInventory"]
    assert tag_inventory["tagReporting"]["reportingIntervalSeconds"] == 0
    assert tag_inventory["frequency"] == "enabled" and tag_inventory["epcHex"] == "enabled"


def test_constructor_uses_builder_and_verify_ssl():
    device = R700_IOT(name="R", filters={"mask": "ABCD"}, verify_ssl=True, protected_inventory_active=True)
    assert device.verify_ssl is True and device.is_protected_inventory_active is True
    ant = device.reading_config["antennaConfigs"][0]
    assert ant["filtering"]["filters"][0]["mask"] == "ABCD" and ant["protectedModePinHex"] == "12345678"
    assert R700_IOT(name="R").verify_ssl is False


# ------------------------------------------------------------------ settings
@pytest.mark.asyncio
async def test_settings_update_config_without_restart(reader):
    assert await reader.set_read_power(20, restart=False)
    assert reader.reading_config["antennaConfigs"][0]["transmitPowerCdbm"] == 2000
    await reader.set_session(2, restart=False)
    await reader.set_rf_mode(1002, restart=False)
    await reader.set_filters({"mask": "AA"}, restart=False)
    ant = reader.reading_config["antennaConfigs"][0]
    assert ant["inventorySession"] == 2 and ant["rfMode"] == 1002 and "filtering" in ant
    await reader.clear_filters(restart=False)
    assert "filtering" not in reader.reading_config["antennaConfigs"][0]


@pytest.mark.asyncio
async def test_settings_validate_arguments(reader):
    for call in (
        reader.set_read_power(99),
        reader.set_session(4),
        reader.set_rf_mode(7),
        reader.set_receive_sensitivity(0),
        reader.set_event_fields({"epcHex": False}),
        reader.set_antenna(1, active=False),
    ):
        with pytest.raises(ValueError):
            await call


@pytest.mark.asyncio
async def test_set_antenna_adds_and_removes(reader):
    await reader.set_antenna(2, power=25, rssi=-60, restart=False)
    ports = [a["antennaPort"] for a in reader.reading_config["antennaConfigs"]]
    assert ports == [1, 2]
    assert reader.reading_config["antennaConfigs"][1]["transmitPowerCdbm"] == 2500
    await reader.set_antenna(1, active=False, restart=False)
    assert [a["antennaPort"] for a in reader.reading_config["antennaConfigs"]] == [2]


@pytest.mark.asyncio
async def test_setting_restarts_running_inventory(reader):
    calls = []

    async def fake_stop(session):
        calls.append("stop")
        return True

    async def fake_start(session):
        calls.append("start")
        return True

    reader._session = mock_session(lambda request: httpx.Response(200))
    reader._stop_inventory, reader._start_inventory = fake_stop, fake_start
    reader.is_reading = True
    assert await reader.set_session(3)
    assert calls == ["stop", "start"]
    await reader._session.aclose()


# ------------------------------------------------------------------ api
@pytest.mark.asyncio
async def test_api_request_returns_json_and_retries(reader):
    attempts = []

    def handler(request):
        attempts.append(request)
        if len(attempts) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"ok": True})

    reader._session = mock_session(handler)
    assert await reader.api_request("GET", "system", retry_delay=0) == {"ok": True}
    assert len(attempts) == 2
    assert str(attempts[0].url) == "https://reader.local/api/v1/system"
    await reader._session.aclose()


@pytest.mark.asyncio
async def test_api_request_raises_with_reader_message(reader):
    reader._session = mock_session(lambda request: httpx.Response(400, json={"message": "bad region"}))
    with pytest.raises(ReaderApiError) as exc:
        await reader.api_request("PUT", "system/region", {"operatingRegion": "x"})
    assert exc.value.status_code == 400 and "bad region" in str(exc.value)
    with pytest.raises(ValueError):
        await reader.api_request("PATCH", "system")
    await reader._session.aclose()


@pytest.mark.asyncio
async def test_get_info_and_temperature(reader):
    responses = {
        "/api/v1/system": {"serialNumber": "123", "productModel": "R700", "manufacturer": "Impinj"},
        "/api/v1/system/image": {"primaryFirmware": "8.4.1"},
        "/api/v1/status": {"status": "idle", "interface": "rest", "time": "t"},
        "/api/v1/system/temperature": {"systemTemperature": 41},
    }
    reader._session = mock_session(lambda request: httpx.Response(200, json=responses[request.url.path]))
    info = await reader.get_info()
    assert info["serial_number"] == "123" and info["firmware"] == "8.4.1" and info["status"] == "idle"
    assert events_of(reader, "reader_info") == [info]
    assert await reader.get_temperature() == 41
    assert events_of(reader, "temperature") == [41]
    await reader._session.aclose()


@pytest.mark.asyncio
async def test_wrappers_send_expected_payloads(reader):
    sent = []

    def handler(request):
        sent.append((request.method, request.url.path, json.loads(request.content) if request.content else None))
        return httpx.Response(204)

    reader._session = mock_session(handler)
    await reader.reboot()
    await reader.set_region("BR")
    await reader.set_power_source("poeplus")
    await reader.set_gpis(transition_events=True)
    assert sent == [
        ("POST", "/api/v1/system/reboot", None),
        ("PUT", "/api/v1/system/region", {"operatingRegion": "BR"}),
        ("PUT", "/api/v1/system/power", {"powerSource": "poeplus"}),
        ("PUT", "/api/v1/device/gpis", {"gpiTransitionEvents": "enabled"}),
    ]
    with pytest.raises(ValueError):
        await reader.set_power_source("battery")
    with pytest.raises(ValueError):
        await reader.check_tag_presence(epc_hex="AA")
    await reader._session.aclose()


# ------------------------------------------------------------------ tag commands
@pytest.fixture
def access(reader):
    reader.is_reading = True
    reader.sent = []

    async def fake_send(config, **kwargs):
        reader.sent.append(config)
        return True

    reader.send_write_command = fake_send
    return reader


@pytest.mark.asyncio
async def test_tag_commands_build_access_configuration(access):
    await access.read_data("user", 2, 4, "epc", "e280aabb", password="00000001")
    config = access.sent[-1]
    assert config["accessCommands"] == [
        {"identifier": "read_data", "read": {"memoryBank": "user", "wordOffset": 2, "wordCount": 4}}
    ]
    assert config["tagAccessPasswordHex"] == "00000001"
    assert config["tagSelectors"] == [
        {"action": "include", "tagMemoryBank": "epc", "bitOffset": 32, "mask": "E280AABB", "maskLength": 32}
    ]

    await access.write_block("user", 0, "abcd", "tid", "E2" + "0" * 22)
    command = access.sent[-1]["accessCommands"][0]
    assert command == {
        "identifier": "tag_write",
        "blockWrite": {"memoryBank": "user", "wordOffset": 0, "dataHex": "ABCD"},
    }
    assert access.sent[-1]["tagSelectors"][0]["bitOffset"] == 0

    await access.erase("user", 1, 2, "epc", "AABB")
    assert access.sent[-1]["accessCommands"][0]["blockWrite"]["dataHex"] == "00000000"

    await access.lock("access", "password", "epc", "AABB")
    assert access.sent[-1]["accessCommands"][0]["lock"] == {
        "lockOperations": [{"action": "lock", "field": "access-password"}]
    }


@pytest.mark.asyncio
async def test_tag_commands_validate_and_require_inventory(access):
    with pytest.raises(ValueError):
        await access.lock("epc", "permlock", "epc", "AABB")
    with pytest.raises(ValueError):
        await access.write_block("tid", 0, "AAAA", "epc", "AABB")
    with pytest.raises(ValueError):
        await access.read_data("user", 0, 61, "epc", "AABB")
    with pytest.raises(ValueError):
        await access.read_data("user", 0, 1, "epc", "AABB", password="123")
    assert access.sent == []
    access.is_reading = False
    with pytest.raises(RuntimeError):
        await access.read_data("user", 0, 1, "epc", "AABB")


# ------------------------------------------------------------------ events
@pytest.mark.asyncio
async def test_on_tag_publishes_operations_and_memory(reader):
    reader._last_read = {"memory": "user", "address": 0}
    await reader.on_tag(
        {
            "epcHex": "AABB",
            "antennaPort": 1,
            "peakRssiCdbm": -5000,
            "tagAccessResponses": [
                {"command": "read", "identifier": "read_data", "response": "success", "dataHex": "1234"},
                {"command": "lock", "identifier": "lock", "response": "tag-memory-locked-error"},
            ],
            "tagMemoryData": [{"memoryBank": "user", "wordOffset": 0, "tagDataHex": "FFFF"}],
        }
    )
    ops = events_of(reader, "tag_operation")
    assert ops[0]["operation"] == "read_data" and ops[0]["success"] is True
    assert ops[0]["data"] == {"memory": "user", "address": 0, "data": "1234"}
    assert ops[1]["success"] is False and ops[1]["error"] == "tag-memory-locked-error"
    assert events_of(reader, "tag_memory")[0]["data"] == [{"memory": "user", "address": 0, "data": "FFFF"}]
    assert len(events_of(reader, "tag")) == 1


@pytest.mark.asyncio
async def test_on_tag_aggregates_write_epc_responses(reader):
    responses = [{"command": "block-write", "identifier": str(i), "response": "success"} for i in (1, 2, 3)]
    await reader.on_tag({"epcHex": "AABB", "antennaPort": 1, "peakRssiCdbm": 0, "tagAccessResponses": responses})
    ops = events_of(reader, "tag_operation")
    assert len(ops) == 1 and ops[0]["operation"] == "write_epc" and ops[0]["success"] is True


@pytest.mark.asyncio
async def test_stream_events(reader):
    await reader.on_stream_event({"gpiTransitionEvent": {"gpi": 1, "transition": "low-to-high"}})
    await reader.on_stream_event({"antennaDisconnectedEvent": {"antennaPort": 2}})
    await reader.on_stream_event({"overflowEvent": {"eventsPurged": 3}})
    assert events_of(reader, "gpi")[0]["pin"] == 1 and events_of(reader, "gpi")[0]["state"] is True
    assert events_of(reader, "antenna_error") == [{"antenna": 2, "error": "disconnected"}]
    assert events_of(reader, "overflow") == [{"eventsPurged": 3}]
