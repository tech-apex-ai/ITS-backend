"""PostgreSQL persistence models: curriculum catalog and Knowledge Graph (Step 6).

These are *persistence* models (SQLAlchemy). Framework-independent business
entities belong in separate modules and must not inherit from `Base`; they may
share the vocabularies in `app.domain_model.vocabulary`.

Two independent areas:

Curriculum catalog (reference data)
    subjects ─< grade_subjects >─ grade_levels
                     └─< slos
    A grade_subject is a subject offered at a grade level ("Mathematics, Grade 6"),
    the V2 ontology's GradeSubject. SLOs belong to it.

Knowledge Graph (one graph per subject, spanning all its grades)
    kg_drafts ─< kg_versions ─< kg_nodes ─< kg_edges
        │             └─ (immutable semantic snapshots)
        ├── kg_layouts ─< kg_node_positions   (current visual layout, mutable)
        └─< kg_edit_history                    (one row per accepted edit)
    kg_versions ─< reviews                     (approve / reject one exact version)

Graph nodes are NOT catalog rows: an SLO node in a graph is identified by the
frontend's UUID and may describe its catalog SLO in `properties`; there is no
foreign key from kg_nodes to slos (most node kinds have no catalog table).

Integrity is enforced by PostgreSQL wherever a declarative constraint can express
it. Append-only protection of history tables is added as triggers in the
migration (triggers are not part of SQLAlchemy metadata).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.columns import (
    ActorId,
    CreatedAt,
    JsonObject,
    JsonObjectList,
    UpdatedAt,
    UUIDPk,
    finite,
    json_object,
    json_object_array,
    not_blank,
    one_of,
)
from app.core.db import Base
from app.domain_model.vocabulary import (
    GRAPH_SCHEMA_VERSION,
    BloomLevel,
    ChangeType,
    NodeKind,
    RelationshipKind,
    ReviewDecision,
    VersionStatus,
)


# =====================================================================================
# Curriculum catalog
# =====================================================================================
class Subject(Base):
    """A school subject (Mathematics, Science, ...). Owner of Knowledge Graphs."""

    __tablename__ = "subjects"

    id: Mapped[UUIDPk]
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        CheckConstraint(not_blank("code"), name="code_not_blank"),
        CheckConstraint(not_blank("name"), name="name_not_blank"),
    )


class GradeLevel(Base):
    """A grade (Grade 6), shared by every subject taught at that grade."""

    __tablename__ = "grade_levels"

    id: Mapped[UUIDPk]
    level: Mapped[int] = mapped_column(Integer, unique=True)
    name: Mapped[str] = mapped_column(Text)
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        CheckConstraint("level >= 0", name="level_non_negative"),
        CheckConstraint(not_blank("name"), name="name_not_blank"),
    )


class GradeSubject(Base):
    """A subject offered at a grade level: the roadmap's 'grade' (V2: GradeSubject)."""

    __tablename__ = "grade_subjects"

    id: Mapped[UUIDPk]
    subject_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("subjects.id", ondelete="RESTRICT"))
    grade_level_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("grade_levels.id", ondelete="RESTRICT"), index=True
    )
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        # Leading column subject_id also serves the FK lookups on subject_id.
        UniqueConstraint("subject_id", "grade_level_id", name="uq_grade_subjects_subject_grade"),
    )


class SLO(Base):
    """A Student Learning Outcome of one subject at one grade (catalog identity)."""

    __tablename__ = "slos"

    id: Mapped[UUIDPk]
    grade_subject_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("grade_subjects.id", ondelete="RESTRICT")
    )
    code: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(Text)
    # Optional: not every SLO has been classified yet.
    bloom_level: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        UniqueConstraint("grade_subject_id", "code", name="uq_slos_grade_subject_code"),
        CheckConstraint(not_blank("code"), name="code_not_blank"),
        CheckConstraint(not_blank("title"), name="title_not_blank"),
        CheckConstraint(
            f"bloom_level IS NULL OR {one_of('bloom_level', BloomLevel)}", name="bloom_level"
        ),
    )


