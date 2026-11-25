from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from traceveil.models import TraceRequest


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


def to_trace_response(request: TraceRequest) -> TraceResponse:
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


def to_trace_detail(
    request: TraceRequest, events: Sequence[Any]
) -> TraceDetailResponse:
    return TraceDetailResponse(
        request=to_trace_response(request),
        events=[
            TraceEventData(
                seq=e.seq,
                type=e.type,
                func=e.func,
                file=e.file,
                line=e.line,
                ts_ms=e.ts_ms,
                data=e.data,
            )
            for e in events
        ],
    )
