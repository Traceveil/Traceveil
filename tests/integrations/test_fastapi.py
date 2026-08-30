from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient

from traceveil.context import current_buffer
from traceveil.integrations.fastapi import (
    ASGITracingMiddleware,
    create_trace_router,
    install_fastapi,
)
from traceveil.store import TraceStore

FERNET_KEY = Fernet.generate_key().decode()
TRACES_API = "/traceveil/api"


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
    app.include_router(create_trace_router(store, TRACES_API))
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
    app.include_router(create_trace_router(store, TRACES_API))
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
    app.include_router(create_trace_router(store, TRACES_API))
    client = TestClient(app)

    response = client.get("/traceveil/api/missing")

    assert response.status_code == 404
    assert response.json()["detail"] == "Trace not found"


def test_asgi_tracing_middleware_records_successful_http_requests():
    app = FastAPI()
    tracer = RecordingTracer()
    store = RecordingStore()

    @app.get("/hello")
    async def hello():
        assert current_buffer.get() is not None
        return {"ok": True}

    app.add_middleware(ASGITracingMiddleware, tracer=tracer, store=store)

    response = TestClient(app).get("/hello?name=ada")

    assert response.status_code == 200
    assert response.headers["x-trace-id"]
    assert tracer.enabled == 1
    assert tracer.disabled == 1
    assert current_buffer.get() is None

    [(meta, buffer)] = store.saved
    assert meta["id"] == response.headers["x-trace-id"]
    assert meta["method"] == "GET"
    assert meta["path"] == "/hello"
    assert meta["query_string"] == "name=ada"
    assert meta["status_code"] == 200
    assert meta["exception"] is None
    assert datetime.fromisoformat(meta["started_at"])
    assert meta["duration_ms"] >= 0
    assert buffer.request_id == meta["id"]


def test_install_fastapi_serves_dashboard_assets(tmp_path: Path):
    app = FastAPI()
    store = make_store(tmp_path)

    install_fastapi(app, store)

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


def test_install_fastapi_returns_none_when_store_dev_mode_is_false():
    app = FastAPI()
    store = RecordingStore(dev_mode=False)

    assert install_fastapi(app, store) is None

    response = TestClient(app).get("/traces")
    assert response.status_code == 404


def test_install_fastapi_registers_trace_ui_api_and_middleware(tmp_path: Path):
    app = FastAPI()
    store = make_store(tmp_path)

    tracer = install_fastapi(
        app,
        store,
        trace_roots=[str(Path(__file__).parent)],
        sample=lambda scope: False,
    )
    client = TestClient(app)

    assert tracer is None
    assert client.get("/traceveil").status_code == 200
    assert client.get("/traceveil/api").json() == []
