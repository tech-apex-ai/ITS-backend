"""KGVersionRepository on PostgreSQL (V2 graph contract).

All writes of one workflow happen in the caller's single transaction (the
session); nothing is committed until commit() is called.

Concurrency is decided by the database, not by a read-then-write: every save
starts with one compare-and-swap UPDATE on kg_drafts.edit_revision. A concurrent
save with the same expected revision blocks on the row lock and then matches
zero rows, so exactly one save wins. UNIQUE (draft_id, number) on kg_versions is
a second safety net for version numbering.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.orm import Session

from app.core import tracing
from app.domain_model.kg_draft.entities import LEGACY_UNSUPPORTED, KGDraft, KGVersion, SavePlan
from app.domain_model.kg_draft.exceptions import DraftNotFound, EditRevisionConflict
from app.domain_model.kg_draft.ports import Curriculum, DraftSummary, VersionSummary
from app.domain_model.kg_draft.value_objects import VersionStatus
from app.persistence import mappers
from app.persistence.models import (
    AuditLogRow,
    CurriculumRow,
    GraphEdgeRow,
    GraphNodeRow,
    KGDraftRow,
    KGVersionRow,
    OutboxEventRow,
    SLORow,
    VersionLayoutRow,
)


def _op(description: str) -> None:
    tracing.append("repository", "operations", description)
    tracing.record("repository", "ok", "KGVersionRepository")


class SqlAlchemyKGVersionRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    # --- reads -----------------------------------------------------------------------
    def get_curriculum(self, curriculum_id: str) -> Curriculum | None:
        with tracing.timed("repository"):
            row = self.session.get(CurriculumRow, curriculum_id)
        _op(f"SELECT curricula WHERE id = '{curriculum_id}' -> {1 if row else 0} row")
        return Curriculum(row.id, row.title) if row else None

    def list_curricula(self) -> list[Curriculum]:
        rows = self.session.scalars(select(CurriculumRow).order_by(CurriculumRow.id)).all()
        return [Curriculum(r.id, r.title) for r in rows]

    def list_slos(self, curriculum_id: str) -> list[SLORow]:
        return list(
            self.session.scalars(
                select(SLORow).where(SLORow.curriculum_id == curriculum_id).order_by(SLORow.id)
            )
        )

    def _load_version(self, row: KGVersionRow, legacy: str | None) -> KGVersion:
        if legacy == LEGACY_UNSUPPORTED:
            _op(f"kg_versions v{row.number}: isolated V1 snapshot, no V2 rows")
            return mappers.version_to_domain(row, [], [], None, legacy_unsupported=True)
        nodes = self.session.scalars(
            select(GraphNodeRow)
            .where(GraphNodeRow.version_id == row.id)
            .order_by(GraphNodeRow.ordinal)
        ).all()
        edges = self.session.scalars(
            select(GraphEdgeRow)
            .where(GraphEdgeRow.version_id == row.id)
            .order_by(GraphEdgeRow.ordinal)
        ).all()
        layout = self.session.get(VersionLayoutRow, row.id)
        _op(
            f"SELECT kg_graph_nodes + kg_graph_edges + kg_version_layouts WHERE version_id = "
            f"{row.id} -> v{row.number}, {len(nodes)} nodes, {len(edges)} edges"
        )
        return mappers.version_to_domain(row, nodes, edges, layout)

    def get_draft(self, draft_id: uuid.UUID) -> KGDraft | None:
        with tracing.timed("repository"):
            # populate_existing: always reflect the database, never a stale identity map.
            row = self.session.get(KGDraftRow, draft_id, populate_existing=True)
            _op(f"SELECT kg_drafts WHERE id = {draft_id} -> {1 if row else 0} row")
            if row is None:
                return None
            current = None
            if row.current_version_id and row.legacy_migration != LEGACY_UNSUPPORTED:
                version_row = self.session.get(
                    KGVersionRow, row.current_version_id, populate_existing=True
                )
                current = self._load_version(version_row, row.legacy_migration)
        return mappers.draft_to_domain(row, current)

    def get_version(self, version_id: uuid.UUID) -> KGVersion | None:
        with tracing.timed("repository"):
            found = self.session.execute(
                select(KGVersionRow, KGDraftRow.legacy_migration)
                .join(KGDraftRow, KGDraftRow.id == KGVersionRow.draft_id)
                .where(KGVersionRow.id == version_id)
            ).first()
            _op(f"SELECT kg_versions WHERE id = {version_id} -> {1 if found else 0} row")
            if found is None:
                return None
            return self._load_version(found[0], found[1])

    def _counts(self):
        nodes = (
            select(GraphNodeRow.version_id, func.count().label("n"))
            .group_by(GraphNodeRow.version_id)
            .subquery()
        )
        edges = (
            select(GraphEdgeRow.version_id, func.count().label("n"))
            .group_by(GraphEdgeRow.version_id)
            .subquery()
        )
        return nodes, edges

    def list_drafts(self, curriculum_ids: list[str] | None) -> list[DraftSummary]:
        nodes, edges = self._counts()
        stmt = (
            select(
                KGDraftRow,
                KGVersionRow,
                func.coalesce(nodes.c.n, 0),
                func.coalesce(edges.c.n, 0),
            )
            .outerjoin(KGVersionRow, KGVersionRow.id == KGDraftRow.current_version_id)
            .outerjoin(nodes, nodes.c.version_id == KGVersionRow.id)
            .outerjoin(edges, edges.c.version_id == KGVersionRow.id)
            .where(KGDraftRow.deleted_at.is_(None))  # deleted drafts are not listed
            .order_by(KGDraftRow.updated_at.desc())
        )
        if curriculum_ids is not None:
            stmt = stmt.where(KGDraftRow.curriculum_id.in_(curriculum_ids))
        with tracing.timed("repository"):
            rows = self.session.execute(stmt).all()
        _op(f"SELECT kg_drafts LEFT JOIN current kg_versions -> {len(rows)} drafts")
        return [
            DraftSummary(
                draft_id=d.id,
                curriculum_id=d.curriculum_id,
                title=d.title,
                edit_revision=d.edit_revision,
                version_id=v.id if v else None,
                version_number=d.current_number,
                status=VersionStatus(v.status) if v else None,
                node_count=n,
                edge_count=e,
                legacy_migration=d.legacy_migration,
                created_by=d.created_by,
                created_at=d.created_at,
                updated_at=d.updated_at,
                updated_by=d.updated_by,
            )
            for d, v, n, e in rows
        ]

    def list_versions(self, draft_id: uuid.UUID) -> list[VersionSummary]:
        nodes, edges = self._counts()
        stmt = (
            select(
                KGVersionRow,
                KGDraftRow.current_version_id,
                func.coalesce(nodes.c.n, 0),
                func.coalesce(edges.c.n, 0),
            )
            .join(KGDraftRow, KGDraftRow.id == KGVersionRow.draft_id)
            .outerjoin(nodes, nodes.c.version_id == KGVersionRow.id)
            .outerjoin(edges, edges.c.version_id == KGVersionRow.id)
            .where(KGVersionRow.draft_id == draft_id)
            .order_by(KGVersionRow.number.desc())
        )
        with tracing.timed("repository"):
            rows = self.session.execute(stmt).all()
        _op(f"SELECT kg_versions WHERE draft_id = {draft_id} -> {len(rows)} versions")
        return [
            VersionSummary(
                version_id=v.id,
                draft_id=v.draft_id,
                number=v.number,
                status=VersionStatus(v.status),
                based_on_version_id=v.based_on_version_id,
                schema_version=v.schema_version,
                edit_revision=v.edit_revision,
                created_by=v.created_by,
                created_at=v.created_at,
                node_count=n,
                edge_count=e,
                is_current=v.id == current,
            )
            for v, current, n, e in rows
        ]

    # --- writes (flushed, committed only by commit()) ------------------------------------
    def _insert_version(self, version: KGVersion) -> None:
        row, nodes, edges, layout = mappers.version_to_rows(version)
        self.session.add(row)
        self.session.flush()  # the snapshot first: nodes, edges and layout reference it
        if nodes:
            self.session.execute(insert(GraphNodeRow), nodes)
        if edges:  # after nodes: composite FKs point at (version_id, node_id)
            self.session.execute(insert(GraphEdgeRow), edges)
        self.session.add(layout)
        self.session.flush()
        _op(f"INSERT kg_versions v{version.number} (edit revision {version.edit_revision})")
        _op(f"INSERT kg_graph_nodes x{len(nodes)}")
        _op(f"INSERT kg_graph_edges x{len(edges)}")
        _op(f"INSERT kg_version_layouts ({len(version.layout.positions)} positions)")

    def add_draft(self, draft: KGDraft, plan: SavePlan, actor_id: str) -> None:
        assert plan.new_version is not None
        with tracing.timed("repository"):
            row = KGDraftRow(
                id=draft.id,
                curriculum_id=draft.curriculum_id,
                title=plan.title,
                schema_version=plan.schema_version,
                edit_revision=plan.new_edit_revision,
                layout=mappers.layout_to_json(plan.layout),
                current_version_id=None,
                current_number=0,
                created_by=actor_id,
                updated_by=actor_id,
            )
            self.session.add(row)
            self.session.flush()
            _op(f"INSERT kg_drafts id = {draft.id} (edit revision 0 -> {plan.new_edit_revision})")
            self._insert_version(plan.new_version)
            row.current_version_id = plan.new_version.id
            row.current_number = plan.new_version.number
            self.session.flush()
            _op(f"UPDATE kg_drafts SET current_version = v{plan.new_version.number}")

    def apply_save(self, draft: KGDraft, plan: SavePlan, actor_id: str) -> int:
        with tracing.timed("repository"):
            # 1. Atomic compare-and-swap on the edit revision (locks the draft row).
            persisted = self.session.execute(
                update(KGDraftRow)
                .where(
                    KGDraftRow.id == draft.id,
                    KGDraftRow.edit_revision == plan.expected_edit_revision,
                    KGDraftRow.deleted_at.is_(None),
                )
                .values(
                    edit_revision=KGDraftRow.edit_revision + 1,
                    title=plan.title,
                    schema_version=plan.schema_version,
                    layout=mappers.layout_to_json(plan.layout),
                    updated_at=func.now(),
                    updated_by=actor_id,
                )
                .returning(KGDraftRow.edit_revision)
            ).scalar_one_or_none()
            if persisted is None:
                self._conflict(draft.id, plan.expected_edit_revision)
            _op(
                f"UPDATE kg_drafts SET edit_revision = {persisted}, layout, title "
                f"WHERE edit_revision = {plan.expected_edit_revision} (compare-and-swap) -> 1 row"
            )
            # 2. A semantic change appends an immutable snapshot and moves the pointer.
            if plan.new_version is not None:
                self._insert_version(plan.new_version)
                self.session.execute(
                    update(KGDraftRow)
                    .where(KGDraftRow.id == draft.id)
                    .values(
                        current_version_id=plan.new_version.id,
                        current_number=plan.new_version.number,
                    )
                )
                _op(f"UPDATE kg_drafts SET current_version = v{plan.new_version.number}")
            else:
                _op("no semantic change: no kg_versions row (layout/title only)")
            return persisted

    def _conflict(self, draft_id: uuid.UUID, expected: int):
        # Same transaction, READ COMMITTED: sees the winner's committed revision.
        current = self.session.execute(
            select(KGDraftRow.edit_revision, KGDraftRow.deleted_at).where(KGDraftRow.id == draft_id)
        ).first()
        tracing.append("repository", "operations", "compare-and-swap matched 0 rows")
        tracing.record("repository", "failed", "optimistic concurrency conflict")
        if current is None or current.deleted_at is not None:
            raise DraftNotFound("Draft not found.", {"draft_id": str(draft_id)})
        tracing.record(
            "concurrency",
            "failed",
            f"lost the race: expected {expected}, stored {current.edit_revision}",
            expected_edit_revision=expected,
            current_edit_revision=current.edit_revision,
        )
        raise EditRevisionConflict(
            str(draft_id), expected, current.edit_revision, "another save committed first"
        )

    def soft_delete(
        self, draft: KGDraft, deleted_by: str, expected_edit_revision: int | None
    ) -> None:
        with tracing.timed("repository"):
            conditions = [KGDraftRow.id == draft.id, KGDraftRow.deleted_at.is_(None)]
            if expected_edit_revision is not None:
                conditions.append(KGDraftRow.edit_revision == expected_edit_revision)
            result = self.session.execute(
                update(KGDraftRow)
                .where(*conditions)
                .values(
                    deleted_at=func.now(),
                    deleted_by=deleted_by,
                    updated_at=func.now(),
                    updated_by=deleted_by,
                )
            )
            if result.rowcount != 1:
                if expected_edit_revision is not None:
                    self._conflict(draft.id, expected_edit_revision)
                raise DraftNotFound("Draft not found.", {"draft_id": str(draft.id)})
            _op("UPDATE kg_drafts SET deleted_at = now() (versions kept as history)")

    def add_audit(
        self,
        actor_id: str,
        action: str,
        resource_id: uuid.UUID,
        version_id: uuid.UUID | None,
        metadata: dict[str, Any],
    ) -> None:
        trace = tracing.current_trace()
        metadata = {**metadata, **({"request_id": trace.request_id} if trace else {})}
        with tracing.timed("audit"):
            self.session.add(
                AuditLogRow(
                    actor_id=actor_id,
                    action=action,
                    resource_id=resource_id,
                    version_id=version_id,
                    metadata_=metadata,
                )
            )
            self.session.flush()
        _op(f"INSERT audit_log action = {action}")
        tracing.record(
            "audit", "pending", "written, awaiting commit", action=action, actor_id=actor_id
        )

    def add_outbox_event(
        self, event_type: str, aggregate_id: uuid.UUID, payload: dict[str, Any]
    ) -> uuid.UUID:
        event_id = uuid.uuid4()
        with tracing.timed("outbox"):
            self.session.add(
                OutboxEventRow(
                    id=event_id, event_type=event_type, aggregate_id=aggregate_id, payload=payload
                )
            )
            self.session.flush()
        _op(f"INSERT outbox_events type = {event_type}")
        tracing.record(
            "outbox",
            "pending",
            "written, awaiting commit (no dispatcher yet: stays unprocessed)",
            event_type=event_type,
            event_id=str(event_id),
            delivered=False,
        )
        return event_id

    # --- transaction --------------------------------------------------------------------
    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()
