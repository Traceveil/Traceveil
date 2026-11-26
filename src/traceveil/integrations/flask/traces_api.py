from __future__ import annotations

import json

from flask import Blueprint, Response, request
from pydantic import TypeAdapter

from traceveil.integrations.types import (
    DeleteAllTracesResponse,
    DeleteTraceResponse,
    TraceResponse,
    to_trace_detail,
    to_trace_response,
)
from traceveil.store import TraceStore

_trace_list = TypeAdapter(list[TraceResponse])


def _json(body: str, status: int = 200) -> Response:
    return Response(body, status=status, mimetype="application/json")


def _error(detail: str, status: int) -> Response:
    return _json(json.dumps({"detail": detail}), status)


def register_trace_routes(bp: Blueprint, store: TraceStore) -> None:
    """Add the trace API routes (``/api``, ``/api/<request_id>``) to ``bp``.

    The responses have the same JSON shape as the FastAPI integration, so the
    dashboard and exported trace files work with both.
    """

    def list_traces() -> Response:
        try:
            limit = int(request.args.get("limit", "100"))
        except ValueError:
            return _error("limit must be an integer", 422)

        if not 1 <= limit <= 500:
            return _error("limit must be between 1 and 500", 422)

        items = [
            to_trace_response(r)
            for r in store.get_requests(limit=limit, q=request.args.get("q", ""))
        ]
        return _json(_trace_list.dump_json(items).decode())

    def delete_all_traces() -> Response:
        return _json(
            DeleteAllTracesResponse(
                deleted=True, count=store.delete_all()
            ).model_dump_json()
        )

    def trace_detail(request_id: str) -> Response:
        trace = store.get_request(request_id)
        if trace is None:
            return _error("Trace not found", 404)

        return _json(
            to_trace_detail(trace, store.get_events(request_id)).model_dump_json()
        )

    def delete_trace(request_id: str) -> Response:
        if not store.delete_trace(request_id):
            return _error("Trace not found", 404)
        return _json(
            DeleteTraceResponse(deleted=True, request_id=request_id).model_dump_json()
        )

    rules = [
        ("/api", "list_traces", list_traces, ["GET"]),
        ("/api", "delete_all_traces", delete_all_traces, ["DELETE"]),
        ("/api/<request_id>", "trace_detail", trace_detail, ["GET"]),
        ("/api/<request_id>", "delete_trace", delete_trace, ["DELETE"]),
    ]

    for rule, endpoint, view, methods in rules:
        bp.add_url_rule(rule, endpoint, view, methods=methods, strict_slashes=False)
