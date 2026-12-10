import pytest

from smartx_rfid.devices.RFID.X714._main import X714

EPC = "E2801170200000000000AAAA"
TID = "E28011702000000000001234"


@pytest.fixture
def reader():
    device = X714(name="T")
    device.sent = []
    device.write = lambda cmd, verbose=True: device.sent.append(cmd)
    device.events = []
    device.on_event = lambda dev, event, data=None: device.events.append((event, data))
    return device


def events(reader, name):
    return [data for event, data in reader.events if event == name]


# ---------------------------------------------------------------- commands
def test_basic_queries(reader):
    reader.get_state()
    reader.get_info()
    reader.get_serial()
    reader.restart()
    reader.get_tags()
    reader.get_tags(all_fields=True)
    assert reader.sent == ["#get_state", "#get_info", "#get_serial", "#restart", "#get_tags", "#get_tags_all"]


def test_reader_settings_commands_and_validation(reader):
    reader.set_rf_mode(5)
    reader.set_read_tid(False)
    reader.set_q_value(6)
    reader.set_inv_target("B")
    reader.set_scan_time(5)
    reader.set_write_power("auto")
    reader.set_simple_send_format((0, 8))
    assert reader.sent == [
        "#rf_mode:5",
        "#read_tid:off",
        "#q_value:6",
        "#inv_target:b",
        "#scan_time:5",
        "#write_power:auto",
        "#simple_send_format:0;8",
    ]
    for call in (
        lambda: reader.set_q_value(16),
        lambda: reader.set_inv_target("c"),
        lambda: reader.set_scan_time(256),
        lambda: reader.set_read_interval(10),
        lambda: reader.set_write_retry(8),
        lambda: reader.set_session(4),
    ):
        with pytest.raises(ValueError):
            call()


def test_antenna_and_power_update_local_state(reader):
    reader.set_antenna(2, True, 25, -70)
    assert reader.sent[-1] == "#set_ant:2,on,25,70"
    assert reader.ant_dict["2"] == {"active": True, "power": 25, "rssi": -70}
    reader.set_read_power(30)
    assert all(a["power"] == 30 for a in reader.ant_dict.values())
    reader.set_session(2)
    assert reader.session == 2


def test_inventory_mask(reader):
    reader.set_inventory_mask("epc", "e280")
    reader.set_inventory_mask("tid", "e280", 16)
    reader.clear_inventory_mask()
    assert reader.sent == ["#inv_mask:epc;E280", "#inv_mask:tid;16;E280", "#inv_mask:off"]


def test_set_cmd(reader):
    reader.set_cmd("session:1", "read_power:30", "buzzer:on")
    assert reader.sent == ["#set_cmd:session:1|read_power:30|buzzer:on"]
    with pytest.raises(ValueError):
        reader.set_cmd("#session:1")
    with pytest.raises(ValueError):
        reader.set_cmd("restart")


def test_tag_operations(reader):
    reader.read_data("user", 0, 4, "epc", EPC)
    reader.write_block("user", 0, "11223344", "tid", TID)
    reader.erase("user", 0, 2, "epc", EPC)
    reader.lock("user", "password", "epc", EPC)
    reader.kill("12345678", "epc", EPC, confirm=True)
    reader.write_lock(EPC, "00000000", "tid", TID, "ABCD1234")
    reader.write_lock(EPC, "00000000", "tid", TID, "ABCD1234", areas=["epc", "access", "user"])
    reader.change_password(EPC, "ABCD1234", "00000000")
    assert reader.sent == [
        f"#read_data:user;0;4;00000000;epc;{EPC}",
        f"#write_block:user;0;11223344;00000000;tid;{TID}",
        f"#erase:user;0;2;00000000;epc;{EPC}",
        f"#lock:user;password;00000000;epc;{EPC}",
        f"#kill:12345678;epc;{EPC};confirm",
        f"#write_lock:{EPC};00000000;tid;{TID};ABCD1234",
        f"#write_lock:{EPC};00000000;tid;{TID};ABCD1234;epc,access,user",
        f"#change_password:{EPC};ABCD1234;00000000",
    ]


