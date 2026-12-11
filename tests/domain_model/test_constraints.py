"""PostgreSQL integrity tests for the Step 6 schema (database its_test, rolled back)."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.domain_model.models import SLO, GradeLevel, GradeSubject, Subject
from tests.domain_model.conftest import (
    HASH,
    new_draft,
    new_edge,
    new_grade_subject,
    new_node,
    new_subject,
    new_version,
    run,
    set_current,
    violates,
)

pytestmark = pytest.mark.integration


# --- curriculum catalog -------------------------------------------------------------------
def test_valid_curriculum_records_via_the_orm(conn):
    with Session(bind=conn, join_transaction_mode="create_savepoint") as session:
        math = Subject(code="MATH", name="Mathematics")
        g6, g7 = GradeLevel(level=6, name="Grade 6"), GradeLevel(level=7, name="Grade 7")
        session.add_all([math, g6, g7])
        session.flush()
        m6 = GradeSubject(subject_id=math.id, grade_level_id=g6.id)
        m7 = GradeSubject(subject_id=math.id, grade_level_id=g7.id)
        session.add_all([m6, m7])
        session.flush()
        session.add_all(
            [
                SLO(grade_subject_id=m6.id, code="M6-FR-01", title="Compare fractions",
                    bloom_level="understand"),
                SLO(grade_subject_id=m7.id, code="M7-RA-01", title="Use ratios"),
            ]
        )  # fmt: skip
        session.flush()
        slos = session.scalars(select(SLO).order_by(SLO.code)).all()
    assert [(s.code, s.bloom_level) for s in slos] == [
        ("M6-FR-01", "understand"),
        ("M7-RA-01", None),
    ]
    assert all(s.created_at.tzinfo is not None for s in slos)  # timezone-aware, DB-generated


def test_duplicate_subject_code_rejected(conn):
    new_subject(conn, "MATH")
    violates(conn, "uq_subjects_code", "INSERT INTO subjects (code, name) VALUES ('MATH', 'x')")


def test_blank_codes_rejected(conn):
    violates(
        conn, "ck_subjects_code_not_blank", "INSERT INTO subjects (code, name) VALUES (' ', 'x')"
    )


def test_grade_offering_unique_per_subject_and_grade(conn):
    subject = new_subject(conn)
    gs = new_grade_subject(conn, subject, 6)
    grade = run(conn, "SELECT grade_level_id FROM grade_subjects WHERE id = :i", i=gs).scalar_one()
    violates(
        conn,
        "uq_grade_subjects_subject_grade",
        "INSERT INTO grade_subjects (subject_id, grade_level_id) VALUES (:s, :g)",
        s=subject,
        g=grade,
    )
    # The same grade level is shared by another subject.
    new_grade_subject(conn, new_subject(conn, "SCI"), 6)


def test_slo_code_unique_within_its_grade_offering_and_bloom_checked(conn):
    gs = new_grade_subject(conn, new_subject(conn))
    sql = "INSERT INTO slos (grade_subject_id, code, title, bloom_level) VALUES (:g, :c, 't', :b)"
    run(conn, sql, g=gs, c="S1", b="apply")
    violates(conn, "uq_slos_grade_subject_code", sql, g=gs, c="S1", b=None)
    violates(conn, "ck_slos_bloom_level", sql, g=gs, c="S2", b="memorise")


def test_invalid_foreign_keys_rejected(conn):
    violates(
        conn,
        "fk_slos_grade_subject_id_grade_subjects",
        "INSERT INTO slos (grade_subject_id, code, title) VALUES (:g, 'S', 't')",
        g=uuid.uuid4(),
    )
    violates(
        conn,
        "fk_kg_drafts_subject_id_subjects",
        "INSERT INTO kg_drafts (subject_id, created_by, updated_by) VALUES (:s, 'u', 'u')",
        s=uuid.uuid4(),
    )


def test_catalog_deletion_cannot_remove_graph_history(conn, graph):
    violates(
        conn,
        "fk_kg_drafts_subject_id_subjects",
        "DELETE FROM subjects WHERE id = :s",
        s=graph["subject"],
    )
    gs = new_grade_subject(conn, graph["subject"])
    run(conn, "INSERT INTO slos (grade_subject_id, code, title) VALUES (:g, 'S', 't')", g=gs)
    violates(
        conn,
        "fk_slos_grade_subject_id_grade_subjects",
        "DELETE FROM grade_subjects WHERE id = :g",
        g=gs,
    )


# --- drafts and versions ------------------------------------------------------------------
def test_draft_defaults(conn):
    draft = new_draft(conn, new_subject(conn))
    row = run(conn, "SELECT * FROM kg_drafts WHERE id = :d", d=draft).one()
    assert (row.edit_revision, row.schema_version, row.current_version_id, row.title) == (
        0,
        2,
        None,
        None,
    )
    assert row.created_at.tzinfo is not None


@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [
        ("edit_revision", -1, "ck_kg_drafts_edit_revision_non_negative"),
        ("title", "", "ck_kg_drafts_title_not_empty"),
        ("schema_version", 0, "ck_kg_drafts_schema_version_positive"),
    ],
)
def test_invalid_draft_values_rejected(conn, column, value, constraint):
    draft = new_draft(conn, new_subject(conn))
    violates(
        conn, constraint, f"UPDATE kg_drafts SET {column} = :v WHERE id = :d", v=value, d=draft
    )


def test_version_numbers_unique_and_positive_within_a_draft(conn, graph):
    violates(
        conn,
        "uq_kg_versions_draft_number",
        "INSERT INTO kg_versions (draft_id, number, content_hash, created_by) "
        "VALUES (:d, 1, :h, 'u')",
        d=graph["draft"],
        h=HASH,
    )
    violates(
        conn,
        "ck_kg_versions_number_positive",
        "INSERT INTO kg_versions (draft_id, number, content_hash, created_by) "
        "VALUES (:d, 0, :h, 'u')",
        d=graph["draft"],
        h=HASH,
    )
    # Another draft may have its own version 1.
    new_version(conn, new_draft(conn, graph["subject"]), 1)


def test_invalid_status_and_hash_rejected(conn, graph):
    sql = (
        "INSERT INTO kg_versions (draft_id, number, based_on_version_id, content_hash, status, "
        "created_by) VALUES (:d, 2, :b, :h, :s, 'u')"
    )
    args = {"d": graph["draft"], "b": graph["v1"]}
    violates(conn, "ck_kg_versions_status", sql, **args, h=HASH, s="archived")
    violates(conn, "ck_kg_versions_content_hash_sha256", sql, **args, h="not-a-hash", s="draft")


def test_version_references_stay_inside_one_draft(conn, graph):
    other_draft = new_draft(conn, graph["subject"])
    other_v1 = new_version(conn, other_draft)
    # based_on must be a version of the same draft
    violates(
        conn,
        "fk_kg_versions_based_on",
        "INSERT INTO kg_versions (draft_id, number, based_on_version_id, content_hash, "
        "created_by) VALUES (:d, 2, :b, :h, 'u')",
        d=graph["draft"],
        b=other_v1,
        h=HASH,
    )
    # current_version_id must be a version of the same draft
    violates(
        conn,
        "fk_kg_drafts_current_version",
        "UPDATE kg_drafts SET current_version_id = :v WHERE id = :d",
        v=other_v1,
        d=graph["draft"],
    )


def test_versions_are_immutable_except_status(conn, graph):
    run(conn, "UPDATE kg_versions SET status = 'in_review' WHERE id = :v", v=graph["v1"])
    violates(
        conn,
        "only status may change",
        "UPDATE kg_versions SET content_hash = :h WHERE id = :v",
        h="b" * 64,
        v=graph["v1"],
    )
    violates(conn, "DELETE is not allowed", "DELETE FROM kg_versions WHERE id = :v", v=graph["v1"])


# --- nodes and edges ----------------------------------------------------------------------
def test_duplicate_node_and_edge_identity_rejected(conn, graph):
    with pytest.raises(DBAPIError) as info, conn.begin_nested():
        new_node(conn, graph["v1"], graph["a"], 5)
    assert info.value.orig.diag.constraint_name == "pk_kg_nodes"
    with pytest.raises(DBAPIError) as info, conn.begin_nested():
        new_edge(conn, graph["v1"], graph["edge"], 5, graph["b"], graph["a"], "COVERS")
    assert info.value.orig.diag.constraint_name == "pk_kg_edges"


def test_same_node_uuid_is_preserved_across_versions(conn, graph):
    v2 = new_version(conn, graph["draft"], 2, based_on=graph["v1"])
    new_node(conn, v2, graph["a"], 0)
    new_node(conn, v2, graph["b"], 1, kind="Topic")
    new_edge(conn, v2, graph["edge"], 0, graph["a"], graph["b"])
    set_current(conn, graph["draft"], v2, 2)
    count = run(conn, "SELECT count(*) FROM kg_nodes WHERE node_id = :n", n=graph["a"]).scalar_one()
    assert count == 2


def test_edge_endpoint_in_another_version_rejected(conn, graph):
    v2 = new_version(conn, graph["draft"], 2, based_on=graph["v1"])
    c = uuid.uuid4()
    new_node(conn, v2, c, 0)
    # graph["a"] exists only in v1: an edge of v2 cannot point to it.
    violates(
        conn,
        "fk_kg_edges_target_node",
        "INSERT INTO kg_edges (version_id, edge_id, ordinal, source_id, target_id, kind) "
        "VALUES (:v, :e, 0, :s, :t, 'COVERS')",
        v=v2,
        e=uuid.uuid4(),
        s=c,
        t=graph["a"],
    )


def test_invalid_kinds_rejected(conn, graph):
    violates(
        conn,
        "ck_kg_nodes_kind",
        "INSERT INTO kg_nodes (version_id, node_id, ordinal, kind) VALUES (:v, :n, 9, 'Lesson')",
        v=graph["v1"],
        n=uuid.uuid4(),
    )
    violates(
        conn,
        "ck_kg_edges_kind",
        "INSERT INTO kg_edges (version_id, edge_id, ordinal, source_id, target_id, kind) "
        "VALUES (:v, :e, 9, :s, :t, 'prerequisite')",
        v=graph["v1"],
        e=uuid.uuid4(),
        s=graph["a"],
        t=graph["b"],
    )


def test_self_loops_follow_the_approved_policy_only(conn, graph):
    sql = (
        "INSERT INTO kg_edges (version_id, edge_id, ordinal, source_id, target_id, kind) "
        "VALUES (:v, :e, :o, :a, :a, :k)"
    )
    args = {"v": graph["v1"], "a": graph["a"]}
    violates(
        conn,
        "ck_kg_edges_prerequisite_not_self",
        sql,
        **args,
        e=uuid.uuid4(),
        o=7,
        k="PREREQUISITE_FOR",
    )
    run(conn, sql, **args, e=uuid.uuid4(), o=8, k="HAS_SUBTOPIC")  # no approved policy: allowed
    # Duplicate relationships (same endpoints and kind, new id) have no approved policy either.
    new_edge(conn, graph["v1"], uuid.uuid4(), 9, graph["a"], graph["b"])


@pytest.mark.parametrize(
    ("properties", "source_refs", "constraint"),
    [
        ("[]", "[]", "ck_kg_nodes_properties_object"),
        ("null", "[]", "ck_kg_nodes_properties_object"),
        ("{}", "{}", "ck_kg_nodes_source_refs_objects"),
        ("{}", '["page 3"]', "ck_kg_nodes_source_refs_objects"),
        ("{}", '[{"doc": "a"}, 5]', "ck_kg_nodes_source_refs_objects"),
    ],
)
def test_invalid_jsonb_metadata_rejected(conn, graph, properties, source_refs, constraint):
    violates(
        conn,
        constraint,
        "INSERT INTO kg_nodes (version_id, node_id, ordinal, kind, properties, source_refs) "
        "VALUES (:v, :n, 9, 'Topic', CAST(:p AS jsonb), CAST(:r AS jsonb))",
        v=graph["v1"],
        n=uuid.uuid4(),
        p=properties,
        r=source_refs,
    )


def test_valid_jsonb_metadata_round_trips(conn, graph):
    n = uuid.uuid4()
    new_node(
        conn,
        graph["v1"],
        n,
        9,
        properties='{"bloom": {"level": 2}, "tags": ["x", 1.5, null]}',
        source_refs='[{"document": "Curriculum.pdf", "page": 12}, {}]',
    )
    row = run(conn, "SELECT properties, source_refs FROM kg_nodes WHERE node_id = :n", n=n).one()
    assert row.properties == {"bloom": {"level": 2}, "tags": ["x", 1.5, None]}
    assert row.source_refs == [{"document": "Curriculum.pdf", "page": 12}, {}]


def test_graph_snapshots_are_append_only(conn, graph):
    violates(
        conn,
        "append-only",
        "UPDATE kg_nodes SET kind = 'Topic' WHERE version_id = :v",
        v=graph["v1"],
    )
    violates(conn, "append-only", "DELETE FROM kg_edges WHERE version_id = :v", v=graph["v1"])


# --- layout -------------------------------------------------------------------------------
def new_layout(conn, graph, zoom=1.0):
    return run(
        conn,
        "INSERT INTO kg_layouts (draft_id, version_id, viewport_x, viewport_y, zoom) "
        "VALUES (:d, :v, 0, 0, :z) RETURNING id",
        d=graph["draft"],
        v=graph["v1"],
        z=zoom,
    ).scalar_one()


@pytest.mark.parametrize("zoom", [0.0, -1.0, float("nan"), float("inf")])
def test_invalid_zoom_rejected(conn, graph, zoom):
    with pytest.raises(DBAPIError) as info, conn.begin_nested():
        new_layout(conn, graph, zoom)
    assert info.value.orig.diag.constraint_name == "ck_kg_layouts_zoom_positive"


def test_one_layout_per_draft_and_only_for_its_current_version(conn, graph):
    new_layout(conn, graph)
    violates(
        conn,
        "uq_kg_layouts_draft_id",
        "INSERT INTO kg_layouts (draft_id, version_id, viewport_x, viewport_y, zoom) "
        "VALUES (:d, :v, 0, 0, 1)",
        d=graph["draft"],
        v=graph["v1"],
    )
    other = new_draft(conn, graph["subject"])
    violates(
        conn,
        "fk_kg_layouts_draft_current_version",
        "INSERT INTO kg_layouts (draft_id, version_id, viewport_x, viewport_y, zoom) "
        "VALUES (:d, :v, 0, 0, 1)",
        d=other,
        v=graph["v1"],
    )


def test_positions_must_be_finite_and_belong_to_nodes_of_the_layout_version(conn, graph):
    layout = new_layout(conn, graph)
    sql = (
        "INSERT INTO kg_node_positions (layout_id, version_id, node_id, x, y) "
        "VALUES (:l, :v, :n, :x, 0)"
    )
    run(conn, sql, l=layout, v=graph["v1"], n=graph["a"], x=-12.5)
    violates(conn, "fk_kg_node_positions_node", sql, l=layout, v=graph["v1"], n=uuid.uuid4(), x=0)
    violates(
        conn,
        "ck_kg_node_positions_x_finite",
        sql,
        l=layout,
        v=graph["v1"],
        n=graph["b"],
        x=float("nan"),
    )


def test_layout_only_change_needs_no_new_version(conn, graph):
    layout = new_layout(conn, graph)
    run(
        conn,
        "INSERT INTO kg_node_positions (layout_id, version_id, node_id, x, y) "
        "VALUES (:l, :v, :n, 0, 0)",
        l=layout,
        v=graph["v1"],
        n=graph["a"],
    )
    run(conn, "UPDATE kg_node_positions SET x = 300, y = -20 WHERE layout_id = :l", l=layout)
    run(conn, "UPDATE kg_layouts SET zoom = 2.5 WHERE id = :l", l=layout)
    assert (
        run(
            conn, "SELECT count(*) FROM kg_versions WHERE draft_id = :d", d=graph["draft"]
        ).scalar_one()
        == 1
    )


def test_moving_the_draft_to_a_new_version_carries_the_layout_along(conn, graph):
    layout = new_layout(conn, graph)
    pos = (
        "INSERT INTO kg_node_positions (layout_id, version_id, node_id, x, y) "
        "VALUES (:l, :v, :n, 1, 1)"
    )
    run(conn, pos, l=layout, v=graph["v1"], n=graph["a"])
    run(conn, pos, l=layout, v=graph["v1"], n=graph["b"])
    v2 = new_version(conn, graph["draft"], 2, based_on=graph["v1"])
    new_node(conn, v2, graph["a"], 0)  # B was deleted in v2
    # The positioned node B does not exist in v2: switching the current version fails.
    violates(
        conn,
        "fk_kg_node_positions_node",
        "UPDATE kg_drafts SET current_version_id = :v, edit_revision = 2 WHERE id = :d",
        v=v2,
        d=graph["draft"],
    )
    # A save first removes the stale position; then the layout follows the draft (CASCADE).
    run(
        conn,
        "DELETE FROM kg_node_positions WHERE layout_id = :l AND node_id = :n",
        l=layout,
        n=graph["b"],
    )
    set_current(conn, graph["draft"], v2, 2)
    row = run(conn, "SELECT version_id FROM kg_layouts WHERE id = :l", l=layout).scalar_one()
    positions = (
        run(conn, "SELECT version_id FROM kg_node_positions WHERE layout_id = :l", l=layout)
        .scalars()
        .all()
    )
    assert row == v2 and positions == [v2]


# --- edit history and optimistic concurrency ---------------------------------------------
def test_edit_history_unique_per_revision_and_within_one_draft(conn, graph):
    sql = (
        "INSERT INTO kg_edit_history (draft_id, edit_revision, version_id, change_type, "
        "layout_snapshot, edited_by) VALUES (:d, :r, :v, :c, CAST(:l AS jsonb), 'u')"
    )
    layout = '{"positions": {}, "viewport": {"x": 0, "y": 0, "zoom": 1}}'
    run(conn, sql, d=graph["draft"], r=1, v=graph["v1"], c="created", l=layout)
    violates(
        conn,
        "uq_kg_edit_history_draft_revision",
        sql,
        d=graph["draft"],
        r=1,
        v=graph["v1"],
        c="presentation",
        l=layout,
    )
    violates(
        conn,
        "ck_kg_edit_history_change_type",
        sql,
        d=graph["draft"],
        r=2,
        v=graph["v1"],
        c="moved",
        l=layout,
    )
    violates(
        conn,
        "ck_kg_edit_history_edit_revision_positive",
        sql,
        d=graph["draft"],
        r=0,
        v=graph["v1"],
        c="none",
        l=layout,
    )
    other = new_draft(conn, graph["subject"])
    violates(
        conn, "fk_kg_edit_history_version", sql, d=other, r=1, v=graph["v1"], c="created", l=layout
    )
    violates(
        conn, "append-only", "DELETE FROM kg_edit_history WHERE draft_id = :d", d=graph["draft"]
    )


def test_compare_and_swap_on_edit_revision(conn, graph):
    cas = (
        "UPDATE kg_drafts SET edit_revision = edit_revision + 1 "
        "WHERE id = :d AND edit_revision = :expected RETURNING edit_revision"
    )
    assert run(conn, cas, d=graph["draft"], expected=1).scalar_one() == 2
    assert run(conn, cas, d=graph["draft"], expected=1).first() is None  # stale: no row


def test_failed_statement_rolls_back_the_whole_transaction(engine):
    with engine.connect() as c:
        tx = c.begin()
        new_subject(c, "ROLLBACK-TEST")
        with pytest.raises(DBAPIError):
            new_subject(c, "ROLLBACK-TEST")
        tx.rollback()
    with engine.connect() as c:
        n = run(c, "SELECT count(*) FROM subjects WHERE code = 'ROLLBACK-TEST'").scalar_one()
    assert n == 0
