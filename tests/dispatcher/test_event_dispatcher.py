import asyncio
import json
import threading
import time

import pytest

from smartx_rfid.dispatcher.main import EventDispatcher, HttpDispatcher, SqlDispatcher


def _write_dispatch(path, content):
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")


def test_packaged_examples_are_listed_and_readable(tmp_path):
    from smartx_rfid.dispatcher.main import EXAMPLES_PATH

    dispatcher = EventDispatcher(dispatches_path=str(tmp_path / "dispatches"))
    names = dispatcher.get_example_names()

    assert names == sorted(p.stem for p in EXAMPLES_PATH.glob("*.json"))
    assert {"base_post", "base_sql", "tag_firebird"} <= set(names)
    for name in names:
        content = dispatcher.get_example_content(name)
        assert isinstance(content, dict), name
        assert "dispatch_type" in content, name


@pytest.mark.parametrize("name", ["missing", "", "../base_post", "sub/base_post"])
def test_packaged_example_content_missing_or_invalid_name(tmp_path, name):
    dispatcher = EventDispatcher(dispatches_path=str(tmp_path / "dispatches"))
    assert dispatcher.get_example_content(name) is None


def test_shutdown_callback_is_noop_when_dispatcher_is_not_running(tmp_path, monkeypatch):
    dispatcher = EventDispatcher(dispatches_path=str(tmp_path / "dispatches"))

    def fail_if_logged(*args, **kwargs):
        raise AssertionError("shutdown callback must not log for a stopped dispatcher")

    monkeypatch.setattr("smartx_rfid.dispatcher.main.logger.info", fail_if_logged)

    dispatcher._sync_shutdown("atexit")


@pytest.mark.asyncio
async def test_sqlite_sql_dispatch_still_uses_async_engine(tmp_path):
    import sqlite3

    from sqlalchemy.ext.asyncio import AsyncEngine

    db_path = tmp_path / "events.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE events (epc TEXT)")
    conn.commit()
    conn.close()

    sql = SqlDispatcher()
    connection_string = f"sqlite+aiosqlite:///{db_path}"
    await sql._execute_many(connection_string, "INSERT INTO events (epc) VALUES (:epc)", [{"epc": "E1"}, {"epc": "E2"}])

    assert isinstance(sql._engines[connection_string], AsyncEngine)
    await sql.dispose_all()

    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone() == (2,)
    conn.close()


@pytest.mark.parametrize("driver", ["firebird", "fdb"])
def test_firebird_dialects_are_available(driver):
    from sqlalchemy.engine import make_url

    dialect = make_url(f"firebird+{driver}://SYSDBA:password@localhost:3050///db.fdb").get_dialect()

    assert dialect.__name__ == f"FBDialect_{driver}"


@pytest.mark.asyncio
@pytest.mark.parametrize("driver", ["firebird", "fdb"])
async def test_firebird_sql_dispatch_uses_sync_engine_in_worker_thread(monkeypatch, driver):
    loop_thread = threading.get_ident()
    executed = {}

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return False

        def execute(self, statement, params_list):
            executed["statement"] = str(statement)
            executed["params_list"] = params_list
            executed["thread_id"] = threading.get_ident()

        def commit(self):
            executed["committed"] = True

    class FakeEngine:
        def connect(self):
            return FakeConnection()

        def dispose(self):
            return None

    engine = FakeEngine()
    created = {}

    def fake_create_engine(connection_string, **kwargs):
        created["connection_string"] = connection_string
        created["kwargs"] = kwargs
        return engine

    monkeypatch.setattr("smartx_rfid.dispatcher.sql_dispatcher.create_engine", fake_create_engine)
    sql = SqlDispatcher()
    connection_string = f"firebird+{driver}://SYSDBA:password@localhost:3050///db.fdb"

    assert sql._create_engine(connection_string) is engine
    await sql._execute_many(connection_string, "INSERT INTO events (epc) VALUES (:epc)", [{"epc": "E1"}])
    await sql.dispose_all()

    assert created["connection_string"] == connection_string
    assert created["kwargs"]["pool_pre_ping"] is True
    assert executed["thread_id"] != loop_thread
    assert executed["statement"] == "INSERT INTO events (epc) VALUES (:epc)"
    assert executed["params_list"] == [{"epc": "E1"}]
    assert executed["committed"] is True


