"""The seed against real PostgreSQL (its_seed_test): creation, idempotency, safety."""

import copy
import json
import threading
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

import seed

pytestmark = pytest.mark.integration

RAW = json.loads(seed.DEFAULT_FIXTURE.read_text(encoding="utf-8"))
FIXTURE = seed.parse_fixture(RAW)
PLAN = seed.build_graph(FIXTURE)
DRAFT = PLAN.draft_id


def run(sessions, fixture=FIXTURE, env="test"):
    return seed.run_seed(sessions, fixture, app_env=env)


def sql(sessions, statement, **params):
    with sessions.begin() as session:
        result = session.execute(text(statement), params)
        return result.all() if result.returns_rows else []


def counts(sessions) -> dict[str, int]:
    """Seed-managed rows only (filtered by subject code and the demo draft id)."""
    row = sql(
        sessions,
        """
        SELECT
          (SELECT count(*) FROM subjects WHERE code = 'SCI') AS subjects,
          (SELECT count(*) FROM grade_levels WHERE level BETWEEN 1 AND 6) AS grade_levels,
          (SELECT count(*) FROM grade_subjects gs JOIN subjects s ON s.id = gs.subject_id
            WHERE s.code = 'SCI') AS grade_subjects,
          (SELECT count(*) FROM slos o JOIN grade_subjects gs ON gs.id = o.grade_subject_id
            JOIN subjects s ON s.id = gs.subject_id WHERE s.code = 'SCI') AS slos,
          (SELECT count(*) FROM kg_drafts WHERE id = :d) AS drafts,
          (SELECT count(*) FROM kg_versions WHERE draft_id = :d) AS versions,
          (SELECT count(*) FROM kg_nodes n JOIN kg_versions v ON v.id = n.version_id
            WHERE v.draft_id = :d) AS nodes,
          (SELECT count(*) FROM kg_edges e JOIN kg_versions v ON v.id = e.version_id
            WHERE v.draft_id = :d) AS edges,
          (SELECT count(*) FROM kg_node_positions p JOIN kg_layouts l ON l.id = p.layout_id
            WHERE l.draft_id = :d) AS positions,
          (SELECT count(*) FROM kg_edit_history WHERE draft_id = :d) AS history,
          (SELECT edit_revision FROM kg_drafts WHERE id = :d) AS edit_revision
        """,
        d=DRAFT,
    )[0]
    return dict(row._mapping)


SEEDED = {
    "subjects": 1,
    "grade_levels": 6,
    "grade_subjects": 6,
    "slos": 311,
    "drafts": 1,
    "versions": 1,
    "nodes": 451,
    "edges": 491,
    "positions": 451,
    "history": 1,
    "edit_revision": 1,
}
EMPTY = dict.fromkeys(SEEDED, 0) | {"edit_revision": None}


def identities(sessions) -> dict[str, set]:
    return {
        "subjects": {r[0] for r in sql(sessions, "SELECT id FROM subjects")},
        "grade_levels": {r[0] for r in sql(sessions, "SELECT id FROM grade_levels")},
        "slos": {r[0] for r in sql(sessions, "SELECT id FROM slos")},
        "versions": {r[0] for r in sql(sessions, "SELECT id FROM kg_versions")},
        "nodes": {r[0] for r in sql(sessions, "SELECT node_id FROM kg_nodes")},
        "edges": {r[0] for r in sql(sessions, "SELECT edge_id FROM kg_edges")},
    }


# --- first and second run ------------------------------------------------------------------
def test_first_run_creates_the_curriculum_and_the_demo_graph(sessions):
    report = run(sessions)
    assert counts(sessions) == SEEDED
    assert (report.subjects.created, report.grade_levels.created) == (1, 6)
    assert (report.grade_subjects.created, report.slos.created) == (6, 311)
    assert report.draft_created and report.version_created and report.committed
    assert (report.nodes_created, report.edges_created, report.positions_created) == (
        451,
        491,
        451,
    )
    assert not report.discrepancies and not report.warnings
    grades = sql(sessions, "SELECT level, name FROM grade_levels ORDER BY level")
    assert [tuple(g) for g in grades] == [(n, f"Stage {n}") for n in range(1, 7)]


