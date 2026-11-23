from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from traceveil.context import current_buffer
from traceveil.fastapi import FastAPITraceveil
from traceveil.fastapi.main import IgnoredPath
from traceveil.fastapi.traces_api import (
    DeleteAllTracesResponse,
    DeleteTraceResponse,
    TraceDetailResponse,
    TraceEventData,
    TraceResponse,
)
from traceveil.store import TraceStore

FERNET_KEY = Fernet.generate_key().decode()  # type: ignore

TRACE_ROOTS = (str(Path(__file__)),)


def create_traceveil(store: TraceStore, **kwargs) -> FastAPITraceveil:
    """Build a FastAPITraceveil with the test trace roots."""
    kwargs.setdefault("trace_roots", TRACE_ROOTS)
    return FastAPITraceveil(store, **kwargs)


def save_trace(
    store: TraceStore,
    request_id: str,
    *,
    path: str,
    method: str = "GET",
    started_at: str = "2026-08-27T10:00:00",
):
    class Buffer:
        def __init__(self, request_id: str):
            self.request_id = request_id
            self.events = [
                {
                    "seq": 2,
                    "type": "line",
                    "func": "handler",
                    "file": "app.py",
                    "line": 12,
                    "ts_ms": 2.0,
                    "data": {"message": "second"},
                },
                {
                    "seq": 1,
                    "type": "line",
                    "func": "handler",
                    "file": "app.py",
                    "line": 11,
                    "ts_ms": 1.0,
                    "data": {"message": "first"},
                },
            ]
            self.truncated = False

    store.save(
        {
            "id": request_id,
            "method": method,
            "path": path,
            "query_string": "token=secret",
            "remote_addr": "127.0.0.1",
            "started_at": started_at,
            "duration_ms": 12.5,
            "status_code": 200,
            "exception": None,
        },
        Buffer(request_id),
    )


# --------------------------------------------------------------------------
# Response models
# --------------------------------------------------------------------------
def test_trace_event_data_accepts_valid_payload():
    payload = {
        "seq": 1,
        "type": "log",
        "func": "fetch_user",
        "file": "auth.py",
        "line": 42,
        "ts_ms": 1718210400.123,
        "data": '{"user_id": 10}',
    }

    event = TraceEventData(**payload)

    assert event.seq == 1
    assert event.line == 42
    assert event.ts_ms == 1718210400.123


def test_trace_event_data_rejects_invalid_types():
    with pytest.raises(ValidationError) as exc_info:
        TraceEventData(
            seq="not-an-int",  # Invalid type (non-coercible string)
            type="log",
            func="fetch",
            file="main.py",
            line=12,
            ts_ms="not-a-float",  # Invalid type
            data="{}",
        )

    errors = exc_info.value.errors()
    assert len(errors) == 2  # Error on seq and ts_ms


@pytest.mark.parametrize(
    "remote_addr,status_code,exception",
    [
        ("127.0.0.1", 200, None),
        (None, None, "ValueError: Missing field"),  # Tests Optional / Union types
    ],
)
def test_trace_response_accepts_valid_and_optional_fields(
    remote_addr, status_code, exception
):
    payload = {
        "id": "req_abc123",
        "method": "POST",
        "path": "/api/v1/users",
        "query_string": "include_details=true",
        "remote_addr": remote_addr,
        "started_at": "2026-09-10T23:15:00Z",  # Pydantic coerces strings to datetime
        "duration_ms": 14.5,
        "status_code": status_code,
        "exception": exception,
        "event_count": 2,
        "truncated": False,
    }
    response = TraceResponse(**payload)

    assert isinstance(response.started_at, datetime)
    assert response.remote_addr == remote_addr
    assert response.status_code == status_code
    assert response.exception == exception


def test_trace_response_rejects_missing_required_fields():
    # 'id' and 'started_at' are omitted here
    incomplete_payload = {
        "method": "GET",
        "path": "/index",
        "query_string": "",
        "remote_addr": None,
        "duration_ms": 5.0,
        "status_code": 200,
        "exception": None,
        "event_count": 0,
        "truncated": False,
    }
    with pytest.raises(ValidationError) as exc_info:
        TraceResponse(**incomplete_payload)

    errors = [err["loc"][0] for err in exc_info.value.errors()]
    assert "id" in errors
    assert "started_at" in errors


