from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from traceveil.crypto import EncryptedText


class Base(DeclarativeBase):
    pass


class TraceRequest(Base):
    __tablename__ = "requests"

    # id, method, path must stay plaintext;
    # all three are filtered with .like() in list_traces()
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    method: Mapped[str] = mapped_column(String(20))
    path: Mapped[str] = mapped_column(String(2048))

    query_string: Mapped[str] = mapped_column(EncryptedText, default="")
    remote_addr: Mapped[str | None] = mapped_column(String(255))
    started_at: Mapped[datetime] = mapped_column(DateTime)
    duration_ms: Mapped[float] = mapped_column(Float)
    status_code: Mapped[int | None] = mapped_column(Integer)
    exception: Mapped[str | None] = mapped_column(EncryptedText)
    event_count: Mapped[int] = mapped_column(Integer, default=0)
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)

    events: Mapped[list[TraceEvent]] = relationship(
        back_populates="request",
        cascade="all, delete-orphan",
        order_by="TraceEvent.seq",
    )


class TraceEvent(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)

    request_id: Mapped[str] = mapped_column(ForeignKey("requests.id"), index=True)

    seq: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(20))
    func: Mapped[str] = mapped_column(String(255))
    file: Mapped[str] = mapped_column(Text)
    line: Mapped[int] = mapped_column(Integer)
    ts_ms: Mapped[float] = mapped_column(Float)
    data: Mapped[str] = mapped_column(EncryptedText)

    request: Mapped[TraceRequest] = relationship(
        back_populates="events",
    )
