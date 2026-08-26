from __future__ import annotations

import os

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from request_tracer.middleware import ASGITracingMiddleware
from request_tracer.models import Request
from request_tracer.store import TraceStore
from request_tracer.tracer import RequestTracer


def install_fastapi(
    app: FastAPI,
    store: TraceStore,
    trace_roots=None,
    capture_lines: bool = True,
    sample=lambda scope: True,
    max_events: int = 5000,
):
    if store.dev_mode == False:
        return

    tracer = RequestTracer(
        trace_roots or ["."],
        capture_lines=capture_lines,
        max_events=max_events,
    )

    current_dir = os.path.dirname(os.path.abspath(__file__))
    html_path = os.path.join(current_dir, "trace_ui", "index.html")

    schema_status = False
    reserved_path = "/api/traces"

    router = create_trace_router(store, path=reserved_path, schema_status=schema_status)

    @app.get("/trace-ui", include_in_schema=schema_status)
    async def trace_ui():
        return FileResponse(html_path)

    print(
        "\n"
        "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
        "\033[1;36m  🔍 Request Tracer\033[0m\n"
        "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
        f"\033[1;33m  Trace APIs      \033[0m {reserved_path}/*\n"
        f"\033[1;32m  Trace Viewer   \033[0m http://127.0.0.1:8000/trace-ui\n"
        f"\033[1;35m  OpenAPI Schema  \033[0m {schema_status}\n"
        "\033[1;36m━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\033[0m\n"
    )
    app.include_router(router)

    app.add_middleware(
        ASGITracingMiddleware,
        tracer=tracer,
        store=store,
        sample=sample,
    )

    return tracer


def create_trace_router(
    store: TraceStore, path: str = "/api/traces", schema_status: bool = False
) -> APIRouter:
    router = APIRouter(prefix=path, tags=["traces"])

    @router.get("", include_in_schema=schema_status)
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

    @router.delete("", include_in_schema=schema_status)
    def delete_all_traces():
        count = store.delete_all()

        return {
            "deleted": True,
            "count": count,
        }

    @router.get("/{request_id}", include_in_schema=schema_status)
    def trace_detail(request_id: str):
        with Session(store.engine) as session:
            request = session.query(Request).filter(Request.id == request_id).first()

            if request is None:
                raise HTTPException(
                    status_code=404,
                    detail="trace not found",
                )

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
            raise HTTPException(
                status_code=404,
                detail="Trace not found",
            )

        return {
            "deleted": True,
            "request_id": request_id,
        }

    return router