# =====================================================================================
# Knowledge Graph
# =====================================================================================
class KGDraft(Base):
    """The stable, editable identity of one Knowledge Graph of a subject.

    `edit_revision` is the optimistic-concurrency token: a future save will run
    `UPDATE kg_drafts SET edit_revision = edit_revision + 1 ... WHERE id = :id AND
    edit_revision = :expected` inside its transaction. `current_version_id` points to
    the latest semantic snapshot of THIS draft (composite FK).
    Lifecycle status lives on kg_versions, not here (see docs/STEP_06_DOMAIN_MODEL.md).
    """

    __tablename__ = "kg_drafts"

    id: Mapped[UUIDPk]
    subject_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("subjects.id", ondelete="RESTRICT"), index=True
    )
    title: Mapped[str | None] = mapped_column(Text)
    schema_version: Mapped[int] = mapped_column(
        Integer, server_default=text(str(GRAPH_SCHEMA_VERSION))
    )
    edit_revision: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    current_version_id: Mapped[uuid.UUID | None] = mapped_column()
    created_by: Mapped[ActorId]
    updated_by: Mapped[ActorId]
    created_at: Mapped[CreatedAt]
    updated_at: Mapped[UpdatedAt]
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("edit_revision >= 0", name="edit_revision_non_negative"),
        CheckConstraint("schema_version >= 1", name="schema_version_positive"),
        # V2GraphSave: title is null or a string of at least one character.
        CheckConstraint("title IS NULL OR length(title) >= 1", name="title_not_empty"),
        # A draft that has a current version has been saved at least once.
        CheckConstraint(
            "current_version_id IS NULL OR edit_revision >= 1", name="saved_if_versioned"
        ),
        # Target of kg_layouts' FK: a layout always belongs to the draft's current version.
        UniqueConstraint("id", "current_version_id", name="uq_kg_drafts_id_current_version"),
        # Circular with kg_versions.draft_id, so it is created after both tables.
        ForeignKeyConstraint(
            ["id", "current_version_id"],
            ["kg_versions.draft_id", "kg_versions.id"],
            name="fk_kg_drafts_current_version",
            ondelete="RESTRICT",
            use_alter=True,
        ),
    )


class KGVersion(Base):
    """An immutable semantic snapshot (nodes + edges) of a draft: v1, v2, ...

    Only `status` may change after insert (enforced by a trigger in the migration).
    """

    __tablename__ = "kg_versions"

    id: Mapped[UUIDPk]
    draft_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_drafts.id", ondelete="RESTRICT"))
    number: Mapped[int] = mapped_column(Integer)
    based_on_version_id: Mapped[uuid.UUID | None] = mapped_column()
    schema_version: Mapped[int] = mapped_column(
        Integer, server_default=text(str(GRAPH_SCHEMA_VERSION))
    )
    # SHA-256 (lowercase hex) of the canonical semantic content: detects "no change".
    content_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), server_default=text("'draft'"))
    created_by: Mapped[ActorId]
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        UniqueConstraint("draft_id", "number", name="uq_kg_versions_draft_number"),
        # Target of the composite FKs that keep references inside one draft.
        UniqueConstraint("draft_id", "id", name="uq_kg_versions_draft_id_id"),
        CheckConstraint("number >= 1", name="number_positive"),
        CheckConstraint("schema_version >= 1", name="schema_version_positive"),
        CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name="content_hash_sha256"),
        CheckConstraint(one_of("status", VersionStatus), name="status"),
        CheckConstraint(
            "based_on_version_id IS NULL OR based_on_version_id <> id", name="not_based_on_self"
        ),
        CheckConstraint("based_on_version_id IS NULL OR number > 1", name="first_has_no_base"),
        # The previous version must belong to the same draft.
        ForeignKeyConstraint(
            ["draft_id", "based_on_version_id"],
            ["kg_versions.draft_id", "kg_versions.id"],
            name="fk_kg_versions_based_on",
            ondelete="RESTRICT",
        ),
    )


