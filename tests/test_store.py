from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, inspect

from traceveil.store import TraceStore

FERNET_KEY = Fernet.generate_key().decode()


@dataclass
class TraceBuffer:
    request_id: str
    events: list[dict]
    truncated: bool = False


def construct_store(tmp_path: Path) -> TraceStore:
    """
    Create a fresh TraceStore and verify lazy database initialization.

    The helper verifies that neither the database file
    nor the SQLAlchemy engine is created during construction.
    """
    db_path = tmp_path / "traces.db"

    store = TraceStore(
        trace_encryption_key=FERNET_KEY,
        sqlite_db_path=str(db_path),
    )

    assert store.engine is None
    assert not db_path.exists()

    return store


def make_meta(
    request_id: str,
    *,
    path: str = "/items",
    started_at: str = "2026-08-27T10:00:00",
    query_string: str = "token=secret-token",
    remote_addr: str | None = "127.0.0.1",
    duration_ms: float = 12.5,
    status_code: int | None = 200,
    exception: str | None = None,
) -> dict:
    return {
        "id": request_id,
        "method": "GET",
        "path": path,
        "query_string": query_string,
        "remote_addr": remote_addr,
        "started_at": started_at,
        "duration_ms": duration_ms,
        "status_code": status_code,
        "exception": exception,
    }


def make_event(seq: int, data: dict | None = None) -> dict:
    return {
        "seq": seq,
        "type": "line",
        "func": "handler",
        "file": "app.py",
        "line": 42 + seq,
        "ts_ms": 1.25 + seq,
        "data": data or {"value": seq},
    }


def raw_values(db_path: Path, statement: str) -> list[tuple]:
    with sqlite3.connect(db_path) as connection:
        return list(connection.execute(statement))


def test_ensure_initialized_creates_engine_and_tables(tmp_path: Path):
    store = construct_store(tmp_path)

    store._ensure_initialized()

    assert store.engine is not None

    # Double-check for concurrent requests: Calling again should be a no-op.
    first_engine = store.engine

    store._ensure_initialized()

    assert store.engine is first_engine

    tables = inspect(store.engine).get_table_names()

    assert "requests" in tables
    assert "events" in tables


def test_ensure_initialized_is_thread_safe(tmp_path: Path):
    store = construct_store(tmp_path)

    errors = []
    engines = []
    barrier = threading.Barrier(10)

    def initialize():
        try:
            barrier.wait()  # threads wait for each other until 10 threads have reached the same point.
            store._ensure_initialized()
            engines.append(store.engine)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=initialize) for _ in range(10)]

    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join()

    assert errors == []
    assert store.engine is not None

    # Every thread should observe the same engine instance.
    assert all(engine is store.engine for engine in engines)


def test_ensure_initialized_creates_engine_only_once(tmp_path: Path):
    store = construct_store(tmp_path)

    engines = []
    barrier = threading.Barrier(10)

    # temporarily replaces the create_engine name inside traceveil.store with the mock.
    with patch("traceveil.store.create_engine", wraps=create_engine) as mock_create:

        def initialize():
            barrier.wait()
            store._ensure_initialized()
            engines.append(store.engine)

        threads = [threading.Thread(target=initialize) for _ in range(10)]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

    assert mock_create.call_count == 1
    assert store.engine is not None
    assert all(engine is store.engine for engine in engines)


def test_save_lazily_initializes_engine(tmp_path: Path):

    store = construct_store(tmp_path)
    buffer = TraceBuffer(
        request_id="req-1",
        events=[],
        truncated=True,
    )

    store.save(make_meta("req-1", exception="ValueError: bad input"), buffer)

    assert store.engine is not None


def test_get_requests_lazily_initializes_engine(tmp_path: Path):
    store = construct_store(tmp_path)

    assert store.get_requests() == []

    assert store.engine is not None


def test_get_events_lazily_initializes_engine(tmp_path: Path):
    store = construct_store(tmp_path)

    assert store.get_events("non-existent-request") == []

    assert store.engine is not None


def test_delete_trace_lazily_initializes_engine(tmp_path: Path):
    store = construct_store(tmp_path)

    assert store.delete_trace("non-existent-request") is False

    assert store.engine is not None


def test_delete_all_lazily_initializes_engine(tmp_path: Path):
    store = construct_store(tmp_path)

    assert store.delete_all() == 0

    assert store.engine is not None


