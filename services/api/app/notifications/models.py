"""notifications: a persistent in-application inbox, usable by every ITS module.

`read_at IS NULL` means unread; setting it marks the notification read. `type` is an
open string (review_requested, kg_approved, job_failed, ...), so new modules add
notification types without a migration. Delivery channels (WebSocket, e-mail,
push) are later tasks.
"""

import uuid
from datetime import datetime
from enum import IntEnum

from sqlalchemy import CheckConstraint, DateTime, Index, SmallInteger, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.columns import CreatedAt, UUIDPk, not_blank
from app.core.db import Base


class Priority(IntEnum):
    NORMAL = 0
    HIGH = 1


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[UUIDPk]
    # Plain UUID until the authentication task creates users (then: FK to users.id).
    user_id: Mapped[uuid.UUID] = mapped_column()
    type: Mapped[str] = mapped_column(String(50))
    title: Mapped[str] = mapped_column(String(200))
    link: Mapped[str] = mapped_column(String(300))  # in-app route, e.g. /kg/versions/{id}
    priority: Mapped[int] = mapped_column(SmallInteger, server_default=text("0"))
    created_at: Mapped[CreatedAt]
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("priority IN (0, 1)", name="priority"),
        CheckConstraint(not_blank("type"), name="type_not_blank"),
        CheckConstraint(not_blank("title"), name="title_not_blank"),
        CheckConstraint("read_at IS NULL OR read_at >= created_at", name="read_after_created"),
        # The inbox query: one user's notifications, unread first, newest first.
        Index("ix_notifications_inbox", "user_id", "read_at", "created_at"),
    )