def test_trace_detail_response_parses_request_and_events():
    payload = {
        "request": {
            "id": "req_001",
            "method": "GET",
            "path": "/health",
            "query_string": "",
            "remote_addr": None,
            "started_at": "2026-09-10T23:15:00Z",
            "duration_ms": 1.2,
            "status_code": 200,
            "exception": None,
            "event_count": 1,
            "truncated": False,
        },
        "events": [
            {
                "seq": 0,
                "type": "span",
                "func": "check_db",
                "file": "health.py",
                "line": 10,
                "ts_ms": 1718210400.0,
                "data": "ok",
            }
        ],
    }
    detail = TraceDetailResponse(**payload)
    assert len(detail.events) == 1
    assert detail.request.id == "req_001"
    assert isinstance(detail.events[0], TraceEventData)


def test_delete_all_traces_response_parses_payload():
    response = DeleteAllTracesResponse(deleted=True, count=150)
    assert response.deleted is True
    assert response.count == 150


def test_delete_trace_response_parses_payload():
    response = DeleteTraceResponse(deleted=False, request_id="req_123")
    assert response.deleted is False
    assert response.request_id == "req_123"


# --------------------------------------------------------------------------
# init_app: enabling, disabling, guards
# --------------------------------------------------------------------------
def test_init_app_disabled_registers_no_routes_but_keeps_prefix_reserved(
    trace_store: TraceStore,
):
    app = FastAPI()
    traceveil = create_traceveil(trace_store)

    traceveil.init_app(app, enabled=False)

    client = TestClient(app)

    # Nothing is registered when disabled.
    assert client.get(traceveil.prefix).status_code == 404
    assert client.get(traceveil.api_base_url).status_code == 404

    # The prefix stays reserved so application middleware behaves the same
    # in every environment.
    assert traceveil.bypass_traceveil(traceveil.prefix) is True
    assert traceveil.bypass_traceveil(traceveil.api_base_url) is True


def test_init_app_raises_when_called_twice_on_same_app(trace_store: TraceStore):
    app = FastAPI()
    traceveil = create_traceveil(trace_store)

    traceveil.init_app(app, enabled=True)

    with pytest.raises(RuntimeError):
        traceveil.init_app(app, enabled=True)


def test_init_app_can_be_used_on_multiple_apps(trace_store: TraceStore):
    traceveil = create_traceveil(trace_store)

    app_one = FastAPI()
    app_two = FastAPI()

    traceveil.init_app(app_one, enabled=True)
    traceveil.init_app(app_two, enabled=True)

    assert TestClient(app_one).get(traceveil.prefix).status_code == 200
    assert TestClient(app_two).get(traceveil.prefix).status_code == 200


def test_add_middleware_raises_when_called_twice_on_same_app(
    trace_store: TraceStore,
):
    app = FastAPI()
    traceveil = create_traceveil(trace_store)

    traceveil.add_middleware(app)

    with pytest.raises(RuntimeError):
        traceveil.add_middleware(app)


def test_init_app_after_manual_add_middleware_raises(trace_store: TraceStore):
    app = FastAPI()
    traceveil = create_traceveil(trace_store)

    traceveil.add_middleware(app)

    with pytest.raises(RuntimeError):
        traceveil.init_app(app, enabled=True)

    # The failed call must not leave routes behind.
    assert TestClient(app).get(traceveil.prefix).status_code == 404


