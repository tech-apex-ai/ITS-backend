"""SQLAlchemy persistence models for the KG draft PoC (V2 graph contract).

These mirror the Alembic migrations (migrations/versions/*_kg_draft_*.py),
which is the source of truth for the schema. They are separate from the
domain entities; app.persistence.mappers converts between the two.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.domain_model.kg_draft.value_objects import NodeKind, RelationshipKind  # noqa: E402

LEGACY_RELATIONSHIP_TYPES = ("prerequisite", "related", "part-of")
NODE_KINDS = tuple(NodeKind.values())
EDGE_KINDS = tuple(RelationshipKind.values())
VERSION_STATUSES = ("draft", "published")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class CurriculumRow(Base):
    __tablename__ = "curricula"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(Text)


class SLORow(Base):
    __tablename__ = "slos"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    curriculum_id: Mapped[str] = mapped_column(ForeignKey("curricula.id"), index=True)
    title: Mapped[str] = mapped_column(Text)


class UserRow(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(32))

    __table_args__ = (CheckConstraint("role IN ('teacher', 'viewer')", name="ck_users_role"),)


class ApiTokenRow(Base):
    """Development bearer tokens. Only a SHA-256 hash of each token is stored."""

    __tablename__ = "api_tokens"

    token_sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    label: Mapped[str] = mapped_column(Text)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CurriculumEditorRow(Base):
    """Which teacher may edit which curriculum's knowledge graph."""

    __tablename__ = "curriculum_editors"

    curriculum_id: Mapped[str] = mapped_column(ForeignKey("curricula.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)


class KGDraftRow(Base):
    """The editable graph: stable id, edit revision, current layout, current snapshot."""

    __tablename__ = "kg_drafts"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    curriculum_id: Mapped[str] = mapped_column(ForeignKey("curricula.id"))
    title: Mapped[str | None] = mapped_column(Text)
    schema_version: Mapped[int] = mapped_column(Integer, default=2)
    # Concurrency token for accepted edits (compare-and-swap in the repository).
    edit_revision: Mapped[int] = mapped_column(Integer, default=0)
    # Current visual layout {"positions": {...}, "viewport": {...}}; NULL only for
    # isolated legacy drafts. Layout-only edits update this, not the snapshots.
    layout: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("kg_versions.id", use_alter=True, name="fk_kg_drafts_current_version"),
    )
    current_number: Mapped[int] = mapped_column(Integer, default=0)
    legacy_migration: Mapped[str | None] = mapped_column(String(16))
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_by: Mapped[str | None] = mapped_column(ForeignKey("users.id"))


class KGVersionRow(Base):
    """One immutable semantic snapshot (a database trigger blocks UPDATE and DELETE)."""

    __tablename__ = "kg_versions"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    draft_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_drafts.id"))
    curriculum_id: Mapped[str] = mapped_column(ForeignKey("curricula.id"))
    number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    based_on_version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("kg_versions.id")
    )
    schema_version: Mapped[int] = mapped_column(Integer, default=2)
    edit_revision: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("draft_id", "number", name="uq_kg_versions_draft_number"),
        CheckConstraint("number >= 1", name="ck_kg_versions_number_positive"),
        CheckConstraint(_in("status", VERSION_STATUSES), name="ck_kg_versions_status"),
        CheckConstraint(
            "(number = 1) = (based_on_version_id IS NULL)",
            name="ck_kg_versions_based_on_iff_not_first",
        ),
    )


class GraphNodeRow(Base):
    """A typed V2 node inside one snapshot. (version_id, node_id) is the identity, so
    the same frontend node UUID can appear in every version without conflict."""

    __tablename__ = "kg_graph_nodes"

    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_versions.id"), primary_key=True)
    node_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(32))
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    source_refs: Mapped[list[Any]] = mapped_column(JSONB, default=list)

    __table_args__ = (
        CheckConstraint(_in("kind", NODE_KINDS), name="ck_kg_graph_nodes_kind"),
        CheckConstraint(
            "jsonb_typeof(properties) = 'object'", name="ck_kg_graph_nodes_properties_object"
        ),
        CheckConstraint(
            "jsonb_typeof(source_refs) = 'array'", name="ck_kg_graph_nodes_source_refs_array"
        ),
    )