def test_save_lazily_initializes_engine_and_persists_request_and_events_with_decrypted_getters(
    tmp_path: Path,
):

    store = construct_store(tmp_path)
    buffer = TraceBuffer(
        request_id="req-1",
        events=[
            make_event(2, {"message": "second"}),
            make_event(1, {"message": "first"}),
        ],
        truncated=True,
    )

    store.save(
        make_meta("req-1", exception="ValueError: bad input"),
        buffer,
    )

    requests = store.get_requests()

    assert len(requests) == 1

    request = requests[0]
    assert request.id == "req-1"
    assert request.method == "GET"
    assert request.path == "/items"
    assert request.query_string == "token=secret-token"
    assert request.remote_addr == "127.0.0.1"
    assert request.started_at.isoformat() == "2026-08-27T10:00:00"
    assert request.duration_ms == 12.5
    assert request.status_code == 200
    assert request.exception == "ValueError: bad input"
    assert request.event_count == 2
    assert request.truncated is True

    events = store.get_events("req-1")
    assert [event.seq for event in events] == [1, 2]
    assert [json.loads(event.data)["message"] for event in events] == [
        "first",
        "second",
    ]


def test_save_encrypts_sensitive_columns_at_rest(tmp_path: Path):
    store = construct_store(tmp_path)
    buffer = TraceBuffer(
        request_id="req-1",
        events=[make_event(1, {"payload": "plain-event-data"})],
    )

    store.save(
        make_meta("req-1", exception="plain-exception"),
        buffer,
    )

    db_path = tmp_path / "traces.db"
    [(raw_query_string, raw_exception)] = raw_values(
        db_path,
        "select query_string, exception from requests where id = 'req-1'",
    )
    [(raw_event_data,)] = raw_values(
        db_path,
        "select data from events where request_id = 'req-1'",
    )

    assert "secret-token" not in raw_query_string
    assert "plain-exception" not in raw_exception
    assert "plain-event-data" not in raw_event_data
    assert raw_query_string.startswith("gAAAA")
    assert raw_exception.startswith("gAAAA")
    assert raw_event_data.startswith("gAAAA")


# def test_save_skips_ignored_paths(tmp_path: Path):
#     store = make_store(tmp_path, ignore_paths=["/health"])

#     store.save(
#         make_meta("req-1", path="/health"),
#         TraceBuffer(request_id="req-1", events=[make_event(1)]),
#     )

#     assert store.get_requests() == []
#     assert store.get_events("req-1") == []


def test_get_requests_orders_by_started_at_desc_and_limits_results(tmp_path: Path):
    store = construct_store(tmp_path)

    for request_id, started_at in [
        ("oldest", "2026-08-27T08:00:00"),
        ("newest", "2026-08-27T10:00:00"),
        ("middle", "2026-08-27T09:00:00"),
    ]:
        store.save(
            make_meta(request_id, started_at=started_at),
            TraceBuffer(request_id=request_id, events=[]),
        )

    assert [request.id for request in store.get_requests(limit=2)] == [
        "newest",
        "middle",
    ]


def test_get_events_returns_only_matching_request_events_in_sequence_order(
    tmp_path: Path,
):
    store = construct_store(tmp_path)

    store.save(
        make_meta("req-1"),
        TraceBuffer(request_id="req-1", events=[make_event(3), make_event(1)]),
    )
    store.save(
        make_meta("req-2"),
        TraceBuffer(request_id="req-2", events=[make_event(2)]),
    )

    events = store.get_events("req-1")

    assert [event.request_id for event in events] == ["req-1", "req-1"]
    assert [event.seq for event in events] == [1, 3]


def test_delete_trace_removes_one_request_and_its_events(tmp_path: Path):
    store = construct_store(tmp_path)

    store.save(
        make_meta("req-1"),
        TraceBuffer(request_id="req-1", events=[make_event(1), make_event(2)]),
    )
    store.save(
        make_meta("req-2"),
        TraceBuffer(request_id="req-2", events=[make_event(1)]),
    )

    assert store.delete_trace("req-1") is True
    assert store.delete_trace("missing") is False

    assert [request.id for request in store.get_requests()] == ["req-2"]
    assert store.get_events("req-1") == []
    assert [event.seq for event in store.get_events("req-2")] == [1]


def test_delete_all_removes_requests_and_events_and_returns_request_count(
    tmp_path: Path,
):
    store = construct_store(tmp_path)

    store.save(
        make_meta("req-1"),
        TraceBuffer(request_id="req-1", events=[make_event(1), make_event(2)]),
    )
    store.save(
        make_meta("req-2"),
        TraceBuffer(request_id="req-2", events=[make_event(1)]),
    )

    assert store.delete_all() == 2

    assert store.get_requests() == []
    assert raw_values(tmp_path / "traces.db", "select * from events") == []


def test_init_requires_valid_encryption_key(tmp_path: Path):
    with pytest.raises(ValueError, match="Invalid trace_encryption_key"):
        TraceStore(
            trace_encryption_key="not-a-fernet-key",
            sqlite_db_path=str(tmp_path / "traces.db"),
        )