class KGNode(Base):
    """A typed node of one snapshot. Identity: (version_id, node_id).

    `node_id` is the frontend's UUID, reused across versions of the same draft.
    """

    __tablename__ = "kg_nodes"

    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_versions.id", ondelete="RESTRICT"))
    node_id: Mapped[uuid.UUID] = mapped_column()
    ordinal: Mapped[int] = mapped_column(Integer)  # position in the submitted array
    kind: Mapped[str] = mapped_column(String(32))
    properties: Mapped[JsonObject]
    source_refs: Mapped[JsonObjectList]

    __table_args__ = (
        PrimaryKeyConstraint("version_id", "node_id"),
        UniqueConstraint("version_id", "ordinal", name="uq_kg_nodes_version_ordinal"),
        CheckConstraint("ordinal >= 0", name="ordinal_non_negative"),
        CheckConstraint(one_of("kind", NodeKind), name="kind"),
        CheckConstraint(json_object("properties"), name="properties_object"),
        CheckConstraint(json_object_array("source_refs"), name="source_refs_objects"),
        Index("ix_kg_nodes_version_kind", "version_id", "kind"),
    )


class KGEdge(Base):
    """A typed, directed relationship between two nodes of the SAME snapshot."""

    __tablename__ = "kg_edges"

    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("kg_versions.id", ondelete="RESTRICT"))
    edge_id: Mapped[uuid.UUID] = mapped_column()
    ordinal: Mapped[int] = mapped_column(Integer)
    source_id: Mapped[uuid.UUID] = mapped_column()
    target_id: Mapped[uuid.UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(String(32))
    properties: Mapped[JsonObject]
    source_refs: Mapped[JsonObjectList]

    __table_args__ = (
        PrimaryKeyConstraint("version_id", "edge_id"),
        # Both endpoints must be nodes of this edge's own version.
        ForeignKeyConstraint(
            ["version_id", "source_id"],
            ["kg_nodes.version_id", "kg_nodes.node_id"],
            name="fk_kg_edges_source_node",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["version_id", "target_id"],
            ["kg_nodes.version_id", "kg_nodes.node_id"],
            name="fk_kg_edges_target_node",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("version_id", "ordinal", name="uq_kg_edges_version_ordinal"),
        CheckConstraint("ordinal >= 0", name="ordinal_non_negative"),
        CheckConstraint(one_of("kind", RelationshipKind), name="kind"),
        CheckConstraint(json_object("properties"), name="properties_object"),
        CheckConstraint(json_object_array("source_refs"), name="source_refs_objects"),
        # Approved policy (the only one so far): a node is not its own prerequisite.
        # Other kinds have no approved self-loop policy, so they are not restricted.
        CheckConstraint(
            "kind <> 'PREREQUISITE_FOR' OR source_id <> target_id",
            name="prerequisite_not_self",
        ),
        Index("ix_kg_edges_version_source", "version_id", "source_id"),
        Index("ix_kg_edges_version_target", "version_id", "target_id"),
        Index("ix_kg_edges_version_kind", "version_id", "kind"),
    )


class KGLayout(Base):
    """The current visual layout of a draft (one per draft). Mutable.

    `(draft_id, version_id)` references `kg_drafts(id, current_version_id)` with
    ON UPDATE CASCADE, so the layout always describes the draft's current version:
    when a save moves the draft to a new version, the layout (and its positions)
    follow, and the positions' node FK then requires every positioned node to
    exist in the new version.
    """

    __tablename__ = "kg_layouts"

    id: Mapped[UUIDPk]
    draft_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    version_id: Mapped[uuid.UUID] = mapped_column()
    viewport_x: Mapped[float] = mapped_column(Float)
    viewport_y: Mapped[float] = mapped_column(Float)
    zoom: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[UpdatedAt]

    __table_args__ = (
        ForeignKeyConstraint(
            ["draft_id", "version_id"],
            ["kg_drafts.id", "kg_drafts.current_version_id"],
            name="fk_kg_layouts_draft_current_version",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        UniqueConstraint("id", "version_id", name="uq_kg_layouts_id_version"),
        CheckConstraint(finite("viewport_x"), name="viewport_x_finite"),
        CheckConstraint(finite("viewport_y"), name="viewport_y_finite"),
        CheckConstraint(f"{finite('zoom')} AND zoom > 0", name="zoom_positive"),
    )


class KGNodePosition(Base):
    """Position of one node in a draft's current layout."""

    __tablename__ = "kg_node_positions"

    layout_id: Mapped[uuid.UUID] = mapped_column()
    node_id: Mapped[uuid.UUID] = mapped_column()
    version_id: Mapped[uuid.UUID] = mapped_column()  # always the layout's version
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)

    __table_args__ = (
        PrimaryKeyConstraint("layout_id", "node_id"),
        ForeignKeyConstraint(
            ["layout_id", "version_id"],
            ["kg_layouts.id", "kg_layouts.version_id"],
            name="fk_kg_node_positions_layout",
            ondelete="CASCADE",
            onupdate="CASCADE",
        ),
        # The positioned node must exist in the version the layout describes.
        ForeignKeyConstraint(
            ["version_id", "node_id"],
            ["kg_nodes.version_id", "kg_nodes.node_id"],
            name="fk_kg_node_positions_node",
            ondelete="RESTRICT",
        ),
        CheckConstraint(finite("x"), name="x_finite"),
        CheckConstraint(finite("y"), name="y_finite"),
    )


class KGEditHistory(Base):
    """One row per accepted edit (append-only): what each edit_revision produced.

    Historical state at revision n = content of `version_id` + `title_snapshot` +
    `layout_snapshot` (an immutable JSON copy in the V2GraphSave layout shape).
    """

    __tablename__ = "kg_edit_history"

    id: Mapped[UUIDPk]
    draft_id: Mapped[uuid.UUID] = mapped_column()
    edit_revision: Mapped[int] = mapped_column(Integer)
    version_id: Mapped[uuid.UUID] = mapped_column()
    change_type: Mapped[str] = mapped_column(String(16))
    title_snapshot: Mapped[str | None] = mapped_column(Text)
    layout_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    edited_by: Mapped[ActorId]
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        UniqueConstraint("draft_id", "edit_revision", name="uq_kg_edit_history_draft_revision"),
        # The version must belong to the same draft (also covers draft_id -> kg_drafts).
        ForeignKeyConstraint(
            ["draft_id", "version_id"],
            ["kg_versions.draft_id", "kg_versions.id"],
            name="fk_kg_edit_history_version",
            ondelete="RESTRICT",
        ),
        CheckConstraint("edit_revision >= 1", name="edit_revision_positive"),
        CheckConstraint(one_of("change_type", ChangeType), name="change_type"),
        CheckConstraint(
            "title_snapshot IS NULL OR length(title_snapshot) >= 1", name="title_not_empty"
        ),
        CheckConstraint(json_object("layout_snapshot"), name="layout_snapshot_object"),
    )


# =====================================================================================
# Review decisions (Step 7)
# =====================================================================================
class Review(Base):
    """One reviewer's approval or rejection of ONE exact, immutable KG version.

    A review of v2 says nothing about v3: versions never change, so the decision stays
    attached to the content that was actually reviewed. RESTRICT (not CASCADE): versions
    are never deleted (trigger), and a soft-deleted draft keeps its versions, so review
    history can never be removed through them.
    """

    __tablename__ = "reviews"

    id: Mapped[UUIDPk]
    version_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("kg_versions.id", ondelete="RESTRICT"), index=True
    )
    # Plain UUID until the authentication task creates users (then: FK to users.id).
    reviewer_id: Mapped[uuid.UUID] = mapped_column()
    decision: Mapped[str] = mapped_column(String(10))
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[CreatedAt]

    __table_args__ = (
        CheckConstraint(one_of("decision", ReviewDecision), name="decision"),
        # Roadmap rule: a rejection must explain itself.
        CheckConstraint(
            "decision = 'approved' OR comment IS NOT NULL", name="reject_needs_comment"
        ),
        # Strengthening: "" or "   " is not an explanation either.
        CheckConstraint(
            f"decision = 'approved' OR {not_blank('comment')}", name="reject_comment_not_blank"
        ),
    )