class _DummyClient:
    async def aclose(self):
        return None


@pytest.mark.asyncio
async def test_post_dispatch_uses_placeholders_and_respects_flush_interval(tmp_path, monkeypatch):
    dispatches_dir = tmp_path / "dispatches"
    dispatches_dir.mkdir()

    _write_dispatch(
        dispatches_dir / "post_tag.json",
        {
            "dispatch_type": "post",
            "on_event": "tag",
            "url": "http://localhost:5001",
            "allow_batches": True,
            "batch_size": 100,
            "flush_interval_seconds": 0.30,
            "retry_attempts": 2,
            "retry_backoff_seconds": 0.05,
            "headers": {"Content-Type": "application/json"},
            "body": {
                "device": "{name}",
                "device_serial_number": "{device[serial_number]}",
                "event": "{event_type}",
                "epc": "{data[epc]}",
                "rssi": "{data[rssi]}",
            },
        },
    )

    http = HttpDispatcher(batch_size=1000, flush_interval_seconds=0.05, sender_workers=1)
    sql = SqlDispatcher(batch_size=1000, flush_interval_seconds=0.05)
    dispatcher = EventDispatcher(dispatches_path=str(dispatches_dir), http=http, sql=sql)
    http._client = _DummyClient()

    sent = asyncio.Event()
    captured = {}

    async def fake_post_once(url, headers, payload, log_ctx):
        captured["called_at"] = time.monotonic()
        captured["url"] = url
        captured["headers"] = headers
        captured["payload"] = payload
        captured["log_ctx"] = log_ctx
        sent.set()

    monkeypatch.setattr(http, "_post_once", fake_post_once)

    await dispatcher.start()
    try:
        start = time.monotonic()
        device = {"name": "XPAD", "serial_number": "SN-XPAD"}
        await dispatcher.add_async(device, "tag", {"epc": "E1", "rssi": -55})
        await dispatcher.add_async(device, "tag", {"epc": "E2", "rssi": -57})
        await dispatcher.add_async(device, "tag", {"epc": "E3", "rssi": -58})

        await asyncio.wait_for(sent.wait(), timeout=2.0)

        elapsed = captured["called_at"] - start
        assert elapsed >= 0.25
        assert captured["url"] == "http://localhost:5001"
        assert isinstance(captured["payload"], list)
        assert len(captured["payload"]) == 3
        assert captured["payload"][0]["device"] == "XPAD"
        assert captured["payload"][0]["device_serial_number"] == "SN-XPAD"
        assert captured["payload"][0]["event"] == "tag"
        assert captured["payload"][0]["epc"] == "E1"
        assert captured["payload"][0]["rssi"] == -55
    finally:
        await dispatcher.stop()


@pytest.mark.asyncio
async def test_sql_dispatch_uses_placeholders_and_respects_flush_interval(tmp_path, monkeypatch):
    dispatches_dir = tmp_path / "dispatches"
    dispatches_dir.mkdir()

    db_path = tmp_path / "events.db"
    _write_dispatch(
        dispatches_dir / "sql_tag.json",
        {
            "dispatch_type": "sql",
            "on_event": "tag",
            "allow_batches": True,
            "batch_size": 100,
            "connection_string": f"sqlite+aiosqlite:///{db_path}",
            "query": "INSERT INTO events (device, epc, rssi) VALUES (:device, :epc, :rssi)",
            "flush_interval_seconds": 0.30,
            "retry_attempts": 2,
            "retry_backoff_seconds": 0.05,
            "params": {
                "device": "{name}",
                "epc": "{data[epc]}",
                "rssi": "{data[rssi]}",
            },
        },
    )

    http = HttpDispatcher(batch_size=1000, flush_interval_seconds=0.05, sender_workers=1)
    sql = SqlDispatcher(batch_size=1000, flush_interval_seconds=0.05)
    dispatcher = EventDispatcher(dispatches_path=str(dispatches_dir), http=http, sql=sql)
    http._client = _DummyClient()

    executed = asyncio.Event()
    captured = {}

    async def fake_execute_many(connection_string, query, params_list):
        captured["called_at"] = time.monotonic()
        captured["connection_string"] = connection_string
        captured["query"] = query
        captured["params_list"] = params_list
        executed.set()

    monkeypatch.setattr(sql, "_execute_many", fake_execute_many)

    await dispatcher.start()
    try:
        start = time.monotonic()
        await dispatcher.add_async("XPAD", "tag", {"epc": "E1", "rssi": -55})
        await dispatcher.add_async("XPAD", "tag", {"epc": "E2", "rssi": -60})

        await asyncio.wait_for(executed.wait(), timeout=2.0)

        elapsed = captured["called_at"] - start
        assert elapsed >= 0.25
        assert captured["query"].startswith("INSERT INTO events")
        assert captured["connection_string"].startswith("sqlite+aiosqlite:///")
        assert len(captured["params_list"]) == 2
        assert captured["params_list"][0]["device"] == "XPAD"
        assert captured["params_list"][0]["epc"] == "E1"
        assert captured["params_list"][0]["rssi"] == -55
    finally:
        await dispatcher.stop()


