"""Idempotent demo data for the KG draft PoC (its_poc / its_poc_test only).

Educational relationships here are demonstration data, not a validated curriculum.
Tokens are development-only; the database stores only their SHA-256 hashes.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.interface.auth import hash_token
from app.persistence.models import (
    ApiTokenRow,
    CurriculumEditorRow,
    CurriculumRow,
    GraphEdgeRow,
    GraphNodeRow,
    KGDraftRow,
    KGVersionRow,
    SLORow,
    UserRow,
    VersionLayoutRow,
)

MATH = "curriculum-math-06"
SCIENCE = "curriculum-sci-06"

CURRICULA = [
    {"id": MATH, "title": "Mathematics, Grade 6 (demo)"},
    {"id": SCIENCE, "title": "Science, Grade 6 (demo)"},
]
SLOS = [
    {"id": "SLO-MATH-001", "curriculum_id": MATH, "title": "Understand whole numbers"},
    {"id": "SLO-MATH-002", "curriculum_id": MATH, "title": "Identify factors and multiples"},
    {"id": "SLO-MATH-003", "curriculum_id": MATH, "title": "Understand fractions"},
    {
        "id": "SLO-MATH-004",
        "curriculum_id": MATH,
        "title": "Add fractions with unlike denominators",
    },
    {"id": "SLO-SCI-001", "curriculum_id": SCIENCE, "title": "Describe states of matter"},
]
USERS = [
    {"id": "teacher-001", "display_name": "Demo Teacher A (Math editor)", "role": "teacher"},
    {"id": "teacher-002", "display_name": "Demo Teacher B (no Math rights)", "role": "teacher"},
    {"id": "viewer-001", "display_name": "Demo Viewer (read-only)", "role": "viewer"},
]
# DEVELOPMENT-ONLY demo tokens (documented in docs/poc/kg-draft-crud).
DEV_TOKENS = {
    "dev-token-teacher-001": "teacher-001",
    "dev-token-teacher-002": "teacher-002",
    "dev-token-viewer-001": "viewer-001",
}
EDITORS = [
    {"curriculum_id": MATH, "user_id": "teacher-001"},
    {"curriculum_id": SCIENCE, "user_id": "teacher-002"},
]

# A published version, used to show that published versions are immutable.
PUBLISHED_DRAFT_ID = uuid.UUID("00000000-0000-4000-8000-00000000d001")
PUBLISHED_VERSION_ID = uuid.UUID("00000000-0000-4000-8000-00000000a001")
PUBLISHED_NODE_A = uuid.UUID("00000000-0000-4000-8000-0000000000a1")
PUBLISHED_NODE_B = uuid.UUID("00000000-0000-4000-8000-0000000000a3")
PUBLISHED_EDGE = uuid.UUID("00000000-0000-4000-8000-0000000000e1")


def _upsert(session: Session, model, rows: list[dict]) -> None:
    session.execute(insert(model).values(rows).on_conflict_do_nothing())


def seed(session: Session) -> dict[str, int]:
    _upsert(session, CurriculumRow, CURRICULA)
    _upsert(session, SLORow, SLOS)
    _upsert(session, UserRow, USERS)
    _upsert(
        session,
        ApiTokenRow,
        [
            {"token_sha256": hash_token(t), "user_id": u, "label": f"dev token for {u}"}
            for t, u in DEV_TOKENS.items()
        ],
    )
    _upsert(session, CurriculumEditorRow, EDITORS)

    if session.get(KGDraftRow, PUBLISHED_DRAFT_ID) is None:
        layout = {
            "positions": {
                str(PUBLISHED_NODE_A): {"x": 120, "y": 160},
                str(PUBLISHED_NODE_B): {"x": 420, "y": 160},
            },
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        }
        draft = KGDraftRow(
            id=PUBLISHED_DRAFT_ID,
            curriculum_id=MATH,
            title="Published reference graph (demo)",
            schema_version=2,
            edit_revision=1,
            layout=layout,
            current_version_id=None,
            current_number=0,
            created_by="teacher-001",
            updated_by="teacher-001",
        )
        session.add(draft)
        session.flush()
        session.add(
            KGVersionRow(
                id=PUBLISHED_VERSION_ID,
                draft_id=PUBLISHED_DRAFT_ID,
                curriculum_id=MATH,
                number=1,
                status="published",
                based_on_version_id=None,
                schema_version=2,
                edit_revision=1,
                created_by="teacher-001",
            )
        )
        session.flush()
        session.add_all(
            [
                GraphNodeRow(
                    version_id=PUBLISHED_VERSION_ID,
                    node_id=PUBLISHED_NODE_A,
                    ordinal=0,
                    kind="SLO",
                    properties={"slo_id": "SLO-MATH-001", "statement": "Understand whole numbers"},
                    source_refs=[],
                ),
                GraphNodeRow(
                    version_id=PUBLISHED_VERSION_ID,
                    node_id=PUBLISHED_NODE_B,
                    ordinal=1,
                    kind="SLO",
                    properties={"slo_id": "SLO-MATH-003", "statement": "Understand fractions"},
                    source_refs=[],
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                GraphEdgeRow(
                    version_id=PUBLISHED_VERSION_ID,
                    edge_id=PUBLISHED_EDGE,
                    ordinal=0,
                    source_node_id=PUBLISHED_NODE_A,
                    target_node_id=PUBLISHED_NODE_B,
                    kind="PREREQUISITE_FOR",
                    properties={},
                    source_refs=[],
                ),
                VersionLayoutRow(
                    version_id=PUBLISHED_VERSION_ID,
                    positions=layout["positions"],
                    viewport=layout["viewport"],
                ),
            ]
        )
        session.flush()
        draft.current_version_id = PUBLISHED_VERSION_ID
        draft.current_number = 1
    session.commit()

    def count(model) -> int:
        return len(session.scalars(select(model)).all())

    return {
        "curricula": count(CurriculumRow),
        "slos": count(SLORow),
        "users": count(UserRow),
        "api_tokens": count(ApiTokenRow),
        "curriculum_editors": count(CurriculumEditorRow),
    }
