from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from pydantic import BaseModel, Field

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


class PaginatedTraceResponse(BaseModel):
    items: list[TraceResponse]
    total: int = Field(description="The total number of available records, e.g., 100")
    page: int
    per_page: int
    total_pages: int = Field(description="The total number of pages, e.g., 5")
    next_page: str | None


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


def to_paginated_trace_response(
    *, store: TraceStore, path: str, per_page: int, page: int, q: str | None = None
) -> PaginatedTraceResponse:

    traces, total = store.get_requests(page=page, per_page=per_page, q=q)

    total_pages = math.ceil(total / per_page)

    def build_page_url(target_page: int) -> str:
        params: dict[str, str | int] = {
            "page": target_page,
            "per_page": per_page,
        }

        if q:
            params["q"] = q.strip()

        return f"{path}?{urlencode(params)}"

    return PaginatedTraceResponse(
        items=[to_trace_response(trace) for trace in traces],
        total=total,
        page=page,
        per_page=per_page,
        total_pages=total_pages,
        next_page=(build_page_url(page + 1) if page < total_pages else None),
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