def test_irreversible_operations_require_confirm(reader):
    with pytest.raises(ValueError):
        reader.kill("12345678", "epc", EPC)
    with pytest.raises(ValueError):
        reader.lock("user", "permlock", "epc", EPC)
    reader.lock("user", "permlock", "epc", EPC, confirm=True)
    assert reader.sent == [f"#lock:user;permlock;00000000;epc;{EPC};confirm"]


@pytest.mark.parametrize(
    "call",
    [
        lambda r: r.read_data("flash", 0, 4, "epc", EPC),
        lambda r: r.read_data("user", -1, 4, "epc", EPC),
        lambda r: r.read_data("user", 0, 4, "tid", "E280"),  # TID must have 24 hex chars
        lambda r: r.read_data("user", 0, 4, "epc", "ZZZZ"),
        lambda r: r.write_block("tid", 0, "1122", "epc", EPC),  # TID is not writable
        lambda r: r.write_block("user", 0, "112", "epc", EPC),
        lambda r: r.write_lock(EPC, "00000000", "epc", EPC, "00000000"),
        lambda r: r.write_lock(EPC, "00000000", "epc", EPC, "ABCD1234", areas=["tid"]),
        lambda r: r.change_password("AABB", "ABCD1234"),
    ],
)
def test_tag_operation_validation(reader, call):
    with pytest.raises(ValueError):
        call(reader)
    assert reader.sent == []


def test_text_values_cannot_inject_commands(reader):
    for call in (
        lambda: reader.set_wifi_ssid("net#restart"),
        lambda: reader.set_wifi_password("pw\n#restart"),
        lambda: reader.set_webhook_url("ftp://host"),
        lambda: reader.set_static_ip("999.1.1.1"),
    ):
        with pytest.raises(ValueError):
            call()
    assert reader.sent == []


def test_network_commands(reader):
    reader.set_dhcp(False)
    reader.set_static_ip("192.168.1.50")
    reader.set_gateway_ip("192.168.1.1")
    reader.set_subnet_mask("255.255.255.0")
    reader.set_wifi("net", "secret")
    reader.set_webhook_url("https://example.com/hook")
    reader.set_webhook_interval(1000)
    assert reader.sent == [
        "#dhcp:off",
        "#static_ip:192.168.1.50",
        "#gateway_ip:192.168.1.1",
        "#subnet_mask:255.255.255.0",
        "#wifi_ssid:net",
        "#wifi_password:secret",
        "#webhook_url:https://example.com/hook",
        "#webhook_interval:1000",
    ]


def test_constructor_optional_settings_are_applied_on_config(reader):
    device = X714(name="T", rf_mode=5, q_value=99, read_tid=False, write_power="auto")
    device.sent = []
    device.write = lambda cmd, verbose=True: device.sent.append(cmd)
    device.config_reader = X714.config_reader.__get__(device)
    commands = device.reader_settings_commands()
    # invalid q_value is replaced by the default; the others are kept
    assert "#q_value:99" not in commands and "#q_value:4" in commands
    assert commands[:2] == ["#rf_mode:5", "#read_tid:off"]
    assert "#write_power:auto" in commands
    assert X714(name="T").reader_settings_commands() == [
        "#rf_mode:5",
        "#read_tid:on",
        "#q_value:4",
        "#inv_target:a",
        "#scan_time:0",
        "#write_retry:3",
        "#write_power:auto",
        "#ant_check:off",
        "#read_interval:50",
        "#gpi_stop_delay:0",
        "#buzzer_pwm:off",
        "#set_buzzer_freq:2700",
        "#set_indicator_time:100",
        "#simple_send_format:0;24",
        "#write_prefix:",
    ]
    none = dict.fromkeys(
        (
            "rf_mode read_tid q_value inv_target scan_time write_retry write_power ant_check read_interval "
            "gpi_stop_delay buzzer_pwm buzzer_freq indicator_time simple_send_format write_prefix"
        ).split()
    )
    # None always falls back to the default value (every setting is always sent)
    assert X714(name="T", **none).reader_settings_commands() == X714(name="T").reader_settings_commands()