# --------------------------------------------------------------------------
# Dependencies
# --------------------------------------------------------------------------
def test_init_app_applies_dependencies_to_dashboard_and_api_routes(
    trace_store: TraceStore,
):
    app = FastAPI()
    traceveil = create_traceveil(trace_store)

    async def require_traceveil_access(
        x_traceveil_auth: str | None = Header(default=None),
    ):
        if x_traceveil_auth != "allowed":
            raise HTTPException(status_code=403, detail="Forbidden")

    traceveil.init_app(
        app, dependencies=[Depends(require_traceveil_access)], enabled=True
    )

    client = TestClient(app)

    # Unauthenticated requests are rejected.
    assert client.get(traceveil.prefix).status_code == 403
    assert client.get(traceveil.api_base_url).status_code == 403
    assert client.delete(traceveil.api_base_url).status_code == 403

    # The same dependency allows authenticated requests.
    headers = {"x-traceveil-auth": "allowed"}

    assert client.get(traceveil.prefix, headers=headers).status_code == 200
    assert client.get(traceveil.api_base_url, headers=headers).status_code == 200
    assert client.delete(traceveil.api_base_url, headers=headers).status_code == 200


def test_create_router_applies_dependencies_when_mounted_manually(
    trace_store: TraceStore,
):
    app = FastAPI()
    traceveil = create_traceveil(trace_store)

    async def deny_all():
        raise HTTPException(status_code=403, detail="Forbidden")

    app.include_router(
        traceveil.create_router(dependencies=[Depends(deny_all)]),
        prefix=traceveil.prefix,
    )

    client = TestClient(app)

    assert client.get(traceveil.prefix).status_code == 403
    assert client.get(traceveil.api_base_url).status_code == 403


# --------------------------------------------------------------------------
# Prefix and bypass
# --------------------------------------------------------------------------
def test_init_app_serves_dashboard_and_api_and_bypass_matches_reserved_paths(
    trace_store: TraceStore,
):
    app = FastAPI()
    traceveil = create_traceveil(trace_store, sample=lambda scope: True)

    traceveil.init_app(app, enabled=True)

    client = TestClient(app)

    assert client.get(traceveil.prefix).status_code == 200
    assert client.get(traceveil.api_base_url).status_code == 200
    assert client.delete(traceveil.api_base_url).status_code == 200

    # Traceveil-owned paths bypass application middleware.
    assert traceveil.bypass_traceveil(traceveil.prefix) is True
    assert traceveil.bypass_traceveil(traceveil.api_base_url) is True
    assert traceveil.bypass_traceveil(f"{traceveil.api_base_url}/123") is True

    # Similar-looking paths are normal application paths.
    assert traceveil.bypass_traceveil(f"{traceveil.prefix}foo") is False
    assert traceveil.bypass_traceveil(f"{traceveil.prefix}-foo") is False
    assert traceveil.bypass_traceveil("/hello") is False


def test_bypass_traceveil_is_available_without_calling_init_app(
    trace_store: TraceStore,
):
    traceveil = create_traceveil(trace_store)

    assert traceveil.bypass_traceveil(traceveil.prefix) is True
    assert traceveil.bypass_traceveil(f"{traceveil.api_base_url}/123") is True
    assert traceveil.bypass_traceveil("/users") is False


def test_custom_prefix_moves_dashboard_api_and_reserved_paths(
    trace_store: TraceStore,
):
    app = FastAPI()
    traceveil = create_traceveil(trace_store, prefix="/_debug/traces")

    traceveil.init_app(app, enabled=True)

    client = TestClient(app)

    assert traceveil.prefix == "/_debug/traces"
    assert traceveil.api_base_url == "/_debug/traces/api"

    assert client.get("/_debug/traces").status_code == 200
    assert client.get("/_debug/traces/api").status_code == 200

    # The default prefix is no longer used.
    assert client.get("/traceveil").status_code == 404

    assert traceveil.bypass_traceveil("/_debug/traces/api/123") is True
    assert traceveil.bypass_traceveil("/traceveil") is False


def test_dashboard_html_points_to_configured_api_base_url(trace_store: TraceStore):
    app = FastAPI()
    traceveil = create_traceveil(trace_store, prefix="/_debug/traces")

    traceveil.init_app(app, enabled=True)

    html = TestClient(app).get(traceveil.prefix).text

    assert "{{API_BASE_URL}}" not in html
    assert traceveil.api_base_url in html