def test_seeded_graph_is_a_consistent_first_save(sessions):
    run(sessions)
    draft = sql(
        sessions,
        "SELECT d.edit_revision, d.current_version_id, d.title, d.created_by, s.code "
        "FROM kg_drafts d JOIN subjects s ON s.id = d.subject_id WHERE d.id = :d",
        d=DRAFT,
    )[0]
    assert tuple(draft) == (1, PLAN.version_id, PLAN.title, seed.DEV_SEED_ACTOR, "SCI")
    version = sql(
        sessions,
        "SELECT number, status, content_hash, based_on_version_id FROM kg_versions WHERE id = :v",
        v=PLAN.version_id,
    )[0]
    assert tuple(version) == (1, "draft", PLAN.content_hash, None)
    layout = sql(
        sessions,
        "SELECT version_id, viewport_x, viewport_y, zoom FROM kg_layouts WHERE draft_id = :d",
        d=DRAFT,
    )[0]
    assert tuple(layout) == (PLAN.version_id, 0.0, 0.0, 1.0)
    history = sql(
        sessions,
        "SELECT edit_revision, version_id, change_type, title_snapshot, layout_snapshot "
        "FROM kg_edit_history WHERE draft_id = :d",
        d=DRAFT,
    )[0]
    assert tuple(history[:4]) == (1, PLAN.version_id, "created", PLAN.title)
    assert history[4] == PLAN.layout_snapshot()
    unpositioned = sql(
        sessions,
        "SELECT count(*) FROM kg_nodes n WHERE n.version_id = :v AND NOT EXISTS "
        "(SELECT 1 FROM kg_node_positions p WHERE p.version_id = n.version_id "
        "AND p.node_id = n.node_id)",
        v=PLAN.version_id,
    )[0][0]
    assert unpositioned == 0


def test_every_slo_node_matches_a_catalog_slo(sessions):
    run(sessions)
    missing = sql(
        sessions,
        """
        SELECT n.properties->>'code' FROM kg_nodes n
        WHERE n.version_id = :v AND n.kind = 'SLO' AND NOT EXISTS (
          SELECT 1 FROM slos o
          JOIN grade_subjects gs ON gs.id = o.grade_subject_id
          JOIN grade_levels g ON g.id = gs.grade_level_id
          JOIN subjects s ON s.id = gs.subject_id
          WHERE s.code = n.properties->>'subject_code'
            AND g.level = (n.properties->>'grade_level')::int
            AND o.code = n.properties->>'code'
            AND o.title = n.properties->>'statement')
        """,
        v=PLAN.version_id,
    )
    assert missing == []


def test_second_run_reuses_everything_and_changes_nothing(sessions):
    run(sessions)
    before = identities(sessions)
    report = run(sessions)
    assert counts(sessions) == SEEDED
    assert identities(sessions) == before
    assert (report.subjects.created, report.subjects.reused) == (0, 1)
    assert (report.grade_levels.created, report.grade_levels.reused) == (0, 6)
    assert (report.grade_subjects.created, report.grade_subjects.reused) == (0, 6)
    assert (report.slos.created, report.slos.reused) == (0, 311)
    assert not report.draft_created and not report.version_created
    assert (report.nodes_created, report.edges_created, report.positions_created) == (0, 0, 0)
    assert (report.edit_revision, report.current_version) == (1, 1)
    assert not report.discrepancies and not report.warnings
    assert "Draft created: no" in seed.format_report(report)


# --- coexistence with other data ---------------------------------------------------------
def test_an_unrelated_graph_of_the_same_subject_does_not_block_the_demo(sessions):
    sql(sessions, "INSERT INTO subjects (code, name) VALUES ('SCI', 'Science')")
    other = sql(
        sessions,
        "INSERT INTO kg_drafts (subject_id, title, created_by, updated_by) "
        "SELECT id, 'My own science graph', 'teacher-1', 'teacher-1' FROM subjects "
        "WHERE code = 'SCI' RETURNING id",
    )[0][0]
    report = run(sessions)
    assert report.subjects.reused == 1 and report.draft_created
    assert counts(sessions) == SEEDED
    assert sql(sessions, "SELECT title FROM kg_drafts WHERE id = :o", o=other)[0][0] == (
        "My own science graph"
    )


def test_existing_records_and_user_edits_are_never_overwritten(sessions):
    run(sessions)
    sql(sessions, "UPDATE subjects SET name = 'Science (edited)' WHERE code = 'SCI'")
    sql(sessions, "UPDATE grade_levels SET name = 'Grade 1' WHERE level = 1")
    sql(sessions, "UPDATE slos SET title = 'Edited by a teacher' WHERE code = '1TWSp.01'")
    sql(
        sessions, "UPDATE kg_drafts SET title = 'Renamed', edit_revision = 2 WHERE id = :d", d=DRAFT
    )
    sql(sessions, "UPDATE kg_node_positions SET x = 12345 WHERE node_id = :n", n=PLAN.nodes[0].id)

    report = run(sessions)

    assert sql(sessions, "SELECT name FROM subjects WHERE code = 'SCI'")[0][0] == (
        "Science (edited)"
    )
    assert sql(sessions, "SELECT name FROM grade_levels WHERE level = 1")[0][0] == "Grade 1"
    assert sql(sessions, "SELECT title FROM slos WHERE code = '1TWSp.01'")[0][0] == (
        "Edited by a teacher"
    )
    assert tuple(
        sql(sessions, "SELECT title, edit_revision FROM kg_drafts WHERE id = :d", d=DRAFT)[0]
    ) == ("Renamed", 2)
    assert sql(sessions, "SELECT x FROM kg_node_positions WHERE node_id = :n", n=PLAN.nodes[0].id)[
        0
    ][0] == (12345)
    assert (report.subjects.differs, report.grade_levels.differs, report.slos.differs) == (1, 1, 1)
    assert len(report.discrepancies) == 3
    assert any("edited since seeding (revision 2)" in w for w in report.warnings)
    assert counts(sessions) == SEEDED | {"edit_revision": 2}


