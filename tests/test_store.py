from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, inspect

from traceveil.store import TraceStore


@dataclass
class TraceBuffer:
    request_id: str
    events: list[dict]
    truncated: bool = False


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


def raw_values(database_url: str, query: str):
    engine = create_engine(database_url)

    try:
        with engine.connect() as connection:
            result = connection.exec_driver_sql(query)
            return result.fetchall()
    finally:
        engine.dispose()


def test_ensure_initialized_creates_engine_and_tables(trace_store: TraceStore):

    trace_store._ensure_initialized()

    assert trace_store.engine is not None

    # Double-check for concurrent requests: Calling again should be a no-op.
    first_engine = trace_store.engine

    trace_store._ensure_initialized()

    assert trace_store.engine is first_engine

    tables = inspect(trace_store.engine).get_table_names()

    assert "requests" in tables
    assert "events" in tables


def test_ensure_initialized_is_thread_safe(
    uninitialized_trace_store: TraceStore,
):
    trace_store = uninitialized_trace_store

    errors = []
    engines = []
    barrier = threading.Barrier(10)

    def initialize():
        try:
            barrier.wait()  # threads wait for each other until 10 threads have reached the same point.
            trace_store._ensure_initialized()
            engines.append(trace_store.engine)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=initialize) for _ in range(10)]

    for thread in threads:
        thread.start()

    for thread in threads:
        thread.join()

    assert errors == []
    assert trace_store.engine is not None

    # Every thread should observe the same engine instance.
    assert all(engine is trace_store.engine for engine in engines)


def test_ensure_initialized_creates_engine_only_once(
    uninitialized_trace_store: TraceStore,
):
    trace_store = uninitialized_trace_store

    engines = []
    barrier = threading.Barrier(10)

    # temporarily replaces the create_engine name inside traceveil.store with the mock.
    with patch("traceveil.store.create_engine", wraps=create_engine) as mock_create:

        def initialize():
            barrier.wait()
            trace_store._ensure_initialized()
            engines.append(trace_store.engine)

        threads = [threading.Thread(target=initialize) for _ in range(10)]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

    assert mock_create.call_count == 1
    assert trace_store.engine is not None
    assert all(engine is trace_store.engine for engine in engines)


def test_save_lazily_initializes_engine(trace_store: TraceStore):

    buffer = TraceBuffer(
        request_id="req-1",
        events=[],
        truncated=True,
    )

    trace_store.save(make_meta("req-1", exception="ValueError: bad input"), buffer)

    assert trace_store.engine is not None


def test_get_request_lazily_initializes_engine(trace_store: TraceStore):

    assert trace_store.get_request("missing") is None

    assert trace_store.engine is not None


def test_get_requests_lazily_initializes_engine(trace_store: TraceStore):

    assert trace_store.get_requests() == (
        [],
        0,
    )

    assert trace_store.engine is not None


def test_get_events_lazily_initializes_engine(trace_store: TraceStore):

    assert trace_store.get_events("non-existent-request") == []

    assert trace_store.engine is not None


def test_delete_trace_lazily_initializes_engine(trace_store: TraceStore):

    assert trace_store.delete_trace("non-existent-request") is False

    assert trace_store.engine is not None


def test_delete_all_lazily_initializes_engine(trace_store: TraceStore):

    assert trace_store.delete_all() == 0

    assert trace_store.engine is not None


def test_save_lazily_initializes_engine_and_persists_request_and_events_with_decrypted_getters(
    trace_store: TraceStore,
):

    buffer = TraceBuffer(
        request_id="req-1",
        events=[
            make_event(2, {"message": "second"}),
            make_event(1, {"message": "first"}),
        ],
        truncated=True,
    )

    trace_store.save(make_meta("req-1", exception="ValueError: bad input"), buffer)

    requests, total = trace_store.get_requests()

    assert total == 1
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

    events = trace_store.get_events("req-1")
    assert [event.seq for event in events] == [1, 2]
    assert [json.loads(event.data)["message"] for event in events] == [
        "first",
        "second",
    ]


def test_save_encrypts_sensitive_columns_at_rest(
    trace_store: TraceStore, postgres_url: str
):
    buffer = TraceBuffer(
        request_id="req-1",
        events=[make_event(1, {"payload": "plain-event-data"})],
    )

    trace_store.save(
        make_meta("req-1", exception="plain-exception"),
        buffer,
    )

    [(raw_query_string, raw_exception)] = raw_values(
        postgres_url,
        "select query_string, exception from requests where id = 'req-1'",
    )
    [(raw_event_data,)] = raw_values(
        postgres_url,
        "select data from events where request_id = 'req-1'",
    )

    assert "secret-token" not in raw_query_string
    assert "plain-exception" not in raw_exception
    assert "plain-event-data" not in raw_event_data
    assert raw_query_string.startswith("gAAAA")
    assert raw_exception.startswith("gAAAA")
    assert raw_event_data.startswith("gAAAA")


