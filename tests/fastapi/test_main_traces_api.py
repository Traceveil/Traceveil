from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from tests.utils import ENDPOINT_TAG, TRACES_API, TRACES_UI, construct_store
from traceveil.context import current_buffer
from traceveil.fastapi import (
    configure_traceveil,
)
from traceveil.store import TraceStore

TRACE_ROOTS = (str(Path(__file__)),)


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


def test_disabled_configure_traceveil(tmp_path: Path):
    app = FastAPI()
    store = construct_store(tmp_path)

    bypass_traceveil = configure_traceveil(
        app,
        store,
        trace_roots=TRACE_ROOTS,
        enabled=False,
        mount=True,
    )

    client = TestClient(app)

    # Traceveil is completely disabled, so its dashboard and API routes are not registered.
    assert client.get(TRACES_UI).status_code == 404
    assert client.get(TRACES_API).status_code == 404

    # Disabled Traceveil does not reserve any routes from application middleware, so bypass_traceveil returns False.
    assert bypass_traceveil(TRACES_UI) is False
    assert bypass_traceveil(TRACES_API) is False


def test_configure_traceveil_applies_dependencies_to_mounted_routes(
    tmp_path: Path,
):

    app = FastAPI()
    store = construct_store(tmp_path)

    async def require_traceveil_access(
        x_traceveil_auth: str | None = Header(default=None),
    ):
        if x_traceveil_auth != "allowed":
            raise HTTPException(status_code=403, detail="Forbidden")

    configure_traceveil(
        app,
        store,
        trace_roots=TRACE_ROOTS,
        mount=True,
        dependencies=[Depends(require_traceveil_access)],
    )

    client = TestClient(app)

    # Traceveil routes reject unauthenticated requests.
    assert client.get(TRACES_UI).status_code == 403
    assert client.get(TRACES_API).status_code == 403
    assert client.delete(TRACES_API).status_code == 403

    # The same dependency allows authenticated requests.
    headers = {"x-traceveil-auth": "allowed"}

    assert client.get(TRACES_UI, headers=headers).status_code == 200
    assert client.get(TRACES_API, headers=headers).status_code == 200
    assert client.delete(TRACES_API, headers=headers).status_code == 200


def test_configure_traceveil_does_not_mount_routes_and_checks_bypass_traceveil_for_traceveil_routes(
    tmp_path: Path,
):
    app = FastAPI()
    store = construct_store(tmp_path)

    bypass_traceveil = configure_traceveil(
        app,
        store,
        trace_roots=TRACE_ROOTS,
        mount=False,
    )

    client = TestClient(app)

    # Traceveil routes are not mounted when mount=False, so the application returns 404 for the dashboard and API endpoints.
    assert client.get(TRACES_UI).status_code == 404
    assert client.get(TRACES_API).status_code == 404
    assert client.delete(TRACES_API).status_code == 404

    # Traceveil routes remain reserved even when they are not mounted.
    # This allows application middleware to bypass these paths and prevents
    # the application from accidentally overlapping Traceveil's route space.
    assert bypass_traceveil(TRACES_UI) is True
    assert bypass_traceveil(TRACES_API) is True
    assert bypass_traceveil(f"{TRACES_API}/123") is True


def test_configure_traceveil_mount_routes_and_checks_bypass_traceveil_for_traceveil_and_mock_user_application_routes(
    tmp_path: Path,
):
    app = FastAPI()
    store = construct_store(tmp_path)

    bypass_traceveil = configure_traceveil(
        app,
        store,
        trace_roots=TRACE_ROOTS,
        sample=lambda scope: True,
        mount=True,
    )

    client = TestClient(app)

    # The Traceveil dashboard/API itself is available.
    ui = client.get(TRACES_UI)
    assert ui.status_code == 200

    assert client.get(TRACES_API).status_code == 200
    assert client.delete(TRACES_API).status_code == 200

    # Traceveil-owned paths should bypass application middleware.
    assert bypass_traceveil(TRACES_UI) is True
    assert bypass_traceveil(TRACES_API) is True
    assert bypass_traceveil(f"{TRACES_API}/123") is True

    # Similar-looking paths are normal application paths.
    assert bypass_traceveil("/traceveilfoo") is False
    assert bypass_traceveil("/traceveil-foo") is False
    assert bypass_traceveil("/hello") is False


