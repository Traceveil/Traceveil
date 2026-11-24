from __future__ import annotations

from datetime import datetime

from flask import Blueprint, abort, request
from pydantic import BaseModel

from traceveil.models import TraceRequest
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
        self.blueprint = Blueprint(
            "traceveil_api",
            __name__,
        )
        self._register_routes()

    @staticmethod
    def _prepare_trace_response(
        request: TraceRequest,
    ) -> TraceResponse:
        return TraceResponse(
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

    def _register_routes(self):

        @self.blueprint.get("")
        def list_traces():
            limit = request.args.get("limit", default=100, type=int)
            q = request.args.get("q", default="")

            if limit is None or not 1 <= limit <= 500:
                abort(400, description="limit must be between 1 and 500")

            requests = self.store.get_requests(
                limit=limit,
                q=q,
            )

            return [
                self._prepare_trace_response(item).model_dump(mode="json")
                for item in requests
            ]

        @self.blueprint.delete("")
        def delete_all_traces():
            count = self.store.delete_all()

            return DeleteAllTracesResponse(
                deleted=True,
                count=count,
            ).model_dump(mode="json")

        @self.blueprint.get("/<request_id>")
        def trace_detail(request_id: str):
            item = self.store.get_request(request_id)

            if item is None:
                abort(404, description="Trace not found")

            events = self.store.get_events(request_id)

            return TraceDetailResponse(
                request=self._prepare_trace_response(item),
                events=[
                    TraceEventData(
                        seq=event.seq,
                        type=event.type,
                        func=event.func,
                        file=event.file,
                        line=event.line,
                        ts_ms=event.ts_ms,
                        data=event.data,
                    )
                    for event in events
                ],
            ).model_dump(mode="json")

        @self.blueprint.delete("/<request_id>")
        def delete_trace(request_id: str):
            deleted = self.store.delete_trace(request_id)

            if not deleted:
                abort(404, description="Trace not found")

            return DeleteTraceResponse(
                deleted=True,
                request_id=request_id,
            ).model_dump(mode="json")