def test_invalid_settings_fall_back_to_defaults():
    device = X714(name="T", q_value=99, read_tid="maybe", read_power=None, active_ant=None, read_rssi=None)
    commands = device.reader_settings_commands()
    assert "#q_value:4" in commands and "#read_tid:on" in commands
    assert len(commands) == 15
    assert device.ant_dict["1"]["active"] is True
    assert device.ant_dict["1"]["power"] == 22 and device.ant_dict["1"]["rssi"] == -120


# ---------------------------------------------------------------- responses
def test_reader_info_is_accumulated(reader):
    for line in ("#NAME:SMTX-1", "#BT_MAC:AA:BB", "#VERSION:1.2.3", "#POWER:22"):
        reader.on_receive(line)
    info = events(reader, "reader_info")[-1]
    assert info["name"] == "SMTX-1"
    assert info["version"] == "1.2.3"
    assert info["power"] == "22"
    assert reader.serial_number == "SMTX-1"


def test_setting_events(reader):
    reader.on_receive("#SESSION:2\n#READ_TID:off\n#RF_MODES:1,5,7")
    assert events(reader, "setting") == [
        {"name": "session", "value": 2},
        {"name": "read_tid", "value": False},
        {"name": "rf_modes", "value": [1, 5, 7]},
    ]


def test_wifi_password_is_masked(reader):
    reader.on_receive("#WIFI_PASSWORD:secret")
    assert events(reader, "receive") == ["#WIFI_PASSWORD:***"]


def test_tag_operation_events(reader):
    reader.on_receive("#READ_DATA:OK:user;0;11223344")
    reader.on_receive("#TAG_WRITE:OK")
    reader.on_receive("#LOCK:ERROR")
    reader.on_receive("#WRITE_LOCK:ERROR:step=2/3")
    ops = events(reader, "tag_operation")
    assert ops[0] == {
        "operation": "read_data",
        "success": True,
        "error": None,
        "data": {"memory": "user", "address": 0, "data": "11223344"},
    }
    assert ops[1]["operation"] == "tag_write" and ops[1]["success"] is True
    assert ops[2]["success"] is False and ops[2]["error"] is None
    assert ops[3]["error"] == "step=2/3"


def test_tag_info_and_reader_error(reader):
    reader.on_receive(f"#TAG_INFO:op=write_block;target=tid;tid={TID};mem=user")
    reader.on_receive("#READER_ERROR:write_block:0x400:FAIL:0x04:MEMORY_LOCKED")
    assert events(reader, "tag_info")[0]["op"] == "write_block"
    err = events(reader, "reader_error")[0]
    assert err["command"] == "write_block" and err["tag_error"] == "MEMORY_LOCKED"


def test_tags_list(reader):
    reader.on_receive("#tags:@E2801170@E2801171")
    reader.on_receive(f"#tags:@{EPC}|{TID}|1|70")
    plain, full = events(reader, "tags_list")
    assert plain == ["e2801170", "e2801171"]
    assert full[0]["epc"] == EPC.lower() and full[0]["ant"] == 1 and full[0]["rssi"] == -70


def test_misc_events(reader):
    reader.on_receive("#IN_2:ON")
    reader.on_receive("#TEMPERATURA:41.5")
    reader.on_receive("#RETURN_LOSS:1:12.5")
    reader.on_receive("#CFG:session=1")
    reader.on_receive("#CFG:END")
    assert events(reader, "gpi") == [{"pin": 2, "state": True}]
    assert events(reader, "temperature") == [41.5]
    assert events(reader, "return_loss") == [{"antenna": 1, "value": 12.5}]
    assert events(reader, "config") == [{"session": "1"}]


def test_unknown_message_still_emits_receive(reader):
    reader.on_receive("#SOMETHING_NEW:42")
    assert events(reader, "receive") == ["#SOMETHING_NEW:42"]