def test_configure_traceveil_mount_routes_ignore_paths_and_traces_mock_user_application_requests(
    tmp_path: Path,
):
    app = FastAPI()
    store = construct_store(tmp_path)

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

    configure_traceveil(
        app,
        store,
        trace_roots=TRACE_ROOTS,
        sample=lambda scope: True,
        ignore_paths={
            "/ignored-all-methods": {"*"},
            "/hello": {"POST"},
        },
        mount=True,
        add_trace_id_header=True,
    )

    client = TestClient(app)

    # GET /ignore-all should not be traced because all methods are ignored.
    ignore_all_response = client.get("/ignored-all-methods")

    assert ignore_all_response.status_code == 200
    assert ignore_all_response.json() == {"message": "I'm ignored :("}
    assert ignore_all_response.headers.get("x-trace-id") is None

    # GET /hello should be traced.
    get_response = client.get("/hello")

    assert get_response.status_code == 200
    assert get_response.json() == {"message": "hello"}

    get_trace_id = get_response.headers.get("x-trace-id")
    assert get_trace_id

    # POST /hello should not be traced because POST is ignored
    # while GET on the same path remains traceable.
    post_response = client.post("/hello")

    assert post_response.status_code == 200
    assert post_response.json() == {"message": "hello"}
    assert post_response.headers.get("x-trace-id") is None

    api_response = client.get(TRACES_API)

    assert api_response.status_code == 200

    traces = api_response.json()

    # Only the GET request should be present.
    assert len(traces) == 1
    assert traces[0]["id"] == get_trace_id
    assert traces[0]["method"] == "GET"
    assert traces[0]["path"] == "/hello"

    # Traceveil's own requests must not create additional traces.
    assert all(trace["path"] == "/hello" for trace in traces)

    # Inspect the stored trace to verify ASGITracingMiddleware actually
    # captured the GET request lifecycle.
    trace_response = client.get(f"{TRACES_API}/{get_trace_id}")

    assert trace_response.status_code == 200

    trace = trace_response.json()

    assert trace["request"]["id"] == get_trace_id
    assert trace["request"]["method"] == "GET"
    assert trace["request"]["path"] == "/hello"
    assert trace["request"]["status_code"] == 200
    assert trace["request"]["exception"] is None
    assert trace["events"]


def test_traceveil_traces_sync_and_async_fastapi_endpoints(tmp_path: Path):
    app = FastAPI()
    store = construct_store(tmp_path)

    configure_traceveil(
        app,
        store,
        trace_roots=TRACE_ROOTS,
        mount=True,
        add_trace_id_header=True,
    )

    @app.get("/sync")
    def sync_endpoint():
        value = 10
        return {"value": value}

    @app.get("/async")
    async def async_endpoint():
        await asyncio.sleep(0)
        value = 20
        return {"value": value}

    client = TestClient(app)

    sync_response = client.get("/sync")
    async_response = client.get("/async")

    assert sync_response.status_code == 200
    assert async_response.status_code == 200

    sync_trace_id = sync_response.headers["x-trace-id"]
    async_trace_id = async_response.headers["x-trace-id"]

    sync_trace_response = client.get(f"{TRACES_API}/{sync_trace_id}")
    async_trace_response = client.get(f"{TRACES_API}/{async_trace_id}")

    assert sync_trace_response.status_code == 200
    assert async_trace_response.status_code == 200

    sync_trace = sync_trace_response.json()
    async_trace = async_trace_response.json()

    assert any(
        event["type"] == "call" and event["func"] == "sync_endpoint"
        for event in sync_trace["events"]
    )
    assert any(
        event["type"] == "return" and event["func"] == "sync_endpoint"
        for event in sync_trace["events"]
    )

    assert any(
        event["type"] == "call" and event["func"] == "async_endpoint"
        for event in async_trace["events"]
    )
    assert any(
        event["type"] == "return" and event["func"] == "async_endpoint"
        for event in async_trace["events"]
    )


def test_traceveil_traces_async_endpoint_without_spurious_resume_events(
    tmp_path: Path,
):
    app = FastAPI()
    store = construct_store(tmp_path)

    configure_traceveil(
        app,
        store,
        trace_roots=TRACE_ROOTS,
        mount=True,
        add_trace_id_header=True,
    )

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

    trace_response = client.get(f"{TRACES_API}/{trace_id}")

    assert trace_response.status_code == 200

    trace = trace_response.json()
    endpoint_events = [
        event for event in trace["events"] if event["func"] == "async_endpoint"
    ]

    assert sum(event["type"] == "call" for event in endpoint_events) == 1
    assert sum(event["type"] == "return" for event in endpoint_events) == 1
    assert endpoint_events[-1]["data"] == '{"return_value": "30"}'

    assert not any(event["type"] in {"resume", "yield"} for event in endpoint_events)


