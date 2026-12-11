"""KG draft endpoints (V2 graph contract).

Each endpoint: authenticated actor (dependency) -> validated V2 schema (FastAPI)
-> command -> workflow -> response schema. No business rules and no SQL here.

Curriculum context: V2GraphSave has no curriculum_id (and forbids extra fields),
so a new draft names its curriculum in the query string (POST
/kg/drafts?curriculum_id=...). Every later operation takes it from the stored draft.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, Response
from sqlalchemy.orm import Session

from app.core import tracing
from app.core.db import get_session
from app.domain_model.kg_draft import service
from app.domain_model.kg_draft.entities import GraphContent, GraphLayout, KGDraft, KGVersion
from app.domain_model.kg_draft.exceptions import CurriculumNotFound
from app.domain_model.kg_draft.rules import EdgeSpec, LayoutSpec, NodeSpec
from app.domain_model.kg_draft.value_objects import Action
from app.interface import examples
from app.interface.auth import CurrentActor
from app.interface.policies import CurriculumAccessPolicy
from app.interface.schemas import (
    CurriculumOut,
    DraftSummaryOut,
    ErrorOut,
    GraphContentOut,
    GraphEdgeOut,
    GraphLayoutOut,
    GraphNodeOut,
    KGDraftOut,
    KGDraftSaveOut,
    KGVersionOut,
    MeOut,
    PositionOut,
    SaveChangesOut,
    SLOOut,
    V2GraphSave,
    VersionSummaryOut,
    ViewportOut,
)
from app.persistence.repository import SqlAlchemyKGVersionRepository

SessionDep = Annotated[Session, Depends(get_session)]

ERRORS = {
    401: {"model": ErrorOut, "description": "Missing or invalid token"},
    403: {"model": ErrorOut, "description": "Not allowed for this curriculum"},
    404: {"model": ErrorOut, "description": "Not found"},
    409: {
        "model": ErrorOut,
        "description": "EDIT_REVISION_CONFLICT (stale expected_edit_revision), published "
        "version, or LEGACY_DRAFT_NOT_MIGRATED",
    },
    413: {"model": ErrorOut, "description": "Request body larger than MAX_REQUEST_BYTES"},
    422: {"model": ErrorOut, "description": "Contract violation or graph integrity rule broken"},
}

kg_router = APIRouter(prefix="/kg", tags=["KG drafts"], responses=ERRORS)
catalog_router = APIRouter(tags=["Catalog"], responses={401: ERRORS[401]})


class Deps:
    """Wires the workflows to their PostgreSQL repository and policy for one request."""

    def __init__(self, session: SessionDep) -> None:
        self.repo = SqlAlchemyKGVersionRepository(session)
        self.policy = CurriculumAccessPolicy(session)

    def __getitem__(self, workflow):
        return workflow(self.repo, self.policy)


WorkflowDeps = Annotated[Deps, Depends()]


def _schema_ok(schema: str) -> None:
    tracing.record("schema_validation", "ok", f"{schema} valid", schema=schema)


# --- transport -> application ------------------------------------------------------------
def _to_input(body: V2GraphSave) -> service.GraphSaveInput:
    _schema_ok("V2GraphSave (Draft 2020-12 contract)")
    return service.GraphSaveInput(
        schema_version=body.schema_version,
        expected_edit_revision=body.expected_edit_revision,
        title_provided=body.title_provided,
        title=body.title,
        nodes=tuple(
            NodeSpec(n.id, n.kind.value, n.properties, n.source_refs) for n in body.content.nodes
        ),
        edges=tuple(
            EdgeSpec(e.id, e.source, e.target, e.kind.value, e.properties, e.source_refs)
            for e in body.content.edges
        ),
        layout=LayoutSpec(
            positions={k: (p.x, p.y) for k, p in body.layout.positions.items()},
            viewport=(body.layout.viewport.x, body.layout.viewport.y, body.layout.viewport.zoom),
        ),
    )


# --- domain -> transport -----------------------------------------------------------------
def _content_out(content: GraphContent) -> GraphContentOut:
    return GraphContentOut(
        nodes=[
            GraphNodeOut(
                id=n.id,
                kind=n.kind,
                properties=dict(n.properties),
                source_refs=[dict(r) for r in n.source_refs],
            )
            for n in content.nodes
        ],
        edges=[
            GraphEdgeOut(
                id=e.id,
                source=e.source,
                target=e.target,
                kind=e.kind,
                properties=dict(e.properties),
                source_refs=[dict(r) for r in e.source_refs],
            )
            for e in content.edges
        ],
    )


def _layout_out(layout: GraphLayout) -> GraphLayoutOut:
    return GraphLayoutOut(
        positions={k: PositionOut(x=p.x, y=p.y) for k, p in layout.positions.items()},
        viewport=ViewportOut(x=layout.viewport.x, y=layout.viewport.y, zoom=layout.viewport.zoom),
    )


def _draft_out(draft: KGDraft) -> dict:
    version = draft.current_version
    assert version is not None and draft.layout is not None
    return dict(
        id=draft.id,
        curriculum_id=draft.curriculum_id,
        title=draft.title,
        schema_version=draft.schema_version,
        edit_revision=draft.edit_revision,
        version_id=version.id,
        version_number=version.number,
        status=version.status.value,
        based_on_version_id=version.based_on_version_id,
        content=_content_out(version.content),
        layout=_layout_out(draft.layout),
        created_by=draft.created_by,
        created_at=draft.created_at,
        updated_by=draft.updated_by,
        updated_at=draft.updated_at,
    )


def _save_out(result: service.SaveResult) -> KGDraftSaveOut:
    plan = result.plan
    return KGDraftSaveOut(
        **_draft_out(result.draft),
        changes=SaveChangesOut(
            previous_edit_revision=plan.expected_edit_revision,
            content_changed=plan.content_changed,
            layout_changed=plan.layout_changed,
            title_changed=plan.title_changed,
            version_created=plan.new_version is not None,
            outbox_event_id=result.outbox_event_id,
        ),
    )


def _version_out(version: KGVersion) -> KGVersionOut:
    return KGVersionOut(
        version_id=version.id,
        draft_id=version.draft_id,
        curriculum_id=version.curriculum_id,
        number=version.number,
        status=version.status.value,
        based_on_version_id=version.based_on_version_id,
        schema_version=version.schema_version,
        edit_revision=version.edit_revision,
        content=_content_out(version.content),
        layout=_layout_out(version.layout),
        created_by=version.created_by,
        created_at=version.created_at,
    )


SaveBody = Annotated[V2GraphSave, Body(openapi_examples=examples.POST_EXAMPLES)]
UpdateBody = Annotated[V2GraphSave, Body(openapi_examples=examples.PUT_EXAMPLES)]


@kg_router.post("/drafts", status_code=201, response_model=KGDraftSaveOut)
def create_draft(
    body: SaveBody,
    curriculum_id: Annotated[
        str,
        Query(
            min_length=1,
            max_length=64,
            description="Authorised curriculum the new draft belongs to (not in the body: "
            "V2GraphSave forbids extra fields). Example: curriculum-math-06",
        ),
    ],
    actor: CurrentActor,
    deps: WorkflowDeps,
    response: Response,
):
    """CreateDraft: initialise a draft (edit revision 0) and save its first graph.

    `expected_edit_revision` must be 0. The response carries `edit_revision` 1 and
    semantic version 1.
    """
    cmd = service.CreateDraftCommand(curriculum_id, _to_input(body))
    result = deps[service.CreateDraft](cmd, actor)
    response.headers["Location"] = f"/kg/drafts/{result.draft.id}"
    return _save_out(result)


@kg_router.get("/drafts", response_model=list[DraftSummaryOut])
def list_drafts(
    actor: CurrentActor,
    deps: WorkflowDeps,
    curriculum_id: Annotated[str | None, Query(max_length=64)] = None,
):
    """ListDrafts: non-deleted drafts, optionally for one curriculum."""
    _schema_ok("query: curriculum_id")
    summaries = deps[service.ListDrafts](curriculum_id, actor)
    return [
        DraftSummaryOut(
            id=s.draft_id,
            curriculum_id=s.curriculum_id,
            title=s.title,
            edit_revision=s.edit_revision,
            version_id=s.version_id,
            version_number=s.version_number,
            status=s.status.value if s.status else None,
            node_count=s.node_count,
            edge_count=s.edge_count,
            legacy_migration=s.legacy_migration,
            created_by=s.created_by,
            created_at=s.created_at,
            updated_by=s.updated_by,
            updated_at=s.updated_at,
        )
        for s in summaries
    ]


@kg_router.get("/drafts/{draft_id}", response_model=KGDraftOut)
def get_draft(draft_id: uuid.UUID, actor: CurrentActor, deps: WorkflowDeps):
    """GetDraft: current content, current layout and the edit revision to send next."""
    _schema_ok("path: draft_id (UUID)")
    return KGDraftOut(**_draft_out(deps[service.GetDraft](draft_id, actor)))


@kg_router.put("/drafts/{draft_id}", response_model=KGDraftSaveOut)
def save_draft(draft_id: uuid.UUID, body: UpdateBody, actor: CurrentActor, deps: WorkflowDeps):
    """SaveDraft: replace the draft with the complete snapshot in the body.

    Full-snapshot semantics: nodes/edges/positions not in the body are removed. A
    semantic change creates a new immutable version; a layout/title-only change does
    not. Every accepted save advances edit_revision by one (stale -> 409).
    """
    cmd = service.SaveDraftCommand(draft_id, _to_input(body))
    return _save_out(deps[service.SaveDraft](cmd, actor))


@kg_router.delete("/drafts/{draft_id}", status_code=204)
def delete_draft(
    draft_id: uuid.UUID,
    actor: CurrentActor,
    deps: WorkflowDeps,
    expected_edit_revision: Annotated[
        int | None,
        Query(ge=0, description="Optional: delete only if the draft is still at this revision"),
    ] = None,
):
    """DeleteDraft: soft delete; every version stays as history."""
    _schema_ok("path: draft_id (UUID)")
    deps[service.DeleteDraft](draft_id, actor, expected_edit_revision)
    return Response(status_code=204)


@kg_router.get("/drafts/{draft_id}/versions", response_model=list[VersionSummaryOut])
def list_versions(draft_id: uuid.UUID, actor: CurrentActor, deps: WorkflowDeps):
    """Semantic version history, newest first (layout-only saves do not appear)."""
    _schema_ok("path: draft_id (UUID)")
    return [
        VersionSummaryOut(
            version_id=v.version_id,
            draft_id=v.draft_id,
            number=v.number,
            status=v.status.value,
            based_on_version_id=v.based_on_version_id,
            schema_version=v.schema_version,
            edit_revision=v.edit_revision,
            created_by=v.created_by,
            created_at=v.created_at,
            node_count=v.node_count,
            edge_count=v.edge_count,
            is_current=v.is_current,
        )
        for v in deps[service.ListVersions](draft_id, actor)
    ]


@kg_router.get("/versions/{version_id}", response_model=KGVersionOut)
def get_version(version_id: uuid.UUID, actor: CurrentActor, deps: WorkflowDeps):
    """One immutable snapshot: content plus the layout at the time it was created."""
    _schema_ok("path: version_id (UUID)")
    return _version_out(deps[service.GetVersion](version_id, actor))


# --- Catalog (reference data for the editor) -------------------------------------
@catalog_router.get("/auth/me", response_model=MeOut)
def me(actor: CurrentActor, deps: WorkflowDeps):
    return MeOut(
        user_id=actor.user_id,
        display_name=actor.display_name,
        role=actor.role,
        editable_curricula=deps.policy.editable_curricula(actor),
    )


@catalog_router.get("/curricula", response_model=list[CurriculumOut])
def list_curricula(actor: CurrentActor, deps: WorkflowDeps):
    return [
        CurriculumOut(id=c.id, title=c.title, can_edit=deps.policy.can(actor, Action.EDIT, c.id))
        for c in deps.repo.list_curricula()
    ]


@catalog_router.get("/curricula/{curriculum_id}/slos", response_model=list[SLOOut])
def list_slos(curriculum_id: str, actor: CurrentActor, deps: WorkflowDeps):
    if deps.repo.get_curriculum(curriculum_id) is None:
        raise CurriculumNotFound(
            f"Curriculum '{curriculum_id}' does not exist.", {"curriculum_id": curriculum_id}
        )
    return [
        SLOOut(id=s.id, curriculum_id=s.curriculum_id, title=s.title)
        for s in deps.repo.list_slos(curriculum_id)
    ]
