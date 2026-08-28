from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from traceveil.context import RequestBuffer, current_buffer
from traceveil.models import Request
from traceveil.store import TraceStore
from traceveil.tracer import RequestTracer


class ASGITracingMiddleware:
    """
    Pure ASGI middleware (implements __call__(scope, receive, send) directly)
    rather than Starlette's `@app.middleware("http")` / BaseHTTPMiddleware.
    BaseHTTPMiddleware can run the downstream app in a separate anyio task to
    support streaming, which complicates contextvar propagation. Calling
    `self.app(...)` directly keeps everything in one task, so the per-request
    buffer set via a contextvar is reliably visible to every coroutine the
    request touches -- including when several requests are interleaved
    concurrently on the same event-loop thread.
    """

    def __init__(
        self,
        app: FastAPI,
        tracer: RequestTracer,
        store: TraceStore,
        sample: bool = lambda scope: True,
    ):
        self.app: FastAPI = app
        self.tracer: RequestTracer = tracer
        self.store: TraceStore = store
        self.sample: any = sample

    async def __call__(self, scope, receive, send):

        if scope["type"] != "http" or not self.sample(scope):
            await self.app(scope, receive, send)
            return

        request_id = str(uuid.uuid4())
        buf = RequestBuffer(request_id)
        token = current_buffer.set(buf)
        self.tracer.enable()

        status_holder = {"code": None}
        exc_repr = None
        started_wall = datetime.now().isoformat()
        start_perf = time.perf_counter()

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["code"] = message["status"]
                headers = list(message.get("headers", []))
                headers.append((b"x-trace-id", request_id.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as e:
            exc_repr = f"{e.__class__.__name__}: {e}"
            if status_holder["code"] is None:
                # Starlette's ServerErrorMiddleware (outside this middleware)
                # will convert this into a 500 response -- it doesn't route
                # that response through our send_wrapper, so we record the
                # status we know Starlette's default behavior will produce.
                status_holder["code"] = 500  # type: ignore
            raise
        finally:
            self.tracer.disable()
            current_buffer.reset(token)
            client = scope.get("client")
            meta = {
                "id": request_id,
                "method": scope.get("method", ""),
                "path": scope.get("path", ""),
                "query_string": scope.get("query_string", b"").decode(
                    "utf-8", "replace"
                ),
                "remote_addr": client[0] if client else None,
                "started_at": started_wall,
                "duration_ms": (time.perf_counter() - start_perf) * 1000,
                "status_code": status_holder["code"],
                "exception": exc_repr,
            }
            self.store.save(meta, buf)


def install_fastapi(
    app: FastAPI,
    store: TraceStore,
    *,
    ignore_paths: list[str] | None = None,
    trace_roots: list[str] | None = None,
    capture_lines: bool = True,
    sample: Callable[[dict], bool] = lambda scope: True,
    max_events: int = 5000,
) -> None:

    if not store.dev_mode:
        return

    if ignore_paths is None:
        ignore_paths = []

    tracer = RequestTracer(
        trace_roots or ["."],
        capture_lines=capture_lines,
        max_events=max_events,
    )

    PROJECT_ROOT = Path(__file__).resolve().parents[1]
    html_path = PROJECT_ROOT / "ui" / "index.html"

    schema_status = False
    reserved_path = "/api/traces"
    ui_path = "/traces"

    router = create_trace_router(store, path=reserved_path, schema_status=schema_status)

    @app.get(ui_path, include_in_schema=schema_status)
    async def trace_ui():
        return FileResponse(html_path)

    app.include_router(router)

    print(
        "\n"
        "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
        "\033[1;36m  🔍 Traceveil\033[0m\n"
        "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
        f"\033[1;33m  APIs      \033[0m {reserved_path}/*\n"
        f"\033[1;32m  UI    \033[0m http://127.0.0.1:8000{ui_path}\n"
        f"\033[1;31m  ⚠  Add to .gitignore: \033[0m {store.db_path}\n"
        "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
    )

    # ASGITracingMiddleware wraps the WHOLE app, including the mounted
    # trace_app (see note above -- mounting doesn't exempt it). Without an
    # explicit exclusion here, every request to the trace viewer itself
    # would generate a pointless trace about the trace viewer. Adjust this
    # if your ASGITracingMiddleware's `sample` signature differs.

    user_sample = sample

    def sample_excluding_self(scope) -> bool:
        # Exclude TraceVeil's own paths and user-defined ignored paths from tracing.

        path = scope.get("path", "")
        if path.startswith(reserved_path) or path == ui_path or path in ignore_paths:
            return False
        return user_sample(scope)

    app.add_middleware(
        ASGITracingMiddleware,
        tracer=tracer,
        store=store,
        sample=sample_excluding_self,
    )


def create_trace_router(
    store: TraceStore, path: str, schema_status: bool = False
) -> APIRouter:
    router = APIRouter(prefix=path, tags=["traces"])

    @router.get("/", include_in_schema=schema_status)
    def list_traces(
        limit: int = 100,
        q: str = "",
    ):
        limit = min(limit, 500)

        with Session(store.engine) as session:
            query = session.query(Request)

            if q:
                pattern = f"%{q}%"

                query = query.filter(
                    (Request.path.like(pattern))
                    | (Request.method.like(pattern))
                    | (Request.id.like(pattern))
                )

            requests = query.order_by(Request.started_at.desc()).limit(limit).all()

            return [
                {
                    "id": request.id,
                    "method": request.method,
                    "path": request.path,
                    "query_string": request.query_string,
                    "remote_addr": request.remote_addr,
                    "started_at": request.started_at,
                    "duration_ms": request.duration_ms,
                    "status_code": request.status_code,
                    "exception": request.exception,
                    "event_count": request.event_count,
                    "truncated": request.truncated,
                }
                for request in requests
            ]

    @router.delete("/", include_in_schema=schema_status)
    def delete_all_traces():
        count = store.delete_all()
        return {"deleted": True, "count": count}

    @router.get("/{request_id}", include_in_schema=schema_status)
    def trace_detail(request_id: str):
        with Session(store.engine) as session:
            request = session.query(Request).filter(Request.id == request_id).first()

            if request is None:
                raise HTTPException(status_code=404, detail="trace not found")

            events = [
                {
                    "seq": event.seq,
                    "type": event.type,
                    "func": event.func,
                    "file": event.file,
                    "line": event.line,
                    "ts_ms": event.ts_ms,
                    "data": event.data,
                }
                for event in request.events
            ]

            return {
                "request": {
                    "id": request.id,
                    "method": request.method,
                    "path": request.path,
                    "query_string": request.query_string,
                    "remote_addr": request.remote_addr,
                    "started_at": request.started_at,
                    "duration_ms": request.duration_ms,
                    "status_code": request.status_code,
                    "exception": request.exception,
                    "event_count": request.event_count,
                    "truncated": request.truncated,
                },
                "events": events,
            }

    @router.delete("/{request_id}", include_in_schema=schema_status)
    def delete_trace(request_id: str):
        deleted = store.delete_trace(request_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Trace not found")
        return {"deleted": True, "request_id": request_id}

    return router
