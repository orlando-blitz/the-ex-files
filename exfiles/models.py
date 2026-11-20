"""Database models.

Decisions are append-only: a new decision never overwrites an old one, so the full
history of who decided what, and when, is always available for the appraisal report.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True)
    display_name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(300))
    # reviewer: triage; approver: also signs off exports; admin: also manages users/collections
    role: Mapped[str] = mapped_column(String(20), default="reviewer")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Collection(Base):
    __tablename__ = "collections"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    source_path: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ingested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="new")  # new / ingesting / ready / error
    status_message: Mapped[str] = mapped_column(Text, default="")
    files: Mapped[list["FileRecord"]] = relationship(back_populates="collection")


class FileRecord(Base):
    __tablename__ = "files"
    id: Mapped[int] = mapped_column(primary_key=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("collections.id"), index=True)
    rel_path: Mapped[str] = mapped_column(Text)
    folder: Mapped[str] = mapped_column(Text, index=True)   # rel_path's parent, "" for top level
    top_folder: Mapped[str] = mapped_column(Text, index=True)  # first path component, e.g. one CD
    name: Mapped[str] = mapped_column(Text)
    extension: Mapped[str] = mapped_column(String(40), default="")
    size: Mapped[int] = mapped_column(BigInteger)
    mtime: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    md5: Mapped[str] = mapped_column(String(32))
    mime: Mapped[str] = mapped_column(String(200), default="application/octet-stream")
    format_id: Mapped[str] = mapped_column(String(100), default="")   # e.g. PRONOM PUID
    format_name: Mapped[str] = mapped_column(String(300), default="")
    kind: Mapped[str] = mapped_column(String(20), default="other")    # image/pdf/audio/video/text/office/other
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("files.id"), nullable=True)
    flags: Mapped[str] = mapped_column(Text, default="")  # comma-separated Round 0 reasons
    thumb: Mapped[str | None] = mapped_column(Text, nullable=True)    # path relative to derivatives dir
    preview: Mapped[str | None] = mapped_column(Text, nullable=True)  # e.g. PDF converted from Office
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_source: Mapped[str | None] = mapped_column(String(20), nullable=True)  # embedded / ocr
    # Workflow position, recomputed from decisions (see triage.recompute):
    # reached = highest round the file has become eligible for (0 = flagged, awaiting Round 0 review)
    # state   = pending (awaiting a decision in `reached`), discarded (at `reached`), kept (passed all rounds)
    reached: Mapped[int] = mapped_column(Integer, default=0, index=True)
    state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    collection: Mapped[Collection] = relationship(back_populates="files")

    @property
    def flag_list(self) -> list[str]:
        return [f for f in self.flags.split(",") if f]

    __table_args__ = (Index("ix_files_coll_path", "collection_id", "rel_path", unique=True),)


class Decision(Base):
    __tablename__ = "decisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    uid: Mapped[str | None] = mapped_column(String(36), unique=True, nullable=True)  # id in the shared log
    file_id: Mapped[int] = mapped_column(ForeignKey("files.id"), index=True)
    round: Mapped[int] = mapped_column(Integer)  # 0 = automatic flag review
    decision: Mapped[str] = mapped_column(String(20))  # keep / maybe / discard
    note: Mapped[str] = mapped_column(Text, default="")
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    bulk: Mapped[bool] = mapped_column(Boolean, default=False)
    batch: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)  # decided together
    undone: Mapped[bool] = mapped_column(Boolean, default=False)  # reversed with Undo (kept for history)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    user: Mapped[User] = relationship()

    __table_args__ = (Index("ix_decisions_file_round", "file_id", "round", "id"),)


class AuditEvent(Base):
    """Non-decision actions: logins, ingests, user changes, exports."""

    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    action: Mapped[str] = mapped_column(String(50))
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
