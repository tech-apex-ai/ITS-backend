"""Migration 0002 on real V1 rows: downgrade its_poc_test, insert V1 data, upgrade to head.

Checks that supported V1 drafts are migrated without inventing data and that drafts
with relationship types that have no approved V2 mapping are isolated, not mangled.
"""

import uuid

import pytest
from alembic import command
from sqlalchemy import text

from tests.integration.conftest import TEACHER

pytestmark = pytest.mark.integration

V1 = "kg_draft_poc_0001"
NAMESPACE = uuid.UUID("6f1b0c3e-5a2d-4c8e-9b7a-2d4f8e1c0a51")
KG_TABLES = (
    "outbox_events, audit_log, kg_legacy_migration_issues, kg_version_layouts, kg_graph_edges, "
    "kg_graph_nodes, edges, kg_nodes, kg_versions, kg_drafts"
)
OK_DRAFT = uuid.UUID("5a000000-0000-4000-8000-000000000001")
OK_V1 = uuid.UUID("5a000000-0000-4000-8000-0000000000a1")
OK_V2 = uuid.UUID("5a000000-0000-4000-8000-0000000000a2")
BAD_DRAFT = uuid.UUID("5b000000-0000-4000-8000-000000000001")
BAD_V1 = uuid.UUID("5b000000-0000-4000-8000-0000000000a1")


