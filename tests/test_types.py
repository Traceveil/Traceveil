from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from traceveil.types import (
    DeleteAllTracesResponse,
    DeleteTraceResponse,
    PaginatedTraceResponse,
    TraceDetailResponse,
    TraceEventData,
    TraceResponse,
)


def test_trace_event_data_accepts_valid_payload():
    payload = {
        "seq": 1,
        "type": "log",
        "func": "fetch_user",
        "file": "auth.py",
        "line": 42,
        "ts_ms": 1718210400.123,
        "data": '{"user_id": 10}',
    }

    event = TraceEventData(**payload)

    assert event.seq == 1
    assert event.line == 42
    assert event.ts_ms == 1718210400.123


def test_trace_event_data_rejects_invalid_types():
    with pytest.raises(ValidationError) as exc_info:
        TraceEventData(
            seq="not-an-int",  # Invalid type (non-coercible string) # type: ignore
            type="log",
            func="fetch",
            file="main.py",
            line=12,
            ts_ms="not-a-float",  # Invalid type # type: ignore
            data="{}",
        )

    errors = exc_info.value.errors()
    assert len(errors) == 2  # Error on seq and ts_ms


@pytest.mark.parametrize(
    "remote_addr,status_code,exception",
    [
        ("127.0.0.1", 200, None),
        (None, None, "ValueError: Missing field"),  # Tests Optional / Union types
    ],
)
def test_trace_response_accepts_valid_and_optional_fields(
    remote_addr, status_code, exception
):
    payload = {
        "id": "req_abc123",
        "method": "POST",
        "path": "/api/v1/users",
        "query_string": "include_details=true",
        "remote_addr": remote_addr,
        "started_at": "2026-09-10T23:15:00Z",  # Pydantic coerces strings to datetime
        "duration_ms": 14.5,
        "status_code": status_code,
        "exception": exception,
        "event_count": 2,
        "truncated": False,
    }
    response = TraceResponse(**payload)

    assert isinstance(response.started_at, datetime)
    assert response.remote_addr == remote_addr
    assert response.status_code == status_code
    assert response.exception == exception


def test_trace_response_rejects_missing_required_fields():
    # 'id' and 'started_at' are omitted here
    incomplete_payload = {
        "method": "GET",
        "path": "/index",
        "query_string": "",
        "remote_addr": None,
        "duration_ms": 5.0,
        "status_code": 200,
        "exception": None,
        "event_count": 0,
        "truncated": False,
    }
    with pytest.raises(ValidationError) as exc_info:
        TraceResponse(**incomplete_payload)

    errors = [err["loc"][0] for err in exc_info.value.errors()]
    assert "id" in errors
    assert "started_at" in errors


def test_trace_detail_response_parses_request_and_events():
    payload = {
        "request": {
            "id": "req_001",
            "method": "GET",
            "path": "/health",
            "query_string": "",
            "remote_addr": None,
            "started_at": "2026-09-10T23:15:00Z",
            "duration_ms": 1.2,
            "status_code": 200,
            "exception": None,
            "event_count": 1,
            "truncated": False,
        },
        "events": [
            {
                "seq": 0,
                "type": "span",
                "func": "check_db",
                "file": "health.py",
                "line": 10,
                "ts_ms": 1718210400.0,
                "data": "ok",
            }
        ],
    }
    detail = TraceDetailResponse(**payload)
    assert len(detail.events) == 1
    assert detail.request.id == "req_001"
    assert isinstance(detail.events[0], TraceEventData)


def test_delete_all_traces_response_parses_payload():
    response = DeleteAllTracesResponse(deleted=True, count=150)
    assert response.deleted is True
    assert response.count == 150


def test_delete_trace_response_parses_payload():
    response = DeleteTraceResponse(deleted=False, request_id="req_123")
    assert response.deleted is False
    assert response.request_id == "req_123"


def test_paginated_trace_response_accepts_valid_payload():
    payload = {
        "items": [
            {
                "id": "req_001",
                "method": "GET",
                "path": "/users",
                "query_string": "",
                "remote_addr": "127.0.0.1",
                "started_at": "2026-09-10T23:15:00Z",
                "duration_ms": 12.5,
                "status_code": 200,
                "exception": None,
                "event_count": 2,
                "truncated": False,
            }
        ],
        "total": 85,
        "page": 2,
        "per_page": 20,
        "total_pages": 5,
        "next_page": "/api?page=3&per_page=20",
        "previous_page": "/api?page=1&per_page=20",
    }

    response = PaginatedTraceResponse(**payload)

    assert len(response.items) == 1
    assert isinstance(response.items[0], TraceResponse)
    assert response.items[0].id == "req_001"
    assert response.total == 85
    assert response.page == 2
    assert response.per_page == 20
    assert response.total_pages == 5
    assert response.next_page == "/api?page=3&per_page=20"


def test_paginated_trace_response_accepts_empty_results():
    response = PaginatedTraceResponse(
        items=[],
        total=0,
        page=1,
        per_page=20,
        total_pages=0,
        next_page=None,
    )

    assert response.items == []
    assert response.total == 0
    assert response.total_pages == 0
    assert response.next_page is None


def test_paginated_trace_response_accepts_last_page_without_next_page():
    response = PaginatedTraceResponse(
        items=[],
        total=40,
        page=2,
        per_page=20,
        total_pages=2,
        next_page=None,
    )

    assert response.page == 2
    assert response.next_page is None


def test_paginated_trace_response_rejects_invalid_types():
    with pytest.raises(ValidationError) as exc_info:
        PaginatedTraceResponse(
            items="not-a-list",  # type: ignore
            total="invalid",  # type: ignore
            page=1,
            per_page=20,
            total_pages=2,
            next_page=None,
        )

    errors = [error["loc"][0] for error in exc_info.value.errors()]

    assert "items" in errors
    assert "total" in errors


def test_paginated_trace_response_rejects_missing_required_fields():
    with pytest.raises(ValidationError) as exc_info:
        PaginatedTraceResponse(
            items=[],
            total=85,
            page=2,
            # per_page and total_pages are missing
            next_page=None,
        )  # type: ignore

    errors = [error["loc"][0] for error in exc_info.value.errors()]

    assert "per_page" in errors
    assert "total_pages" in errors