class GraphEdgeRow(Base):
    """A typed V2 relationship inside one snapshot. Composite foreign keys make it
    impossible to point at a node of another snapshot or another draft."""

    __tablename__ = "kg_graph_edges"

    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_versions.id"), primary_key=True)
    edge_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    source_node_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    target_node_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(String(32))
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    source_refs: Mapped[list[Any]] = mapped_column(JSONB, default=list)

    __table_args__ = (
        ForeignKeyConstraint(
            ["version_id", "source_node_id"],
            ["kg_graph_nodes.version_id", "kg_graph_nodes.node_id"],
            name="fk_kg_graph_edges_source",
        ),
        ForeignKeyConstraint(
            ["version_id", "target_node_id"],
            ["kg_graph_nodes.version_id", "kg_graph_nodes.node_id"],
            name="fk_kg_graph_edges_target",
        ),
        CheckConstraint(_in("kind", EDGE_KINDS), name="ck_kg_graph_edges_kind"),
        CheckConstraint(
            "jsonb_typeof(properties) = 'object'", name="ck_kg_graph_edges_properties_object"
        ),
        CheckConstraint(
            "jsonb_typeof(source_refs) = 'array'", name="ck_kg_graph_edges_source_refs_array"
        ),
    )


class VersionLayoutRow(Base):
    """The layout as it was when a semantic snapshot was taken (append-only)."""

    __tablename__ = "kg_version_layouts"

    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_versions.id"), primary_key=True)
    positions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    viewport: Mapped[dict[str, Any]] = mapped_column(JSONB)


class LegacyMigrationIssueRow(Base):
    """V1 records that could not be mapped to V2 without losing meaning."""

    __tablename__ = "kg_legacy_migration_issues"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    draft_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    version_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    legacy_edge_id: Mapped[int | None] = mapped_column(BigInteger)
    legacy_type: Mapped[str | None] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# --- V1 (legacy, read-only) ------------------------------------------------------------
# The SLO-only tables of the first PoC. Kept untouched (append-only triggers still
# apply) so no V1 history is lost; the V2 code never writes to them.
class LegacySLONodeRow(Base):
    __tablename__ = "kg_nodes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_versions.id"))
    slo_id: Mapped[str] = mapped_column(ForeignKey("slos.id"))
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)

    __table_args__ = (UniqueConstraint("version_id", "slo_id", name="uq_kg_nodes_version_slo"),)


class LegacyEdgeRow(Base):
    __tablename__ = "edges"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_versions.id"))
    from_slo_id: Mapped[str] = mapped_column(String(64))
    to_slo_id: Mapped[str] = mapped_column(String(64))
    type: Mapped[str] = mapped_column(String(16))
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["version_id", "from_slo_id"],
            ["kg_nodes.version_id", "kg_nodes.slo_id"],
            name="fk_edges_from_node",
        ),
        ForeignKeyConstraint(
            ["version_id", "to_slo_id"],
            ["kg_nodes.version_id", "kg_nodes.slo_id"],
            name="fk_edges_to_node",
        ),
        UniqueConstraint(
            "version_id", "from_slo_id", "to_slo_id", "type", name="uq_edges_no_duplicates"
        ),
        CheckConstraint("from_slo_id <> to_slo_id", name="ck_edges_no_self_loop"),
        CheckConstraint(_in("type", LEGACY_RELATIONSHIP_TYPES), name="ck_edges_type"),
    )


class AuditLogRow(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(64))
    resource_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    version_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # "metadata" is reserved on declarative classes, hence the attribute name.
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, default=dict)


class OutboxEventRow(Base):
    """Events to publish later. No consumer exists yet: processed_at stays NULL."""

    __tablename__ = "outbox_events"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64))
    aggregate_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
