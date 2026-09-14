from __future__ import annotations

from datetime import datetime
from typing import get_type_hints

from sqlalchemy import (
    Boolean,
    DateTime,
    Engine,
    Float,
    Integer,
    String,
    Text,
    create_engine,
    inspect,
)
from sqlalchemy.orm import Mapped, Session

from traceveil.crypto import EncryptedText, configure_encryption
from traceveil.models import Base, TraceEvent, TraceRequest

FERNET_KEY = "YJn3FCIidvqyJAxguT6bS6_aF4Stw2ndKlJemLk-ltA="


def _make_request() -> TraceRequest:
    return TraceRequest(
        id="req-1",
        method="GET",
        path="/items",
        query_string="token=secret",
        remote_addr="127.0.0.1",
        started_at=datetime.fromisoformat("2026-08-27T10:00:00"),
        duration_ms=10.5,
        status_code=200,
        exception=None,
        event_count=2,
        truncated=False,
        events=[
            TraceEvent(
                seq=2,
                type="line",
                func="handler",
                file="app.py",
                line=12,
                ts_ms=2.0,
                data='{"second": true}',
            ),
            TraceEvent(
                seq=1,
                type="line",
                func="handler",
                file="app.py",
                line=11,
                ts_ms=1.0,
                data='{"first": true}',
            ),
        ],
    )


def _make_engine() -> Engine:
    engine = create_engine("sqlite:///:memory:")
    configure_encryption(FERNET_KEY)
    Base.metadata.create_all(engine)
    return engine


def test_models_define_expected_tables_and_columns():
    engine = _make_engine()
    inspector = inspect(engine)

    assert set(inspector.get_table_names()) == {"events", "requests"}
    assert {column["name"] for column in inspector.get_columns("requests")} == {
        "id",
        "method",
        "path",
        "query_string",
        "remote_addr",
        "started_at",
        "duration_ms",
        "status_code",
        "exception",
        "event_count",
        "truncated",
    }
    assert {column["name"] for column in inspector.get_columns("events")} == {
        "id",
        "request_id",
        "seq",
        "type",
        "func",
        "file",
        "line",
        "ts_ms",
        "data",
    }


def test_models_define_expected_python_types():
    request_types = get_type_hints(TraceRequest)
    event_types = get_type_hints(TraceEvent)

    # Request
    assert request_types["id"] == Mapped[str]
    assert request_types["method"] == Mapped[str]
    assert request_types["path"] == Mapped[str]
    assert request_types["query_string"] == Mapped[str]
    assert request_types["remote_addr"] == Mapped[str | None]
    assert request_types["started_at"] == Mapped[datetime]
    assert request_types["duration_ms"] == Mapped[float]
    assert request_types["status_code"] == Mapped[int | None]
    assert request_types["exception"] == Mapped[str | None]
    assert request_types["event_count"] == Mapped[int]
    assert request_types["truncated"] == Mapped[bool]
    assert request_types["events"] == Mapped[list[TraceEvent]]

    # TraceEvent
    assert event_types["id"] == Mapped[int]
    assert event_types["request_id"] == Mapped[str]
    assert event_types["seq"] == Mapped[int]
    assert event_types["type"] == Mapped[str]
    assert event_types["func"] == Mapped[str]
    assert event_types["file"] == Mapped[str]
    assert event_types["line"] == Mapped[int]
    assert event_types["ts_ms"] == Mapped[float]
    assert event_types["data"] == Mapped[str]
    assert event_types["request"] == Mapped[TraceRequest]


def test_models_define_expected_sqlalchemy_types():
    request_columns = TraceRequest.__table__.columns
    event_columns = TraceEvent.__table__.columns

    # Request
    assert isinstance(request_columns["id"].type, String)
    assert request_columns["id"].type.length == 36

    assert isinstance(request_columns["method"].type, String)
    assert request_columns["method"].type.length == 20

    assert isinstance(request_columns["path"].type, String)
    assert request_columns["path"].type.length == 2048

    assert isinstance(request_columns["query_string"].type, EncryptedText)
    assert request_columns["query_string"].default.arg == ""

    assert isinstance(request_columns["remote_addr"].type, String)
    assert request_columns["remote_addr"].type.length == 255

    assert isinstance(request_columns["started_at"].type, DateTime)
    assert isinstance(request_columns["duration_ms"].type, Float)
    assert isinstance(request_columns["status_code"].type, Integer)
    assert isinstance(request_columns["exception"].type, EncryptedText)

    assert isinstance(request_columns["event_count"].type, Integer)
    assert request_columns["event_count"].default.arg == 0

    assert isinstance(request_columns["truncated"].type, Boolean)
    assert request_columns["truncated"].default.arg is False

    # TraceEvent
    assert isinstance(event_columns["id"].type, Integer)
    assert isinstance(event_columns["request_id"].type, String)
    assert isinstance(event_columns["seq"].type, Integer)

    assert isinstance(event_columns["type"].type, String)
    assert event_columns["type"].type.length == 20

    assert isinstance(event_columns["func"].type, String)
    assert event_columns["func"].type.length == 255

    assert isinstance(event_columns["file"].type, Text)
    assert isinstance(event_columns["line"].type, Integer)
    assert isinstance(event_columns["ts_ms"].type, Float)
    assert isinstance(event_columns["data"].type, EncryptedText)


def test_request_event_relationship_orders_by_sequence():
    request = _make_request()
    engine = _make_engine()

    with Session(engine) as session:
        session.add(request)
        session.commit()

    with Session(engine) as session:
        request: TraceRequest | None = session.get(TraceRequest, "req-1")

        assert request is not None
        assert [event.seq for event in request.events] == [1, 2]
        assert request.events[0].request is request


def test_request_delete_cascades_to_events():
    request = _make_request()
    engine = _make_engine()

    with Session(engine) as session:
        session.add(request)
        session.commit()

    with Session(engine) as session:
        request: TraceRequest = session.get(TraceRequest, "req-1")
        session.delete(request)
        session.commit()

    with Session(engine) as session:
        assert session.get(TraceRequest, "req-1") is None
        assert session.query(TraceEvent).count() == 0
