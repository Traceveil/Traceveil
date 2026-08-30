from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from traceveil.context import current_buffer
from traceveil.fastapi import (
    ASGITracingMiddleware,
    TraceveilAPI,
    configure_traceveil,
)
from traceveil.store import TraceStore

FERNET_KEY = Fernet.generate_key().decode()
TRACES_API = "/traceveil/api"
ENDPOINT_TAG = "Traceveil services"


@dataclass
class RecordingTracer:
    enabled: int = 0
    disabled: int = 0

    def enable(self):
        self.enabled += 1

    def disable(self):
        self.disabled += 1


@dataclass
class RecordingStore:
    dev_mode: bool = True
    saved: list[tuple[dict, object]] = field(default_factory=list)

    def save(self, meta: dict, buf):
        self.saved.append((meta, buf))


def make_store(tmp_path: Path) -> TraceStore:
    return TraceStore(
        trace_encryption_key=FERNET_KEY,
        sqlite_db_path=str(tmp_path / "traces.db"),
        dev_mode=True,
    )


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


def test_configure_traceveil_registers_routes_and_traces_application_requests(
    tmp_path: Path,
):
    app = FastAPI()
    store = make_store(tmp_path)

    @app.get("/hello")
    async def hello():
        assert current_buffer.get() is not None
        return {"message": "hello"}

    bypass_traceveil = configure_traceveil(
        app,
        store,
        trace_roots=[str(Path(__file__).parent)],
        sample=lambda scope: True,
    )

    client = TestClient(app)

    # Traceveil-owned paths should bypass application middleware.
    assert bypass_traceveil("/traceveil") is True
    assert bypass_traceveil("/traceveil/api") is True
    assert bypass_traceveil("/traceveil/api/123") is True

    # Similar-looking paths are normal application paths.
    assert bypass_traceveil("/traceveilfoo") is False
    assert bypass_traceveil("/traceveil-foo") is False
    assert bypass_traceveil("/hello") is False

    # Normal application requests are traced.
    response = client.get("/hello")

    assert response.status_code == 200
    assert response.json() == {"message": "hello"}

    trace_id = response.headers.get("x-trace-id")
    assert trace_id

    # The Traceveil dashboard/API itself is available.
    ui_response = client.get("/traceveil")
    assert ui_response.status_code == 200

    api_response = client.get("/traceveil/api")
    assert api_response.status_code == 200

    traces = api_response.json()

    # The application request should be present.
    assert len(traces) == 1
    assert traces[0]["id"] == trace_id
    assert traces[0]["method"] == "GET"
    assert traces[0]["path"] == "/hello"

    # Traceveil's own requests must not create additional traces.
    assert all(trace["path"] == "/hello" for trace in traces)

    # Inspect the stored trace to verify ASGITracingMiddleware actually
    # captured the request lifecycle.
    trace_response = client.get(f"/traceveil/api/{trace_id}")

    assert trace_response.status_code == 200

    trace = trace_response.json()

    assert trace["request"]["id"] == trace_id
    assert trace["request"]["method"] == "GET"
    assert trace["request"]["path"] == "/hello"
    assert trace["request"]["status_code"] == 200
    assert trace["request"]["exception"] is None
    assert trace["events"]


def test_configure_traceveil_does_not_trace_traceveil_requests(tmp_path: Path):
    app = FastAPI()
    store = make_store(tmp_path)

    configure_traceveil(
        app,
        store,
        trace_roots=[str(Path(__file__).parent)],
    )

    client = TestClient(app)

    # Access Traceveil endpoints.
    assert client.get("/traceveil").status_code == 200
    assert client.get("/traceveil/api").status_code == 200

    # Traceveil requests should not be persisted.
    assert client.get("/traceveil/api").json() == []


def test_trace_router_lists_filters_and_returns_details(tmp_path: Path):
    store = make_store(tmp_path)
    save_trace(store, "req-1", path="/alpha", started_at="2026-08-27T08:00:00")
    save_trace(store, "req-2", path="/beta", started_at="2026-08-27T10:00:00")
    save_trace(
        store,
        "req-3",
        path="/gamma",
        method="POST",
        started_at="2026-08-27T11:00:00",
    )

    app = FastAPI()
    app.include_router(
        TraceveilAPI(store=store).router, prefix=TRACES_API, tags=[ENDPOINT_TAG]
    )

    client = TestClient(app)

    response = client.get("/traceveil/api", params={"limit": 2})
    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == ["req-3", "req-2"]

    response = client.get("/traceveil/api", params={"q": "beta"})
    assert [item["id"] for item in response.json()] == ["req-2"]

    response = client.get("/traceveil/api/req-1")
    assert response.status_code == 200
    body = response.json()
    assert body["request"]["id"] == "req-1"
    assert body["request"]["path"] == "/alpha"
    assert body["request"]["query_string"] == "token=secret"
    assert [event["seq"] for event in body["events"]] == [1, 2]
    assert body["events"][0]["data"] == '{"message": "first"}'


