"""What the workflows need from the outside world, as Protocols.

The SQLAlchemy repository (app.persistence) and the authorization policy
(app.interface) implement these; the workflows depend only on the Protocols.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from app.domain_model.kg_draft.entities import KGDraft, KGVersion, SavePlan
from app.domain_model.kg_draft.value_objects import Action, Actor, VersionStatus


@dataclass(frozen=True)
class Curriculum:
    id: str
    title: str


@dataclass(frozen=True)
class DraftSummary:
    draft_id: uuid.UUID
    curriculum_id: str
    title: str | None
    edit_revision: int
    version_id: uuid.UUID | None
    version_number: int
    status: VersionStatus | None
    node_count: int
    edge_count: int
    legacy_migration: str | None
    created_by: str
    created_at: datetime
    updated_at: datetime
    updated_by: str


@dataclass(frozen=True)
class VersionSummary:
    version_id: uuid.UUID
    draft_id: uuid.UUID
    number: int
    status: VersionStatus
    based_on_version_id: uuid.UUID | None
    schema_version: int
    edit_revision: int | None
    created_by: str
    created_at: datetime
    node_count: int
    edge_count: int
    is_current: bool


class KGVersionRepository(Protocol):
    """KG draft persistence; every write joins the caller's single transaction."""

    def get_curriculum(self, curriculum_id: str) -> Curriculum | None: ...

    def get_draft(self, draft_id: uuid.UUID) -> KGDraft | None: ...

    def get_version(self, version_id: uuid.UUID) -> KGVersion | None:
        """A snapshot of an isolated V1 draft comes back with legacy_unsupported=True."""
        ...

    def list_drafts(self, curriculum_ids: list[str] | None) -> list[DraftSummary]: ...

    def list_versions(self, draft_id: uuid.UUID) -> list[VersionSummary]: ...

    def add_draft(self, draft: KGDraft, plan: SavePlan, actor_id: str) -> None: ...

    def apply_save(self, draft: KGDraft, plan: SavePlan, actor_id: str) -> int:
        """Atomically: compare-and-swap the edit revision, then persist the plan.

        Returns the persisted edit revision. Raises EditRevisionConflict when the
        stored revision is no longer plan.expected_edit_revision.
        """
        ...

    def soft_delete(
        self, draft: KGDraft, deleted_by: str, expected_edit_revision: int | None
    ) -> None: ...

    def add_audit(
        self,
        actor_id: str,
        action: str,
        resource_id: uuid.UUID,
        version_id: uuid.UUID | None,
        metadata: dict[str, Any],
    ) -> None: ...

    def add_outbox_event(
        self, event_type: str, aggregate_id: uuid.UUID, payload: dict[str, Any]
    ) -> uuid.UUID: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


class AccessPolicy(Protocol):
    """policies.py: 'may this actor read / edit this curriculum?'."""

    def can(self, actor: Actor, action: Action, curriculum_id: str) -> bool: ...

    def require(self, actor: Actor, action: Action, curriculum_id: str) -> None:
        """Raise Forbidden when the actor may not perform the action."""
        ...
