# Not yet tested - under active development
from __future__ import annotations

import os
import time
import uuid
from datetime import UTC, datetime

from flask import Flask

from request_tracer.context import RequestBuffer, current_buffer
from request_tracer.store import TraceStore
from request_tracer.tracer import RequestTracer


def install_flask(
    app: Flask,
    store: TraceStore,
    trace_roots: list[str] | None = None,
    capture_lines=True,
    sample=lambda request: True,
    max_events: int = 5000,
):
    """
    Wire a RequestTracer + TraceStore into a Flask app.

    `sample(request) -> bool` decides whether a given request gets traced at
    all -- e.g. `lambda r: r.headers.get("X-Trace") == "1"` to trace on demand,
    or `lambda r: random.random() < 0.05` to sample 5% of traffic.
    """
    from flask import g, request

    tracer = RequestTracer(
        trace_roots or [os.getcwd()], capture_lines=capture_lines, max_events=max_events
    )

    @app.before_request
    def _trace_before():
        if not sample(request):
            g._traced = False
            return
        g._traced = True
        g._trace_id = str(uuid.uuid4())
        g._trace_started_wall = datetime.now(UTC).isoformat()
        g._trace_started_perf = time.perf_counter()
        buf = RequestBuffer(g._trace_id)
        current_buffer.set(buf)
        tracer.enable()

    @app.after_request
    def _trace_after(response):
        if getattr(g, "_traced", False):
            g._trace_status_code = response.status_code
            response.headers["X-Trace-Id"] = g._trace_id
        return response

    @app.teardown_request
    def _trace_teardown(exc):
        if not getattr(g, "_traced", False):
            return
        tracer.disable()
        buf = current_buffer.get()
        current_buffer.set(None)
        if buf is None:
            return
        meta = {
            "id": g._trace_id,
            "method": request.method,
            "path": request.path,
            "query_string": request.query_string.decode("utf-8", "replace"),
            "remote_addr": request.remote_addr,
            "started_at": g._trace_started_wall,
            "duration_ms": (time.perf_counter() - g._trace_started_perf) * 1000,
            "status_code": getattr(g, "_trace_status_code", None),
            "exception": f"{exc.__class__.__name__}: {exc}" if exc else None,
        }
        store.save(meta, buf)

    return tracer
