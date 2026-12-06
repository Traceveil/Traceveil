from __future__ import annotations

import json
import threading
from datetime import datetime

from sqlalchemy import create_engine, delete, func, or_, select
from sqlalchemy.orm import Session

from traceveil.crypto import configure_encryption
from traceveil.models import Base, TraceEvent, TraceRequest


class TraceStore:
    def __init__(self, *, trace_encryption_key: str, database_url: str):
        """Initialize trace storage and configure encryption.
        Traceveil requires an encryption key to protect sensitive trace data at rest.
        Encrypted fields include request query strings, exceptions,
        and captured trace event data.

        The encryption key must be a 32-byte, URL-safe base64-encoded Fernet key.

        Instructions to generate `trace_encryption_key`:
            Generate a Fernet key with:

                python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

        Args:
            trace_encryption_key:
                A Fernet encryption key used to encrypt sensitive trace data at rest.
                This value is required.

            database_url:
                URL for the database.
        """
        self.db_url = database_url
        configure_encryption(trace_encryption_key)
        self.engine = None
        self._init_lock = threading.Lock()

    def _ensure_initialized(self) -> None:
        """Create the database tables if they do not exist."""
        if self.engine is not None:
            return

        with self._init_lock:
            # Double-check after acquiring the lock.
            if self.engine is not None:
                return

            try:
                engine = create_engine(
                    self.db_url,
                    connect_args={"check_same_thread": False}
                    if self.db_url.startswith("sqlite")
                    else {},
                )
            except ModuleNotFoundError as e:
                raise ImportError(
                    'PostgreSQL support needs extra packages. Install them with: pip install "traceveil-py[postgres]"'
                ) from e

            Base.metadata.create_all(engine)

            # Publish the fully initialized engine only after setup succeeds.
            self.engine = engine

    def save(self, meta: dict, buf) -> None:
        """Save a captured trace to the database."""
        self._ensure_initialized()

        with Session(self.engine) as session:
            request = TraceRequest(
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

    def get_requests(
        self, *, page: int = 1, per_page: int = 20, q: str | None = None
    ) -> tuple[list[TraceRequest], int]:
        """Return paginated requests, optionally filtered by search text."""

        self._ensure_initialized()

        with Session(self.engine) as session:
            statement = select(TraceRequest)

            if q:
                pattern = f"%{q}%"
                statement = statement.where(
                    or_(
                        TraceRequest.path.like(pattern),
                        TraceRequest.method.like(pattern),
                        TraceRequest.id.like(pattern),
                    )
                )

            total = (
                session.scalar(select(func.count()).select_from(statement.subquery()))
                or 0
            )

            requests = session.scalars(
                statement
                .order_by(TraceRequest.started_at.desc())
                .offset((page - 1) * per_page)
                .limit(per_page)
            ).all()

            return list(requests), total

    def get_request(self, request_id: str) -> TraceRequest | None:
        """Return a request by ID."""
        self._ensure_initialized()

        with Session(self.engine) as session:
            return session.get(TraceRequest, request_id)

    def get_events(self, request_id: str) -> list[TraceEvent]:
        """Return events for a request in sequence order."""
        self._ensure_initialized()

        with Session(self.engine) as session:
            statement = (
                select(TraceEvent)
                .where(TraceEvent.request_id == request_id)
                .order_by(TraceEvent.seq)
            )

            return list(session.scalars(statement))

    def delete_trace(self, request_id: str) -> bool:
        """Delete one request and its events."""
        self._ensure_initialized()

        with Session(self.engine) as session:
            request = session.get(TraceRequest, request_id)

            if request is None:
                return False

            session.execute(
                delete(TraceEvent).where(TraceEvent.request_id == request_id)
            )

            session.delete(request)
            session.commit()

            return True

    def delete_all(self) -> int:
        """Delete all requests and trace events."""
        self._ensure_initialized()

        with Session(self.engine) as session:
            session.execute(delete(TraceEvent))
            request_count = session.execute(delete(TraceRequest)).rowcount or 0  # type: ignore
            session.commit()
            return request_count
