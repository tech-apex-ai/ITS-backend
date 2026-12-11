"""Domain entities of the KG draft (V2 graph contract).

KGDraft        the aggregate: stable draft identity, curriculum, title, edit revision,
               current layout and a pointer to the current semantic snapshot.
KGVersion      one immutable snapshot of the *semantic* graph content (v1, v2, ...),
               together with the layout as it was when the snapshot was taken.
GraphContent   the knowledge: typed nodes and typed edges with JSON metadata.
GraphLayout    the presentation: node positions and the canvas viewport.

Semantic content and visual layout are separate on purpose: moving a node or
zooming changes the layout only and never creates a new semantic version.

Pure Python: no FastAPI or SQLAlchemy imports.
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Any

from app.domain_model.kg_draft.exceptions import (
    DraftNotDeletable,
    DraftNotFound,
    EditRevisionConflict,
    LegacyDraftNotMigrated,
    PublishedVersionImmutable,
    VersionNotEditable,
)
from app.domain_model.kg_draft.value_objects import (
    NodeKind,
    NodePosition,
    RelationshipKind,
    VersionStatus,
    Viewport,
)

SCHEMA_VERSION = 2
LEGACY_UNSUPPORTED = "unsupported"


def _canonical(value: Any) -> str:
    """Stable text form of JSON data for change detection.

    Deliberately strict: 1 and 1.0, or true and 1, count as different values, so a
    real change can never be mistaken for "no change" (a spurious new version is
    harmless; a missed one would lose history).
    """
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


# --- Semantic content ----------------------------------------------------------------
@dataclass(frozen=True)
class GraphNode:
    id: uuid.UUID
    kind: NodeKind
    properties: Mapping[str, Any] = field(default_factory=dict)
    source_refs: tuple[Mapping[str, Any], ...] = ()

    def semantic_key(self) -> tuple[str, str, str]:
        return (self.kind.value, _canonical(self.properties), _canonical(list(self.source_refs)))


@dataclass(frozen=True)
class GraphEdge:
    id: uuid.UUID
    source: uuid.UUID
    target: uuid.UUID
    kind: RelationshipKind
    properties: Mapping[str, Any] = field(default_factory=dict)
    source_refs: tuple[Mapping[str, Any], ...] = ()

    def semantic_key(self) -> tuple[str, str, str, str, str]:
        return (
            str(self.source),
            str(self.target),
            self.kind.value,
            _canonical(self.properties),
            _canonical(list(self.source_refs)),
        )


@dataclass(frozen=True)
class GraphContent:
    """Nodes and edges. Array order is kept for round-trips but carries no meaning."""

    nodes: tuple[GraphNode, ...] = ()
    edges: tuple[GraphEdge, ...] = ()

    def semantic_fingerprint(self) -> tuple[dict, dict]:
        return (
            {n.id: n.semantic_key() for n in self.nodes},
            {e.id: e.semantic_key() for e in self.edges},
        )

    def same_meaning_as(self, other: GraphContent | None) -> bool:
        return other is not None and self.semantic_fingerprint() == other.semantic_fingerprint()


# --- Visual layout -----------------------------------------------------------------------
DEFAULT_VIEWPORT = Viewport(0, 0, 1)


@dataclass(frozen=True)
class GraphLayout:
    positions: Mapping[uuid.UUID, NodePosition] = field(default_factory=dict)
    viewport: Viewport = DEFAULT_VIEWPORT

    def __post_init__(self) -> None:
        object.__setattr__(self, "positions", MappingProxyType(dict(self.positions)))

    def same_as(self, other: GraphLayout | None) -> bool:
        return (
            other is not None
            and dict(self.positions) == dict(other.positions)
            and self.viewport == other.viewport
        )


# --- Immutable snapshot ------------------------------------------------------------------
@dataclass(frozen=True)
class KGVersion:
    """An immutable snapshot of the semantic graph (plus the layout at that moment)."""

    id: uuid.UUID
    draft_id: uuid.UUID
    curriculum_id: str
    number: int
    status: VersionStatus
    based_on_version_id: uuid.UUID | None
    content: GraphContent
    layout: GraphLayout
    created_by: str
    schema_version: int = SCHEMA_VERSION
    edit_revision: int | None = None  # the edit revision that created it (None: legacy V1)
    created_at: datetime | None = None  # assigned by the database on insert
    legacy_unsupported: bool = False  # a V1 snapshot that was isolated, not migrated

    @property
    def is_editable(self) -> bool:
        return self.status is VersionStatus.DRAFT

    def ensure_editable(self) -> None:
        """Rules 'only a draft can change' and 'published versions never change'."""
        if self.status is VersionStatus.PUBLISHED:
            raise PublishedVersionImmutable(
                "The current version is published and can never change.",
                {"version_id": str(self.id), "number": self.number, "status": self.status.value},
            )
        if not self.is_editable:
            raise VersionNotEditable(
                f"Only a draft can change; this version is '{self.status.value}'.",
                {"version_id": str(self.id), "status": self.status.value},
            )


# --- Aggregate -----------------------------------------------------------------------------
UNSET: Any = object()  # "title omitted": keep the stored title


@dataclass(frozen=True)
class SavePlan:
    """What an accepted save changes. Computed by the aggregate, persisted by the repository."""

    expected_edit_revision: int
    new_edit_revision: int
    schema_version: int
    title: str | None
    title_changed: bool
    layout: GraphLayout
    layout_changed: bool
    content_changed: bool
    new_version: KGVersion | None  # set only when the semantic content changed

    @property
    def change_kind(self) -> str:
        if self.content_changed:
            return "content"
        if self.layout_changed or self.title_changed:
            return "presentation"
        return "none"


@dataclass
class KGDraft:
    """The editable graph. Its id never changes; edits advance edit_revision."""

    id: uuid.UUID
    curriculum_id: str
    created_by: str
    title: str | None = None
    schema_version: int = SCHEMA_VERSION
    edit_revision: int = 0
    layout: GraphLayout | None = None
    current_version_id: uuid.UUID | None = None
    current_number: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
    updated_by: str | None = None
    deleted_at: datetime | None = None
    deleted_by: str | None = None
    legacy_migration: str | None = None  # None: native V2 | "migrated" | "unsupported"
    # Populated by the repository when the draft is loaded with its current version.
    current_version: KGVersion | None = field(default=None, repr=False)

    @classmethod
    def new(cls, curriculum_id: str, created_by: str) -> KGDraft:
        """A freshly initialised draft: no content yet, edit revision 0."""
        return cls(id=uuid.uuid4(), curriculum_id=curriculum_id, created_by=created_by)

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    def ensure_active(self) -> None:
        if self.is_deleted:
            raise DraftNotFound("Draft not found.", {"draft_id": str(self.id)})

    def ensure_v2_compatible(self) -> None:
        if self.legacy_migration == LEGACY_UNSUPPORTED:
            raise LegacyDraftNotMigrated(
                "This draft was created with the V1 contract and contains relationships "
                "that have no approved V2 equivalent. It was isolated, not migrated.",
                {"draft_id": str(self.id), "see": "kg_legacy_migration_issues"},
            )

    def ensure_expected_revision(self, expected: int) -> None:
        """Optimistic concurrency, first check (the database re-checks atomically)."""
        if expected != self.edit_revision:
            raise EditRevisionConflict(
                str(self.id), expected, self.edit_revision, "expected revision is not current"
            )

    def ensure_deletable(self) -> None:
        if self.current_version is not None and not self.current_version.is_editable:
            raise DraftNotDeletable(
                "Only an editable draft can be deleted; its current version is "
                f"'{self.current_version.status.value}'.",
                {"draft_id": str(self.id), "status": self.current_version.status.value},
            )

    def plan_save(
        self,
        *,
        expected_edit_revision: int,
        content: GraphContent,
        layout: GraphLayout,
        actor_id: str,
        schema_version: int = SCHEMA_VERSION,
        title: str | None = UNSET,
    ) -> SavePlan:
        """Decide what a full-snapshot save changes.

        - content differs from the current snapshot (or there is none yet)
              -> new immutable version n+1, based on the current one
        - only layout and/or title differ -> no new version
        - title omitted -> keep the stored title; explicit None -> clear it
        Every accepted save advances the edit revision by exactly one.
        """
        self.ensure_v2_compatible()
        if self.current_version is not None:
            self.current_version.ensure_editable()
        self.ensure_expected_revision(expected_edit_revision)

        new_title = self.title if title is UNSET else title
        content_changed = not content.same_meaning_as(
            self.current_version.content if self.current_version else None
        )
        new_revision = self.edit_revision + 1
        new_version = None
        if content_changed:
            current = self.current_version
            new_version = KGVersion(
                id=uuid.uuid4(),
                draft_id=self.id,
                curriculum_id=self.curriculum_id,
                number=(current.number + 1) if current else 1,
                status=VersionStatus.DRAFT,
                based_on_version_id=current.id if current else None,
                content=content,
                layout=layout,
                created_by=actor_id,
                schema_version=schema_version,
                edit_revision=new_revision,
            )
        return SavePlan(
            expected_edit_revision=expected_edit_revision,
            new_edit_revision=new_revision,
            schema_version=schema_version,
            title=new_title,
            title_changed=new_title != self.title,
            layout=layout,
            layout_changed=not layout.same_as(self.layout),
            content_changed=content_changed,
            new_version=new_version,
        )


def frozen_json(value: Any) -> Any:
    """A deep copy, so later mutation of the caller's data cannot change an entity."""
    return copy.deepcopy(value)
