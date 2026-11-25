from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from traceveil.context import current_buffer
from traceveil.integrations.fastapi.middleware import (
    ASGITracingMiddleware,
)

TRACE_ID_HEADER_NAME = "x-trace-id"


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
    saved: list[tuple[dict, object]] = field(default_factory=list)

    def save(self, meta: dict, buf):
        self.saved.append((meta, buf))


def test_asgi_tracing_middleware_bypasses_non_http_or_unsampled_requests():
    app = FastAPI()
    tracer = RecordingTracer()
    store = RecordingStore()

    @app.get("/hello")
    async def hello():
        assert current_buffer.get() is None
        return {"message": "hello"}

    app.add_middleware(
        ASGITracingMiddleware,
        tracer=tracer,
        store=store,
        sample=lambda scope: False,
        add_trace_id_header=True,
    )

    response = TestClient(app).get("/hello")
    assert response.status_code == 200

    # When `sample` returns False, `x-trace-id` will never be added to the header
    assert TRACE_ID_HEADER_NAME not in response.headers

    assert tracer.enabled == 0
    assert tracer.disabled == 0


def test_asgi_tracing_middleware_http_or_sampled_requests_and_enabless_trace_id_header():
    app = FastAPI()
    tracer = RecordingTracer()
    store = RecordingStore()

    @app.get("/hello")
    async def hello():
        assert current_buffer.get() is not None
        return {"message": "hello"}

    app.add_middleware(
        ASGITracingMiddleware,
        tracer=tracer,
        store=store,
        sample=lambda scope: True,
        add_trace_id_header=True,
    )

    response = TestClient(app).get("/hello")
    assert response.status_code == 200

    assert TRACE_ID_HEADER_NAME in response.headers

    assert len(store.saved) == 1
    assert tracer.enabled == 1
    assert tracer.disabled == 1


def test_asgi_tracing_middleware_http_or_sampled_requests_and_disables_trace_id_header():
    app = FastAPI()
    tracer = RecordingTracer()
    store = RecordingStore()

    @app.get("/hello")
    async def hello():
        assert current_buffer.get() is not None
        return {"message": "hello"}

    app.add_middleware(
        ASGITracingMiddleware,
        tracer=tracer,
        store=store,
        sample=lambda scope: True,
        add_trace_id_header=False,
    )

    response = TestClient(app).get("/hello")
    assert response.status_code == 200

    assert TRACE_ID_HEADER_NAME not in response.headers

    assert len(store.saved) == 1
    assert tracer.enabled == 1
    assert tracer.disabled == 1


def test_asgi_tracing_middleware_saves_exceptions_and_resets_context():
    app = FastAPI()
    tracer = RecordingTracer()
    store = RecordingStore()

    @app.get("/boom")
    async def boom():
        raise RuntimeError("boom")

    app.add_middleware(
        ASGITracingMiddleware, tracer=tracer, store=store, add_trace_id_header=True
    )

    with pytest.raises(RuntimeError, match="boom"):
        TestClient(app).get("/boom")

    assert tracer.enabled == 1
    assert tracer.disabled == 1
    assert current_buffer.get() is None

    [(meta, buffer)] = store.saved
    assert meta["status_code"] == 500
    assert meta["exception"] == "RuntimeError: boom"
    assert buffer.request_id == meta["id"]