@pytest.mark.asyncio
async def test_post_dispatch_uses_batch_size_from_json(tmp_path, monkeypatch):
    dispatches_dir = tmp_path / "dispatches"
    dispatches_dir.mkdir()

    _write_dispatch(
        dispatches_dir / "post_batch_size.json",
        {
            "dispatch_type": "post",
            "on_event": "tag",
            "url": "http://localhost:5001",
            "allow_batches": True,
            "batch_size": 2,
            "flush_interval_seconds": 5.0,
            "body": {
                "epc": "{data[epc]}",
            },
        },
    )

    http = HttpDispatcher(batch_size=1000, flush_interval_seconds=0.05, sender_workers=1)
    sql = SqlDispatcher(batch_size=1000, flush_interval_seconds=0.05)
    dispatcher = EventDispatcher(dispatches_path=str(dispatches_dir), http=http, sql=sql)
    http._client = _DummyClient()

    sent = asyncio.Event()
    payloads = []

    async def fake_post_once(url, headers, payload, log_ctx):
        payloads.append(payload)
        sent.set()

    monkeypatch.setattr(http, "_post_once", fake_post_once)

    await dispatcher.start()
    try:
        await dispatcher.add_async("XPAD", "tag", {"epc": "E1"})
        await dispatcher.add_async("XPAD", "tag", {"epc": "E2"})

        await asyncio.wait_for(sent.wait(), timeout=2.0)

        assert len(payloads) == 1
        assert isinstance(payloads[0], list)
        assert len(payloads[0]) == 2
        assert payloads[0][0]["epc"] == "E1"
        assert payloads[0][1]["epc"] == "E2"
    finally:
        await dispatcher.stop()


@pytest.mark.asyncio
async def test_sql_dispatch_can_disable_batches_with_json_allow_batches(tmp_path, monkeypatch):
    dispatches_dir = tmp_path / "dispatches"
    dispatches_dir.mkdir()

    db_path = tmp_path / "events.db"
    _write_dispatch(
        dispatches_dir / "sql_allow_false.json",
        {
            "dispatch_type": "sql",
            "on_event": "tag",
            "allow_batches": False,
            "batch_size": 100,
            "connection_string": f"sqlite+aiosqlite:///{db_path}",
            "query": "INSERT INTO events (device, epc) VALUES (:device, :epc)",
            "flush_interval_seconds": 5.0,
            "params": {
                "device": "{name}",
                "epc": "{data[epc]}",
            },
        },
    )

    http = HttpDispatcher(batch_size=1000, flush_interval_seconds=0.05, sender_workers=1)
    sql = SqlDispatcher(batch_size=1000, flush_interval_seconds=0.05)
    dispatcher = EventDispatcher(dispatches_path=str(dispatches_dir), http=http, sql=sql)
    http._client = _DummyClient()

    executed = asyncio.Event()
    batches = []

    async def fake_execute_many(connection_string, query, params_list):
        batches.append(params_list)
        if len(batches) >= 2:
            executed.set()

    monkeypatch.setattr(sql, "_execute_many", fake_execute_many)

    await dispatcher.start()
    try:
        await dispatcher.add_async("XPAD", "tag", {"epc": "E1"})
        await dispatcher.add_async("XPAD", "tag", {"epc": "E2"})

        await asyncio.wait_for(executed.wait(), timeout=2.0)

        assert len(batches) == 2
        assert len(batches[0]) == 1
        assert len(batches[1]) == 1
        assert batches[0][0]["epc"] == "E1"
        assert batches[1][0]["epc"] == "E2"
    finally:
        await dispatcher.stop()