def test_traceveil_traces_sync_endpoint_in_threadpool(tmp_path: Path):
    app = FastAPI()
    store = construct_store(tmp_path)

    configure_traceveil(
        app,
        store,
        trace_roots=TRACE_ROOTS,
        mount=True,
        add_trace_id_header=True,
    )

    @app.get("/sync")
    def sync_endpoint():
        value = 42
        return value

    client = TestClient(app)

    response = client.get("/sync")

    assert response.status_code == 200
    assert response.json() == 42

    trace_id = response.headers["x-trace-id"]

    trace_response = client.get(f"{TRACES_API}/{trace_id}")

    assert trace_response.status_code == 200

    trace = trace_response.json()

    endpoint_events = [
        event for event in trace["events"] if event["func"] == "sync_endpoint"
    ]

    assert any(event["type"] == "call" for event in endpoint_events)
    assert any(event["type"] == "return" for event in endpoint_events)

    assert endpoint_events[-1]["data"] == '{"return_value": "42"}'


def test_configure_traceveil_registers_traceveil_services(
    tmp_path: Path,
):
    app = FastAPI()
    store = construct_store(tmp_path)

    configure_traceveil(
        app, store, trace_roots=TRACE_ROOTS, sample=lambda scope: False, mount=True
    )

    client = TestClient(app)

    openapi = client.get("/openapi.json").json()

    assert openapi["paths"][TRACES_UI]["get"]["tags"] == [ENDPOINT_TAG]
    assert openapi["paths"][TRACES_API]["get"]["tags"] == [ENDPOINT_TAG]
    assert openapi["paths"][TRACES_API]["delete"]["tags"] == [ENDPOINT_TAG]
    assert openapi["paths"][TRACES_API + "/{request_id}"]["get"]["tags"] == [
        ENDPOINT_TAG
    ]
    assert openapi["paths"][TRACES_API + "/{request_id}"]["delete"]["tags"] == [
        ENDPOINT_TAG
    ]


def test_trace_router_lists_filters_and_returns_details(tmp_path: Path):
    store = construct_store(tmp_path)

    save_trace(store, "req-1", path="/alpha", started_at="2026-08-27T08:00:00")
    save_trace(store, "req-2", path="/beta", started_at="2026-08-27T10:00:00")
    save_trace(
        store, "req-3", path="/gamma", method="POST", started_at="2026-08-27T11:00:00"
    )

    app = FastAPI()

    configure_traceveil(app, store, trace_roots=TRACE_ROOTS, mount=True)

    client = TestClient(app)

    response = client.get(TRACES_API, params={"limit": 2})
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == ["req-3", "req-2"]

    response = client.get(TRACES_API, params={"q": "beta"})
    assert [item["id"] for item in response.json()] == ["req-2"]

    response = client.get(f"{TRACES_API}/req-1")
    assert response.status_code == 200

    body = response.json()
    assert body["request"]["id"] == "req-1"
    assert body["request"]["path"] == "/alpha"
    assert body["request"]["query_string"] == "token=secret"
    assert [event["seq"] for event in body["events"]] == [1, 2]
    assert body["events"][0]["data"] == '{"message": "first"}'


def test_trace_router_delete_endpoints(tmp_path: Path):
    store = construct_store(tmp_path)
    save_trace(store, "req-1", path="/alpha")
    save_trace(store, "req-2", path="/beta")

    app = FastAPI()
    configure_traceveil(app, store, trace_roots=TRACE_ROOTS, mount=True)

    client = TestClient(app)

    response = client.delete(f"{TRACES_API}/req-1")
    assert response.status_code == 200
    assert response.json() == {"deleted": True, "request_id": "req-1"}

    response = client.delete(TRACES_API)
    assert response.status_code == 200
    assert response.json() == {"deleted": True, "count": 1}


def test_trace_router_returns_404_for_missing_trace(tmp_path: Path):
    store = construct_store(tmp_path)

    app = FastAPI()
    configure_traceveil(app, store, trace_roots=TRACE_ROOTS, mount=True)
    client = TestClient(app)

    response = client.get(f"{TRACES_API}/missing")

    assert response.status_code == 404
    assert response.json()["detail"] == "Trace not found"
