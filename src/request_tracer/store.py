from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from request_tracer.models import Base, Request, TraceEvent


class TraceStore:
    def __init__(
        self,
        ignore_paths: list[str | None],
        database_url: str = "sqlite:///traces.db",
        dev_mode: bool = False,
    ):
        self.dev_mode = dev_mode
        if self.dev_mode:
            self.ignore_paths = ignore_paths or []
            self.engine = create_engine(
                database_url,
                connect_args={"check_same_thread": False}
                if database_url.startswith("sqlite")
                else {},
            )

            Base.metadata.create_all(self.engine)

    def save(self, meta: dict, buf) -> None:

        if (
            meta["path"].startswith("/api/traces")
            or meta["path"] == "/trace-ui"
            or meta["path"] in self.ignore_paths
        ):
            return

        with Session(self.engine) as session:
            request = Request(
                id=meta["id"],
                method=meta["method"],
                path=meta["path"],
                query_string=meta["query_string"],
                remote_addr=meta["remote_addr"],
                started_at=datetime.fromisoformat(meta["started_at"]),
                duration_ms=meta["duration_ms"],
                status_code=meta["status_code"],
                exception=meta.get("exception"),
                event_count=len(buf.events),
                truncated=buf.truncated,
            )

            session.add(request)

            for event in buf.events:
                session.add(
                    TraceEvent(
                        request_id=buf.request_id,
                        seq=event["seq"],
                        type=event["type"],
                        func=event["func"],
                        file=event["file"],
                        line=event["line"],
                        ts_ms=event["ts_ms"],
                        data=json.dumps(event["data"]),
                    )
                )

            session.commit()

    def get_requests(self, limit: int = 100) -> list[Request]:
        with Session(self.engine) as session:
            statement = select(Request).order_by(Request.started_at.desc()).limit(limit)

            return list(session.scalars(statement))

    def get_events(self, request_id: str) -> list[TraceEvent]:
        with Session(self.engine) as session:
            statement = (
                select(TraceEvent)
                .where(TraceEvent.request_id == request_id)
                .order_by(TraceEvent.seq)
            )

            return list(session.scalars(statement))

    def delete_trace(self, request_id: str) -> bool:
        """Delete one request and all of its events."""
        with Session(self.engine) as session:
            request = session.get(Request, request_id)

            if request is None:
                return False

            session.execute(
                delete(TraceEvent).where(TraceEvent.request_id == request_id)
            )

            session.delete(request)
            session.commit()

            return True

    def delete_all(self) -> int:
        """Delete all requests and all trace events."""
        with Session(self.engine) as session:
            event_count = session.query(TraceEvent).delete(synchronize_session=False)

            request_count = session.query(Request).delete(synchronize_session=False)

            session.commit()

            return request_count