# --------------------------------------------------------------------------
# Tracing behavior
# --------------------------------------------------------------------------
def test_failing_sample_does_not_fail_the_request(trace_store: TraceStore):
    app = FastAPI()

    @app.get("/hello")
    async def hello():
        return {"ok": True}

    def broken_sample(scope):
        raise RuntimeError("boom")

    tv = FastAPITraceveil(trace_store, trace_roots=TRACE_ROOTS, sample=broken_sample)
    tv.init_app(app, enabled=True)

    response = TestClient(app).get("/hello")

    assert response.status_code == 200
    assert TestClient(app).get(tv.api_base_url).json() == []  # not traced


def test_traces_requests_and_respects_ignore_paths_and_methods(
    trace_store: TraceStore,
):
    app = FastAPI()

    @app.get("/hello")
    async def hello_get():
        assert current_buffer.get() is not None
        return {"message": "hello"}

    @app.post("/hello")
    async def hello_post():
        assert current_buffer.get() is None
        return {"message": "hello"}

    @app.get("/ignored-all-methods")
    async def ignored_all_methods():
        assert current_buffer.get() is None
        return {"message": "I'm ignored :("}

    traceveil = create_traceveil(
        trace_store,
        sample=lambda scope: True,
        ignore_paths=[
            IgnoredPath(path="/ignored-all-methods"),
            IgnoredPath(path="/hello", methods={"POST"}),
        ],
        add_trace_id_header=True,
    )
    traceveil.init_app(app, enabled=True)

    client = TestClient(app)

    # A path ignored for all methods is not traced.
    ignore_all_response = client.get("/ignored-all-methods")

    assert ignore_all_response.status_code == 200
    assert ignore_all_response.json() == {"message": "I'm ignored :("}
    assert ignore_all_response.headers.get("x-trace-id") is None

    # GET /hello is traced.
    get_response = client.get("/hello")

    assert get_response.status_code == 200
    assert get_response.json() == {"message": "hello"}

    get_trace_id = get_response.headers.get("x-trace-id")
    assert get_trace_id

    # POST /hello is ignored while GET on the same path stays traced.
    post_response = client.post("/hello")

    assert post_response.status_code == 200
    assert post_response.json() == {"message": "hello"}
    assert post_response.headers.get("x-trace-id") is None

    api_response = client.get(traceveil.api_base_url)

    assert api_response.status_code == 200

    traces = api_response.json()

    # Only the GET request is stored.
    assert len(traces) == 1
    assert traces[0]["id"] == get_trace_id
    assert traces[0]["method"] == "GET"
    assert traces[0]["path"] == "/hello"

    # Traceveil's own requests must not create additional traces.
    assert all(trace["path"] == "/hello" for trace in traces)

    # The stored trace contains the captured request lifecycle.
    trace_response = client.get(f"{traceveil.api_base_url}/{get_trace_id}")

    assert trace_response.status_code == 200

    trace = trace_response.json()

    assert trace["request"]["id"] == get_trace_id
    assert trace["request"]["method"] == "GET"
    assert trace["request"]["path"] == "/hello"
    assert trace["request"]["status_code"] == 200
    assert trace["request"]["exception"] is None
    assert trace["events"]


def test_does_not_trace_requests_when_sample_returns_false(trace_store: TraceStore):
    app = FastAPI()

    @app.get("/hello")
    async def hello():
        assert current_buffer.get() is None
        return {"message": "hello"}

    traceveil = create_traceveil(
        trace_store,
        sample=lambda scope: False,
        add_trace_id_header=True,
    )
    traceveil.init_app(app, enabled=True)

    client = TestClient(app)

    response = client.get("/hello")

    assert response.status_code == 200
    assert response.headers.get("x-trace-id") is None
    assert client.get(traceveil.api_base_url).json() == []


def test_trace_id_header_is_absent_by_default(trace_store: TraceStore):
    app = FastAPI()

    @app.get("/hello")
    async def hello():
        return {"message": "hello"}

    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    response = TestClient(app).get("/hello")

    assert response.status_code == 200
    assert "x-trace-id" not in response.headers