def node_uuid(draft: uuid.UUID, slo: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{draft}:node:{slo}"))


def insert_v1(conn) -> None:
    def x(sql, **params):
        conn.execute(text(sql), params)

    for draft, versions in ((OK_DRAFT, (OK_V1, OK_V2)), (BAD_DRAFT, (BAD_V1,))):
        x(
            "INSERT INTO kg_drafts (id, curriculum_id, current_number, created_by, updated_by) "
            "VALUES (:d, 'curriculum-math-06', 0, 'teacher-001', 'teacher-001')",
            d=draft,
        )
        for number, version in enumerate(versions, start=1):
            x(
                "INSERT INTO kg_versions (id, draft_id, curriculum_id, number, status, "
                "based_on_version_id, created_by) VALUES (:v, :d, 'curriculum-math-06', :n, "
                "'draft', :b, 'teacher-001')",
                v=version,
                d=draft,
                n=number,
                b=versions[number - 2] if number > 1 else None,
            )
        x(
            "UPDATE kg_drafts SET current_version_id = :v, current_number = :n WHERE id = :d",
            v=versions[-1],
            n=len(versions),
            d=draft,
        )

    def node(version, slo, x_, y_):
        x(
            "INSERT INTO kg_nodes (version_id, slo_id, x, y) VALUES (:v, :s, :x, :y)",
            v=version,
            s=slo,
            x=x_,
            y=y_,
        )

    def edge(version, a, b, kind):
        x(
            "INSERT INTO edges (version_id, from_slo_id, to_slo_id, type, created_by) "
            "VALUES (:v, :a, :b, :t, 'teacher-001')",
            v=version,
            a=a,
            b=b,
            t=kind,
        )

    node(OK_V1, "SLO-MATH-001", 10.0, 20.0)
    node(OK_V1, "SLO-MATH-002", 110.0, 20.0)
    edge(OK_V1, "SLO-MATH-001", "SLO-MATH-002", "prerequisite")
    node(OK_V2, "SLO-MATH-001", 15.5, 25.0)
    node(OK_V2, "SLO-MATH-002", 110.0, 20.0)
    node(OK_V2, "SLO-MATH-003", 210.0, -40.0)
    edge(OK_V2, "SLO-MATH-001", "SLO-MATH-002", "prerequisite")
    edge(OK_V2, "SLO-MATH-002", "SLO-MATH-003", "prerequisite")

    node(BAD_V1, "SLO-MATH-001", 0.0, 0.0)
    node(BAD_V1, "SLO-MATH-003", 50.0, 0.0)
    node(BAD_V1, "SLO-MATH-004", 100.0, 0.0)
    edge(BAD_V1, "SLO-MATH-001", "SLO-MATH-003", "prerequisite")
    edge(BAD_V1, "SLO-MATH-003", "SLO-MATH-004", "related")


@pytest.fixture
def migrated(db, test_engine, alembic_cfg):
    """V1 data upgraded through migration 0002. Always leaves the database at head."""
    with test_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {KG_TABLES} RESTART IDENTITY CASCADE"))
    try:
        command.downgrade(alembic_cfg, V1)
        with test_engine.begin() as conn:
            insert_v1(conn)
        command.upgrade(alembic_cfg, "head")
        yield test_engine
    finally:
        command.upgrade(alembic_cfg, "head")


def rows(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).all()


def test_supported_v1_draft_is_migrated_faithfully(migrated):
    draft = rows(
        migrated,
        "SELECT legacy_migration, edit_revision, schema_version, title, layout "
        "FROM kg_drafts WHERE id = :d",
        d=OK_DRAFT,
    )[0]
    assert draft.legacy_migration == "migrated"
    assert draft.edit_revision == 2  # one per V1 version
    assert draft.title is None  # V1 had no title: nothing is invented
    a, b, c = (node_uuid(OK_DRAFT, s) for s in ("SLO-MATH-001", "SLO-MATH-002", "SLO-MATH-003"))
    assert draft.layout == {
        "positions": {
            a: {"x": 15.5, "y": 25.0},
            b: {"x": 110.0, "y": 20.0},
            c: {"x": 210.0, "y": -40.0},
        },
        "viewport": {"x": 0, "y": 0, "zoom": 1},
    }

    # Deterministic node ids: the same SLO has the same UUID in both versions.
    nodes = rows(
        migrated,
        "SELECT version_id, node_id::text AS node_id, kind, properties FROM kg_graph_nodes "
        "WHERE version_id IN (:v1, :v2) ORDER BY version_id, ordinal",
        v1=OK_V1,
        v2=OK_V2,
    )
    by_version = {}
    for n in nodes:
        by_version.setdefault(n.version_id, []).append(n)
    assert [n.node_id for n in by_version[OK_V1]] == [a, b]
    assert [n.node_id for n in by_version[OK_V2]] == [a, b, c]
    assert {n.kind for n in nodes} == {"SLO"}
    assert by_version[OK_V2][2].properties == {"slo_id": "SLO-MATH-003"}

    # prerequisite(from, to) -> PREREQUISITE_FOR(source=from, target=to)
    edges = rows(
        migrated,
        "SELECT source_node_id::text AS src, target_node_id::text AS dst, kind "
        "FROM kg_graph_edges WHERE version_id = :v ORDER BY ordinal",
        v=OK_V2,
    )
    assert [(e.src, e.dst, e.kind) for e in edges] == [
        (a, b, "PREREQUISITE_FOR"),
        (b, c, "PREREQUISITE_FOR"),
    ]
    snap = rows(migrated, "SELECT positions FROM kg_version_layouts WHERE version_id = :v", v=OK_V1)
    assert snap[0].positions == {a: {"x": 10.0, "y": 20.0}, b: {"x": 110.0, "y": 20.0}}


def test_migrated_draft_works_through_the_api(migrated, client):
    got = client.get(f"/kg/drafts/{OK_DRAFT}", headers=TEACHER)
    assert got.status_code == 200, got.json()
    body = got.json()
    assert body["edit_revision"] == 2 and body["version_number"] == 2
    save = {"expected_edit_revision": 2, "content": body["content"], "layout": body["layout"]}
    save["layout"]["viewport"] = {"x": 5, "y": 5, "zoom": 1.5}
    r = client.put(f"/kg/drafts/{OK_DRAFT}", json=save, headers=TEACHER)
    assert r.status_code == 200, r.json()
    assert r.json()["edit_revision"] == 3 and r.json()["changes"]["version_created"] is False
    old = client.get(f"/kg/versions/{OK_V1}", headers=TEACHER).json()
    assert len(old["content"]["nodes"]) == 2


def test_unsupported_v1_draft_is_isolated_not_mangled(migrated, client):
    draft = rows(
        migrated,
        "SELECT legacy_migration, edit_revision FROM kg_drafts WHERE id = :d",
        d=BAD_DRAFT,
    )[0]
    assert draft.legacy_migration == "unsupported" and draft.edit_revision == 1
    issues = rows(
        migrated,
        "SELECT version_id, legacy_type FROM kg_legacy_migration_issues WHERE draft_id = :d",
        d=BAD_DRAFT,
    )
    assert [(i.version_id, i.legacy_type) for i in issues] == [(BAD_V1, "related")]
    # No partial V2 graph was written, and the V1 rows are untouched.
    assert rows(migrated, "SELECT 1 FROM kg_graph_nodes WHERE version_id = :v", v=BAD_V1) == []
    assert len(rows(migrated, "SELECT 1 FROM kg_nodes WHERE version_id = :v", v=BAD_V1)) == 3
    legacy_edges = rows(
        migrated, "SELECT type FROM edges WHERE version_id = :v ORDER BY id", v=BAD_V1
    )
    assert [e.type for e in legacy_edges] == ["prerequisite", "related"]

    for path in (f"/kg/drafts/{BAD_DRAFT}", f"/kg/versions/{BAD_V1}"):
        r = client.get(path, headers=TEACHER)
        assert r.status_code == 409 and r.json()["error"]["code"] == "LEGACY_DRAFT_NOT_MIGRATED"
    put = client.put(
        f"/kg/drafts/{BAD_DRAFT}",
        json={
            "expected_edit_revision": 1,
            "content": {},
            "layout": {"viewport": {"x": 0, "y": 0, "zoom": 1}},
        },
        headers=TEACHER,
    )
    assert put.status_code == 409 and put.json()["error"]["code"] == "LEGACY_DRAFT_NOT_MIGRATED"
    listed = client.get("/kg/drafts", headers=TEACHER).json()
    isolated = next(d for d in listed if d["id"] == str(BAD_DRAFT))
    assert isolated["legacy_migration"] == "unsupported"
