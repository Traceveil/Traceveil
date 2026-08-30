from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from traceveil.models import Request
from traceveil.store import TraceStore


class TraceEventData(BaseModel):
    seq: int
    type: str
    func: str
    file: str
    line: int
    ts_ms: float
    data: str


class TraceResponse(BaseModel):
    id: str
    method: str
    path: str
    query_string: str
    remote_addr: str | None
    started_at: datetime
    duration_ms: float
    status_code: int | None
    exception: str | None
    event_count: int
    truncated: bool


class TraceDetailResponse(BaseModel):
    request: TraceResponse
    events: list[TraceEventData]


class DeleteAllTracesResponse(BaseModel):
    deleted: bool
    count: int


class DeleteTraceResponse(BaseModel):
    deleted: bool
    request_id: str


class TraceveilAPI:
    def __init__(self, *, store: TraceStore) -> None:
        self.store = store
        self.router = APIRouter()
        self._register_routes()

    def _register_routes(self) -> None:
        self.router.add_api_route(
            "",
            endpoint=self.list_traces,
            methods=["GET"],
            response_model=list[TraceResponse],
            summary="List captured traces",
            description=(
                "Return captured request traces ordered by start time. "
                "Results can be limited and filtered by request ID, HTTP method, "
                "or request path."
            ),
        )

        self.router.add_api_route(
            "",
            endpoint=self.delete_all_traces,
            methods=["DELETE"],
            response_model=DeleteAllTracesResponse,
            summary="Delete all traces",
            description=(
                "Delete all captured request traces from the Traceveil store."
            ),
        )

        self.router.add_api_route(
            "/{request_id}",
            endpoint=self.trace_detail,
            response_model=TraceDetailResponse,
            methods=["GET"],
            summary="Get trace details",
            description=(
                "Return detailed information about a captured request, including "
                "its execution events."
            ),
        )

        self.router.add_api_route(
            "/{request_id}",
            response_model=DeleteTraceResponse,
            endpoint=self.delete_trace,
            methods=["DELETE"],
            summary="Delete a trace",
            description="Delete a single captured request trace by its ID.",
        )

    def list_traces(self, limit: int = 100, q: str = "") -> list[TraceResponse]:
        """Return a list of captured request traces."""
        limit = min(limit, 500)

        with Session(self.store.engine) as session:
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
                TraceResponse(
                    id=request.id,
                    method=request.method,
                    path=request.path,
                    query_string=request.query_string,
                    remote_addr=request.remote_addr,
                    started_at=request.started_at,
                    duration_ms=request.duration_ms,
                    status_code=request.status_code,
                    exception=request.exception,
                    event_count=request.event_count,
                    truncated=request.truncated,
                )
                for request in requests
            ]

    def delete_all_traces(self) -> DeleteAllTracesResponse:
        """Delete all captured request traces."""
        count = self.store.delete_all()

        return DeleteAllTracesResponse(deleted=True, count=count)

    def trace_detail(self, request_id: str) -> TraceDetailResponse:
        """Return detailed information for a captured request trace."""
        with Session(self.store.engine) as session:
            request = session.query(Request).filter(Request.id == request_id).first()

            if request is None:
                raise HTTPException(
                    status_code=404,
                    detail="Trace not found",
                )

            events = [
                TraceEventData(
                    seq=event.seq,
                    type=event.type,
                    func=event.func,
                    file=event.file,
                    line=event.line,
                    ts_ms=event.ts_ms,
                    data=event.data,
                )
                for event in request.events
            ]

            return TraceDetailResponse(
                request=TraceResponse(
                    id=request.id,
                    method=request.method,
                    path=request.path,
                    query_string=request.query_string,
                    remote_addr=request.remote_addr,
                    started_at=request.started_at,
                    duration_ms=request.duration_ms,
                    status_code=request.status_code,
                    exception=request.exception,
                    event_count=request.event_count,
                    truncated=request.truncated,
                ),
                events=events,
            )

    def delete_trace(self, request_id: str) -> DeleteTraceResponse:
        """Delete a captured request trace by ID."""
        deleted = self.store.delete_trace(request_id)

        if not deleted:
            raise HTTPException(
                status_code=404,
                detail="Trace not found",
            )

        return DeleteTraceResponse(deleted=True, request_id=request_id)
