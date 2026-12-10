import pytest

from smartx_rfid.devices.RFID.SIMULATOR._main import SIMULATOR
from smartx_rfid.devices.device_manager import DeviceManager


@pytest.fixture
def sim():
    device = SIMULATOR(name="SIM")
    device.events = []
    device.emit_event = lambda event_type, data=None: device.events.append((event_type, data))
    device.is_connected = True
    return device


def events_of(device, event_type):
    return [data for kind, data in device.events if kind == event_type]


@pytest.mark.asyncio
async def test_simulator_info_temperature_and_settings(sim):
    info = await sim.get_info()
    assert info["model"] == "SIMULATOR" and events_of(sim, "reader_info") == [info]
    assert await sim.get_temperature() == 30
    await sim.set_read_power(18)
    await sim.set_session(2)
    await sim.set_rf_mode(3)
    await sim.set_antenna(2, power=10, rssi=-70)
    assert sim.read_power == 18 and sim.session == 2 and sim.rf_mode == 3
    assert sim.antennas[2] == {"active": True, "power": 10, "rssi": -70}
    await sim.set_antenna(2, active=False)
    assert sim.antennas[2]["active"] is False
    with pytest.raises(ValueError):
        await sim.set_session(9)
    with pytest.raises(ValueError):
        await sim.set_read_power(99)


@pytest.mark.asyncio
async def test_simulator_tag_buffer(sim):
    sim._tag_buffer["AA"] = {"epc": "AA"}
    assert await sim.get_tags() == [{"epc": "AA"}]
    assert events_of(sim, "tags_list") == [[{"epc": "AA"}]]
    await sim.clear_tags()
    assert await sim.get_tags() == []
    assert events_of(sim, "tags_cleared") == [None]


@pytest.mark.asyncio
async def test_simulator_tag_memory_operations(sim):
    await sim.write_block("user", 1, "abcd1234", "epc", "AABBCCDD")
    await sim.read_data("user", 1, 2, "epc", "AABBCCDD")
    await sim.read_data("user", 0, 1, "epc", "AABBCCDD")
    ops = events_of(sim, "tag_operation")
    assert ops[0] == {
        "operation": "tag_write",
        "success": True,
        "error": None,
        "data": {"memory": "user", "address": 1, "data": "ABCD1234"},
    }
    assert ops[1]["data"] == {"memory": "user", "address": 1, "data": "ABCD1234"}
    assert ops[2]["data"]["data"] == "0000"
    await sim.erase("user", 1, 2, "epc", "AABBCCDD")
    await sim.read_data("user", 1, 2, "epc", "AABBCCDD")
    assert events_of(sim, "tag_operation")[-1]["data"]["data"] == "00000000"


@pytest.mark.asyncio
async def test_simulator_lock_kill_require_confirmation(sim):
    with pytest.raises(ValueError):
        await sim.lock("epc", "permlock", "epc", "AABB")
    with pytest.raises(ValueError):
        await sim.kill("00000001", "epc", "AABB")
    assert await sim.lock("epc", "password", "epc", "AABB")
    assert await sim.kill("00000001", "epc", "AABB", confirm=True)
    assert [o["operation"] for o in events_of(sim, "tag_operation")] == ["lock", "kill"]


@pytest.mark.asyncio
async def test_simulator_requires_connection(sim):
    sim.is_connected = False
    with pytest.raises(RuntimeError):
        await sim.get_info()


# ------------------------------------------------------------------ manager
class SyncDevice:
    device_type = "rfid"
    is_connected = True
    name = "X"

    def __init__(self):
        self.calls = []

    def get_info(self):
        self.calls.append(("get_info",))

    def set_antenna(self, antenna, active=True, power=22, rssi=-120):
        self.calls.append(("set_antenna", antenna, active, power, rssi))

    def lock(self, **kwargs):
        raise ValueError("bad lock")


class AsyncDevice(SyncDevice):
    name = "A"

    async def get_temperature(self):
        return 40


@pytest.fixture
def manager(tmp_path):
    manager = DeviceManager(devices_path=str(tmp_path))
    manager.sync_device, manager.async_device = SyncDevice(), AsyncDevice()
    manager.devices.extend([manager.sync_device, manager.async_device])
    return manager


@pytest.mark.asyncio
async def test_manager_calls_sync_and_async_devices(manager):
    assert await manager.get_info("X") == (True, None)
    assert manager.sync_device.calls == [("get_info",)]
    assert await manager.get_temperature("A") == (True, 40)


@pytest.mark.asyncio
async def test_manager_drops_none_arguments_so_device_defaults_apply(manager):
    assert (await manager.set_antenna("X", 2))[0]
    assert manager.sync_device.calls[-1] == ("set_antenna", 2, True, 22, -120)
    await manager.set_antenna("X", 3, power=10)
    assert manager.sync_device.calls[-1] == ("set_antenna", 3, True, 10, -120)


@pytest.mark.asyncio
async def test_manager_reports_errors(manager):
    ok, error = await manager.lock("X", "epc", "password", "epc", "AABB")
    assert ok is False and "bad lock" in error
    ok, error = await manager.get_tags("X")
    assert ok is False and "does not support" in error
    assert (await manager.get_info("missing")) == (False, "Device 'missing' not found.")
    manager.sync_device.is_connected = False
    assert (await manager.get_info("X"))[0] is False


@pytest.mark.asyncio
async def test_manager_with_simulator_end_to_end(tmp_path, sim):
    manager = DeviceManager(devices_path=str(tmp_path))
    manager.devices.append(sim)
    ok, info = await manager.get_info("SIM")
    assert ok and info["model"] == "SIMULATOR"
    assert (await manager.set_read_power("SIM", 15))[0] and sim.read_power == 15
    assert (await manager.write_block("SIM", "user", 0, "1234", "epc", "AABB"))[0]
    assert (await manager.kill("SIM", "00000001", "epc", "AABB"))[0] is False
