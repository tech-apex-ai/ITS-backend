"""Cross-cutting operational tables: transactional outbox and durable job records.

Persistence only. The outbox relay, the Valkey broker and the Celery workers that
will use these tables are later tasks.

outbox_events
    Written in the SAME transaction as the business change it announces, so an event
    exists if and only if that change committed. A future relay reads committed
    `pending` rows (oldest first, via ix_outbox_pending), publishes them, then marks
    them `sent` (with sent_at) or counts the attempt and, after the retry budget,
    `failed`. Delivery is at-least-once: a crash between publish and the status update
    republishes the event, so consumers must be idempotent (dedupe on the event id).

jobs
    The durable record of a long-running operation (status, attempts, error, result).
    PostgreSQL keeps the record; Valkey will only carry transient queue messages;
    Celery will only execute the work.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.columns import (
    CreatedAt,
    DbUpdatedAt,
    JsonObject,
    UUIDPk,
    json_object,
    not_blank,
    one_of,
)
from app.core.db import Base


class OutboxStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class OutboxEvent(Base):
    __tablename__ = "outbox_events"

    id: Mapped[UUIDPk]  # also the idempotency key for consumers
    type: Mapped[str] = mapped_column(String(50))  # e.g. "KGPublished"
    # Identifiers and event metadata, not full snapshots or sensitive data.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(10), server_default=text("'pending'"))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_at: Mapped[CreatedAt]
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(one_of("status", OutboxStatus), name="status"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint(json_object("payload"), name="payload_object"),
        CheckConstraint(not_blank("type"), name="type_not_blank"),
        # sent_at is set exactly when the event was sent.
        CheckConstraint("(status = 'sent') = (sent_at IS NOT NULL)", name="sent_at_matches_status"),
        # Only pending rows are indexed: the relay's "oldest pending first" query stays
        # fast however many events were already processed.
        Index("ix_outbox_pending", "created_at", postgresql_where=text("status = 'pending'")),
    )


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[UUIDPk]
    type: Mapped[str] = mapped_column(String(50))  # e.g. "kg_projection"
    params: Mapped[JsonObject]
    status: Mapped[str] = mapped_column(String(10), server_default=text("'queued'"))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    error: Mapped[str | None] = mapped_column(Text)
    # Generic reference to whatever the job produced; no FK (no result ownership model).
    result_id: Mapped[uuid.UUID | None] = mapped_column()
    # Plain UUID until the authentication task creates users (then: FK to users.id).
    created_by: Mapped[uuid.UUID] = mapped_column()
    created_at: Mapped[CreatedAt]
    # Maintained by the set_updated_at() trigger on every UPDATE (see the migration).
    updated_at: Mapped[DbUpdatedAt]

    __table_args__ = (
        CheckConstraint(one_of("status", JobStatus), name="status"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint(json_object("params"), name="params_object"),
        CheckConstraint(not_blank("type"), name="type_not_blank"),
        Index("ix_jobs_creator_status", "created_by", "status"),
    )