def test_get_request_returns_none_for_missing_request(trace_store: TraceStore):

    assert trace_store.get_request("missing") is None


def test_get_request_returns_matching_request(trace_store: TraceStore):

    trace_store.save(make_meta("req-1"), TraceBuffer(request_id="req-1", events=[]))

    request = trace_store.get_request("req-1")

    assert request is not None
    assert request.id == "req-1"
    assert request.path == "/items"
    assert request.method == "GET"


def test_get_requests_filters_by_id_method_and_path(trace_store: TraceStore):

    trace_store.save(
        make_meta("user-request", path="/users", started_at="2026-08-27T10:00:00"),
        TraceBuffer(request_id="user-request", events=[]),
    )
    trace_store.save(
        make_meta("admin-request", path="/admin", started_at="2026-08-27T10:00:01"),
        TraceBuffer(request_id="admin-request", events=[]),
    )

    user_reqs, user_total = trace_store.get_requests(q="user")
    assert [request.id for request in user_reqs] == ["user-request"]
    assert user_total == 1

    admin_reqs, admin_total = trace_store.get_requests(q="/admin")
    assert [request.id for request in admin_reqs] == ["admin-request"]
    assert admin_total == 1

    get_reqs, get_total = trace_store.get_requests(q="GET")
    assert [request.id for request in get_reqs] == [
        "admin-request",
        "user-request",
    ]
    assert get_total == 2


def test_get_requests_applies_limit_after_filtering(trace_store: TraceStore):

    for request_id, started_at in [
        ("user-old", "2026-08-27T08:00:00"),
        ("admin", "2026-08-27T09:00:00"),
        ("user-new", "2026-08-27T10:00:00"),
    ]:
        trace_store.save(
            make_meta(
                request_id,
                path="/users" if request_id.startswith("user") else "/admin",
                started_at=started_at,
            ),
            TraceBuffer(request_id=request_id, events=[]),
        )

    requests, total = trace_store.get_requests(per_page=1, q="user")

    assert [request.id for request in requests] == ["user-new"]
    assert total == 2


def test_get_events_returns_only_matching_request_events_in_sequence_order(
    trace_store: TraceStore,
):
    trace_store.save(
        make_meta("req-1"),
        TraceBuffer(request_id="req-1", events=[make_event(3), make_event(1)]),
    )
    trace_store.save(
        make_meta("req-2"),
        TraceBuffer(request_id="req-2", events=[make_event(2)]),
    )

    events = trace_store.get_events("req-1")

    assert [event.request_id for event in events] == ["req-1", "req-1"]
    assert [event.seq for event in events] == [1, 3]


def test_delete_trace_removes_one_request_and_its_events(trace_store: TraceStore):

    trace_store.save(
        make_meta("req-1"),
        TraceBuffer(request_id="req-1", events=[make_event(1), make_event(2)]),
    )
    trace_store.save(
        make_meta("req-2"),
        TraceBuffer(request_id="req-2", events=[make_event(1)]),
    )

    assert trace_store.delete_trace("req-1") is True
    assert trace_store.delete_trace("missing") is False

    requests, total = trace_store.get_requests()

    assert total == 1
    assert [request.id for request in requests] == ["req-2"]

    assert trace_store.get_events("req-1") == []
    assert [event.seq for event in trace_store.get_events("req-2")] == [1]


def test_delete_all_removes_requests_and_events_and_returns_request_count(
    trace_store: TraceStore, postgres_url: str
):

    trace_store.save(
        make_meta("req-1"),
        TraceBuffer(request_id="req-1", events=[make_event(1), make_event(2)]),
    )
    trace_store.save(
        make_meta("req-2"),
        TraceBuffer(request_id="req-2", events=[make_event(1)]),
    )

    assert trace_store.delete_all() == 2
    requests, total = trace_store.get_requests()
    assert requests == []
    assert total == 0

    assert raw_values(postgres_url, "select * from events") == []


def test_init_requires_valid_encryption_key(postgres_url: str):
    with pytest.raises(ValueError, match="Invalid trace_encryption_key"):
        TraceStore(
            trace_encryption_key="not-a-fernet-key",
            database_url=postgres_url,
        )
