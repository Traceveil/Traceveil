from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from traceveil.store import TraceStore
from traceveil.types import (
    DeleteAllTracesResponse,
    DeleteTraceResponse,
    PaginatedTraceResponse,
    TraceDetailResponse,
    to_paginated_trace_response,
    to_trace_detail,
)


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
            response_model=PaginatedTraceResponse,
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
            description="Delete all captured request traces from the Traceveil store.",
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
            endpoint=self.delete_trace,
            response_model=DeleteTraceResponse,
            methods=["DELETE"],
            summary="Delete a trace",
            description="Delete a single captured request trace by its ID.",
        )

    def list_traces(
        self,
        request: Request,
        page: int = Query(default=1, ge=1),
        per_page: int = Query(default=20, ge=1, le=100),
        q: str | None = Query(default=None),
    ) -> PaginatedTraceResponse:
        """Return paginated captured request traces."""
        return to_paginated_trace_response(
            store=self.store, page=page, per_page=per_page, q=q, path=request.url.path
        )

    def delete_all_traces(self) -> DeleteAllTracesResponse:
        """Delete all captured request traces."""
        count = self.store.delete_all()

        return DeleteAllTracesResponse(deleted=True, count=count)

    def trace_detail(self, request_id: str) -> TraceDetailResponse:
        """Return detailed information for a captured request trace."""
        request = self.store.get_request(request_id)

        if request is None:
            raise HTTPException(
                status_code=404,
                detail="Trace not found",
            )

        events = self.store.get_events(request_id)

        return to_trace_detail(request=request, events=events)

    def delete_trace(self, request_id: str) -> DeleteTraceResponse:
        """Delete a captured request trace by ID."""
        deleted = self.store.delete_trace(request_id)

        if not deleted:
            raise HTTPException(
                status_code=404,
                detail="Trace not found",
            )

        return DeleteTraceResponse(deleted=True, request_id=request_id)
