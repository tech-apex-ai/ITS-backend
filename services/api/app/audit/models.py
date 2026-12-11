"""audit_log: who did what to which entity, and when, across the whole ITS.

Generic on purpose: `target_type` + `target_id` identify any entity (a KG draft, a
curriculum record, a learning path, a job ...), so this module depends on no feature
module.

Append-only: PostgreSQL triggers (created in the migration, not visible to
SQLAlchemy) reject UPDATE, DELETE and TRUNCATE. The table owner or a superuser can
still disable or drop those triggers, so this is strong protection against
application bugs and ordinary misuse, not a tamper-proof ledger.

Never put passwords, tokens or other secrets in `details`.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Identity,
    Index,
    Integer,
    String,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.columns import json_object, not_blank, one_of
from app.core.db import Base


class ActorType(StrEnum):
    USER = "user"
    AI_AGENT = "ai_agent"
    SYSTEM = "system"


class AuditLog(Base):
    __tablename__ = "audit_log"

    # Identity gives a unique, increasing id per INSERT. It is NOT commit order: under
    # concurrent transactions a lower id can commit after a higher one.
    id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    # NULL for actors without an identity (e.g. a system job). Not a users FK: an actor
    # may be a user, an AI agent or the system (see docs/STEP_07_...md, section 16).
    actor_id: Mapped[uuid.UUID | None] = mapped_column()
    actor_type: Mapped[str] = mapped_column(String(10))
    action: Mapped[str] = mapped_column(String(50))  # e.g. "kg_version.approved"
    target_type: Mapped[str] = mapped_column(String(30))  # e.g. "kg_version"
    target_id: Mapped[uuid.UUID] = mapped_column()
    version: Mapped[int | None] = mapped_column(Integer)  # target version number, if any
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Transaction start time (now()): every row of one transaction shares it.
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(one_of("actor_type", ActorType), name="actor_type"),
        # A user action must say which user; AI agents and the system may be anonymous.
        CheckConstraint("actor_type <> 'user' OR actor_id IS NOT NULL", name="user_has_id"),
        CheckConstraint(not_blank("action"), name="action_not_blank"),
        CheckConstraint(not_blank("target_type"), name="target_type_not_blank"),
        CheckConstraint("version IS NULL OR version >= 1", name="version_positive"),
        CheckConstraint(f"details IS NULL OR {json_object('details')}", name="details_object"),
        Index("ix_audit_target", "target_type", "target_id"),
        Index("ix_audit_actor_at", "actor_id", "at"),
    )