def test_traces_async_endpoint_without_spurious_resume_events(
    trace_store: TraceStore,
):
    app = FastAPI()

    traceveil = create_traceveil(trace_store, add_trace_id_header=True)
    traceveil.init_app(app, enabled=True)

    @app.get("/async")
    async def async_endpoint():
        first = 10
        await asyncio.sleep(0)
        second = 20
        await asyncio.sleep(0)
        return first + second

    client = TestClient(app)

    response = client.get("/async")

    assert response.status_code == 200
    assert response.json() == 30

    trace_id = response.headers["x-trace-id"]

    trace_response = client.get(f"{traceveil.api_base_url}/{trace_id}")

    assert trace_response.status_code == 200

    trace = trace_response.json()

    endpoint_events = [
        event for event in trace["events"] if event["func"] == "async_endpoint"
    ]

    assert sum(event["type"] == "call" for event in endpoint_events) == 1
    assert sum(event["type"] == "return" for event in endpoint_events) == 1

    assert endpoint_events[-1]["data"] == '{"return_value": "30"}'

    assert not any(event["type"] in {"resume", "yield"} for event in endpoint_events)


def test_traces_sync_endpoint_running_in_threadpool(trace_store: TraceStore):
    app = FastAPI()

    traceveil = create_traceveil(trace_store, add_trace_id_header=True)
    traceveil.init_app(app, enabled=True)

    @app.get("/sync")
    def sync_endpoint():
        value = 42
        return value

    client = TestClient(app)

    response = client.get("/sync")

    assert response.status_code == 200
    assert response.json() == 42

    trace_id = response.headers["x-trace-id"]

    trace_response = client.get(f"{traceveil.api_base_url}/{trace_id}")

    assert trace_response.status_code == 200

    trace = trace_response.json()

    endpoint_events = [
        event for event in trace["events"] if event["func"] == "sync_endpoint"
    ]

    assert any(event["type"] == "call" for event in endpoint_events)
    assert any(event["type"] == "return" for event in endpoint_events)

    assert endpoint_events[-1]["data"] == '{"return_value": "42"}'


# --------------------------------------------------------------------------
# Traces API
# --------------------------------------------------------------------------
def test_api_lists_filters_and_returns_trace_details(trace_store: TraceStore):
    save_trace(trace_store, "req-1", path="/alpha", started_at="2026-08-27T08:00:00")
    save_trace(trace_store, "req-2", path="/beta", started_at="2026-08-27T10:00:00")
    save_trace(
        trace_store,
        "req-3",
        path="/gamma",
        method="POST",
        started_at="2026-08-27T11:00:00",
    )

    app = FastAPI()
    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    client = TestClient(app)
    api = traceveil.api_base_url

    response = client.get(api, params={"limit": 2})
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == ["req-3", "req-2"]

    response = client.get(api, params={"q": "beta"})
    assert [item["id"] for item in response.json()] == ["req-2"]

    response = client.get(f"{api}/req-1")
    assert response.status_code == 200

    body = response.json()
    assert body["request"]["id"] == "req-1"
    assert body["request"]["path"] == "/alpha"
    assert body["request"]["query_string"] == "token=secret"
    assert [event["seq"] for event in body["events"]] == [1, 2]
    assert body["events"][0]["data"] == '{"message": "first"}'


def test_api_deletes_single_trace_and_all_traces(trace_store: TraceStore):
    save_trace(trace_store, "req-1", path="/alpha")
    save_trace(trace_store, "req-2", path="/beta")

    app = FastAPI()
    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    client = TestClient(app)
    api = traceveil.api_base_url

    response = client.delete(f"{api}/req-1")
    assert response.status_code == 200
    assert response.json() == {"deleted": True, "request_id": "req-1"}

    response = client.delete(api)
    assert response.status_code == 200
    assert response.json() == {"deleted": True, "count": 1}


def test_api_get_returns_404_for_missing_trace(trace_store: TraceStore):
    app = FastAPI()
    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    response = TestClient(app).get(f"{traceveil.api_base_url}/missing")

    assert response.status_code == 404
    assert response.json()["detail"] == "Trace not found"


def test_api_delete_returns_404_for_missing_trace(trace_store: TraceStore):
    app = FastAPI()
    traceveil = create_traceveil(trace_store)
    traceveil.init_app(app, enabled=True)

    response = TestClient(app).delete(f"{traceveil.api_base_url}/missing")

    assert response.status_code == 404
    assert response.json()["detail"] == "Trace not found"