# --- fixture edges -------------------------------------------------------------------------
def test_cross_grade_prerequisites_are_stored_and_related_is_excluded(sessions):
    data = copy.deepcopy(RAW)
    data["demo_kg"]["edges"] = [
        ["1Bs.01", "3Bs.01", "prerequisite"],
        ["3Bs.01", "3Bp.02", "related"],
    ]
    report = run(sessions, seed.parse_fixture(data))
    assert report.edges_created == 492
    assert any("related" in w for w in report.warnings)
    edges = sql(
        sessions,
        """
        SELECT s.properties->>'code', t.properties->>'code' FROM kg_edges e
        JOIN kg_nodes s ON s.version_id = e.version_id AND s.node_id = e.source_id
        JOIN kg_nodes t ON t.version_id = e.version_id AND t.node_id = e.target_id
        WHERE e.version_id = :v AND e.kind = 'PREREQUISITE_FOR'
        """,
        v=PLAN.version_id,
    )
    assert [tuple(e) for e in edges] == [("1Bs.01", "3Bs.01")]


# --- atomicity and safety ------------------------------------------------------------------
def test_a_failure_after_all_inserts_rolls_everything_back(sessions, monkeypatch):
    original = seed._create_demo_graph

    def fail_at_the_end(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("simulated failure before COMMIT")

    monkeypatch.setattr(seed, "_create_demo_graph", fail_at_the_end)
    with pytest.raises(RuntimeError, match="simulated"):
        run(sessions)
    assert counts(sessions) == EMPTY


def test_database_rejection_of_invalid_graph_data_rolls_everything_back(sessions, monkeypatch):
    plan = seed.build_graph(FIXTURE)
    plan.edges.append(seed.PlannedEdge(uuid.uuid4(), "HAS_SLO", plan.nodes[0].id, uuid.uuid4()))
    monkeypatch.setattr(seed, "build_graph", lambda fixture: plan)
    monkeypatch.setattr(seed, "validate_graph", lambda plan: None)  # let the database judge
    with pytest.raises(IntegrityError, match="fk_kg_edges_target_node"):
        run(sessions)
    assert counts(sessions) == EMPTY


def test_invalid_graph_is_rejected_before_anything_is_written(sessions, monkeypatch):
    plan = seed.build_graph(FIXTURE)
    plan.viewport = (0.0, 0.0, -1.0)
    monkeypatch.setattr(seed, "build_graph", lambda fixture: plan)
    with pytest.raises(seed.SeedDataError):
        run(sessions)
    assert counts(sessions) == EMPTY


@pytest.mark.parametrize("env", ["production", "staging", ""])
def test_production_and_unknown_environments_are_refused(sessions, env):
    with pytest.raises(seed.SeedRefused):
        run(sessions, env=env)
    assert counts(sessions) == EMPTY


def test_a_database_not_at_the_migration_head_is_refused(sessions):
    head = seed.head_revision()
    sql(sessions, "UPDATE alembic_version SET version_num = 'not-head'")
    try:
        with pytest.raises(seed.SeedRefused, match="expected"):
            run(sessions)
        assert counts(sessions) == EMPTY
    finally:
        sql(sessions, "UPDATE alembic_version SET version_num = :h", h=head)


def test_seeded_rows_stay_protected_by_database_constraints(sessions):
    run(sessions)
    with pytest.raises(DBAPIError, match="append-only|not allowed|immutable"):
        sql(sessions, "DELETE FROM kg_nodes WHERE version_id = :v", v=PLAN.version_id)
    with pytest.raises(IntegrityError, match="uq_slos_grade_subject_code"):
        sql(
            sessions,
            "INSERT INTO slos (grade_subject_id, code, title) "
            "SELECT grade_subject_id, code, 'duplicate' FROM slos WHERE code = '1Bs.01'",
        )
    assert counts(sessions) == SEEDED


def test_concurrent_runs_create_each_record_exactly_once(sessions):
    results, errors = [], []
    barrier = threading.Barrier(3)

    def worker():
        barrier.wait()
        try:
            results.append(run(sessions))
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=120)
    assert errors == []
    assert counts(sessions) == SEEDED
    assert sum(r.draft_created for r in results) == 1
    assert sum(r.slos.created for r in results) == 311
    assert sum(r.subjects.created for r in results) == 1