def test_trace_router_delete_endpoints(tmp_path: Path):
    store = make_store(tmp_path)
    save_trace(store, "req-1", path="/alpha")
    save_trace(store, "req-2", path="/beta")

    app = FastAPI()
    app.include_router(
        TraceveilAPI(store=store).router, prefix=TRACES_API, tags=[ENDPOINT_TAG]
    )
    client = TestClient(app)

    response = client.delete("/traceveil/api/req-1")
    assert response.status_code == 200
    assert response.json() == {"deleted": True, "request_id": "req-1"}

    response = client.delete("/traceveil/api/missing")
    assert response.status_code == 404
    assert response.json()["detail"] == "Trace not found"

    response = client.delete("/traceveil/api")
    assert response.status_code == 200
    assert response.json() == {"deleted": True, "count": 1}


def test_trace_router_returns_404_for_missing_trace(tmp_path: Path):
    store = make_store(tmp_path)

    app = FastAPI()
    app.include_router(
        TraceveilAPI(store=store).router, prefix=TRACES_API, tags=[ENDPOINT_TAG]
    )
    client = TestClient(app)

    response = client.get("/traceveil/api/missing")

    assert response.status_code == 404
    assert response.json()["detail"] == "Trace not found"


def test_configure_traceveil_serves_dashboard_assets(tmp_path: Path):
    app = FastAPI()
    store = make_store(tmp_path)

    configure_traceveil(app, store)

    client = TestClient(app)

    ui = client.get("/traceveil")
    assert ui.status_code == 200


def test_asgi_tracing_middleware_bypasses_non_http_or_unsampled_requests():
    app = FastAPI()
    tracer = RecordingTracer()
    store = RecordingStore()

    @app.get("/hello")
    async def hello():
        assert current_buffer.get() is None
        return {"ok": True}

    app.add_middleware(
        ASGITracingMiddleware,
        tracer=tracer,
        store=store,
        sample=lambda scope: False,
    )

    response = TestClient(app).get("/hello")

    assert response.status_code == 200
    assert "x-trace-id" not in response.headers
    assert tracer.enabled == 0
    assert tracer.disabled == 0
    assert store.saved == []


def test_asgi_tracing_middleware_saves_exceptions_and_resets_context():
    app = FastAPI()
    tracer = RecordingTracer()
    store = RecordingStore()

    @app.get("/boom")
    async def boom():
        raise RuntimeError("boom")

    app.add_middleware(ASGITracingMiddleware, tracer=tracer, store=store)

    with pytest.raises(RuntimeError, match="boom"):
        TestClient(app).get("/boom")

    assert tracer.enabled == 1
    assert tracer.disabled == 1
    assert current_buffer.get() is None

    [(meta, buffer)] = store.saved
    assert meta["status_code"] == 500
    assert meta["exception"] == "RuntimeError: boom"
    assert buffer.request_id == meta["id"]


def test_configure_traceveil_bypass_traceveil_returns_false_when_dev_mode_is_disabled():
    app = FastAPI()
    store = RecordingStore(dev_mode=False)

    bypass_traceveil = configure_traceveil(app, store)

    assert bypass_traceveil("/traceveil") is False

    response = TestClient(app).get("/traceveil")
    assert response.status_code == 404


def test_configure_traceveil_registers_traceveil_routes_and_returns_bypass_traceveil(
    tmp_path: Path,
):
    app = FastAPI()
    store = make_store(tmp_path)

    bypass_traceveil = configure_traceveil(
        app,
        store,
        trace_roots=[str(Path(__file__).parent)],
        sample=lambda scope: False,
    )

    client = TestClient(app)

    assert bypass_traceveil("/traceveil") is True
    assert bypass_traceveil("/traceveil-foo") is False
    assert bypass_traceveil("/traceveilfoo") is False

    assert bypass_traceveil("/traceveil/api") is True
    assert bypass_traceveil("/traceveil/api/123") is True

    assert client.get("/traceveil").status_code == 200
    assert client.get("/traceveil/api").json() == []


def test_configure_traceveil_registers_traceveil_services_and_returns_bypass_traceveil(
    tmp_path: Path,
):
    app = FastAPI()
    store = make_store(tmp_path)

    bypass_traceveil = configure_traceveil(
        app,
        store,
        trace_roots=[str(Path(__file__).parent)],
        sample=lambda scope: False,
    )

    client = TestClient(app)

    assert bypass_traceveil("/traceveil") is True
    assert bypass_traceveil("/traceveil/api") is True
    assert bypass_traceveil("/traceveil/api/123") is True

    assert bypass_traceveil("/traceveil-foo") is False
    assert bypass_traceveil("/traceveilfoo") is False
    assert bypass_traceveil("/traceveil-api") is False
    assert bypass_traceveil("/api/traceveil") is False

    assert client.get("/traceveil").status_code == 200
    assert client.get("/traceveil/api").json() == []

    openapi = client.get("/openapi.json").json()

    assert openapi["paths"]["/traceveil"]["get"]["tags"] == ["Traceveil services"]
    assert openapi["paths"]["/traceveil/api"]["get"]["tags"] == ["Traceveil services"]
    assert openapi["paths"]["/traceveil/api"]["delete"]["tags"] == [
        "Traceveil services"
    ]
    assert openapi["paths"]["/traceveil/api/{request_id}"]["get"]["tags"] == [
        "Traceveil services"
    ]
    assert openapi["paths"]["/traceveil/api/{request_id}"]["delete"]["tags"] == [
        "Traceveil services"
    ]
