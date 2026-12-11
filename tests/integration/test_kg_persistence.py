"""Persistence tests: JSONB round-trips, integrity constraints, atomicity, concurrency."""

import threading
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.domain_model.kg_draft import service
from app.domain_model.kg_draft.exceptions import EditRevisionConflict
from app.domain_model.kg_draft.value_objects import Actor
from app.interface import examples
from app.interface.policies import CurriculumAccessPolicy
from app.interface.router import _to_input
from app.interface.schemas import V2GraphSave
from app.persistence.repository import SqlAlchemyKGVersionRepository

pytestmark = pytest.mark.integration

ACTOR = Actor("teacher-001", "Teacher A", "teacher")


def run(db, workflow, *args):
    with db() as session:
        repo = SqlAlchemyKGVersionRepository(session)
        return workflow(repo, CurriculumAccessPolicy(session))(*args, ACTOR)


def save_input(body: dict) -> service.GraphSaveInput:
    return _to_input(V2GraphSave.model_validate(body))


def create(db):
    cmd = service.CreateDraftCommand("curriculum-math-06", save_input(examples.CREATE))
    return run(db, service.CreateDraft, cmd).draft


def revision(test_engine, draft_id) -> int:
    with test_engine.connect() as conn:
        return conn.execute(
            text("SELECT edit_revision FROM kg_drafts WHERE id = :d"), {"d": draft_id}
        ).scalar_one()


def test_jsonb_round_trip_preserves_metadata_and_identity(db, test_engine):
    draft = create(db)
    with test_engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT kind, properties, source_refs FROM kg_graph_nodes "
                "WHERE version_id = :v AND node_id = :n"
            ),
            {"v": draft.current_version_id, "n": examples.SLO_FRACTIONS},
        ).one()
        layout = conn.execute(
            text("SELECT layout FROM kg_drafts WHERE id = :d"), {"d": draft.id}
        ).scalar_one()
        edge = conn.execute(
            text(
                "SELECT source_node_id, target_node_id, kind, properties FROM kg_graph_edges "
                "WHERE edge_id = 'e0000000-0000-4000-8000-000000000005'"
            )
        ).one()
    source = examples.CREATE["content"]["nodes"][3]
    assert row.kind == "SLO"
    assert row.properties == source["properties"]
    assert row.source_refs == source["source_refs"]
    assert layout == examples.CREATE["layout"]
    assert (str(edge.source_node_id), str(edge.target_node_id), edge.kind) == (
        examples.SLO_FRACTIONS,
        examples.SLO_ADD,
        "PREREQUISITE_FOR",
    )
    assert edge.properties == {"strength": "required"}


def test_edge_cannot_reference_a_node_of_another_snapshot(db, test_engine):
    first = create(db)
    second = create(db)
    with pytest.raises(IntegrityError), test_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO kg_graph_edges (version_id, edge_id, ordinal, source_node_id, "
                "target_node_id, kind) VALUES (:v, :e, 99, :s, :t, 'COVERS')"
            ),
            {
                "v": first.current_version_id,
                "e": uuid.uuid4(),
                "s": examples.SLO_ADD,
                "t": uuid.uuid4(),  # exists nowhere in this snapshot
            },
        )
    assert second.current_version_id != first.current_version_id


def test_snapshots_are_append_only(db, test_engine):
    draft = create(db)
    for sql in (
        "UPDATE kg_graph_nodes SET kind = 'Topic' WHERE version_id = :v",
        "DELETE FROM kg_graph_edges WHERE version_id = :v",
        "UPDATE kg_version_layouts SET viewport = '{}' WHERE version_id = :v",
    ):
        with pytest.raises(DBAPIError, match="append-only"), test_engine.begin() as conn:
            conn.execute(text(sql), {"v": draft.current_version_id})


@pytest.mark.parametrize("failing", ["add_audit", "add_outbox_event"])
def test_failed_save_rolls_back_everything(db, test_engine, count, monkeypatch, failing):
    draft = create(db)
    before = {t: count(t) for t in ("kg_versions", "kg_graph_nodes", "audit_log", "outbox_events")}

    def boom(*args, **kwargs):
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(SqlAlchemyKGVersionRepository, failing, boom)
    cmd = service.SaveDraftCommand(draft.id, save_input(examples.semantic_update(1)))
    with pytest.raises(RuntimeError):
        run(db, service.SaveDraft, cmd)
    assert {t: count(t) for t in before} == before
    assert revision(test_engine, draft.id) == 1  # a failed save does not advance it


def test_failed_layout_only_save_does_not_change_layout(db, test_engine, monkeypatch):
    draft = create(db)
    monkeypatch.setattr(
        SqlAlchemyKGVersionRepository,
        "add_outbox_event",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")),
    )
    body = {**examples.CREATE, "expected_edit_revision": 1}
    body["layout"] = {**body["layout"], "viewport": {"x": 9, "y": 9, "zoom": 3}}
    with pytest.raises(RuntimeError):
        run(db, service.SaveDraft, service.SaveDraftCommand(draft.id, save_input(body)))
    with test_engine.connect() as conn:
        layout = conn.execute(
            text("SELECT layout FROM kg_drafts WHERE id = :d"), {"d": draft.id}
        ).scalar_one()
    assert layout["viewport"] == examples.CREATE["layout"]["viewport"]
    assert revision(test_engine, draft.id) == 1


def test_revision_increments_once_per_accepted_save(db, test_engine):
    draft = create(db)
    for expected, body in (
        (1, examples.semantic_update(1)),
        (2, examples.layout_only(2)),
        (3, {**examples.layout_only(3)}),
    ):
        result = run(db, service.SaveDraft, service.SaveDraftCommand(draft.id, save_input(body)))
        assert result.draft.edit_revision == expected + 1
    assert revision(test_engine, draft.id) == 4


@pytest.mark.parametrize("make_body", [examples.semantic_update, examples.layout_only])
def test_simultaneous_saves_with_same_revision_only_one_wins(db, test_engine, count, make_body):
    draft = create(db)
    if make_body is examples.layout_only:  # bring the draft to revision 2 first
        run(
            db,
            service.SaveDraft,
            service.SaveDraftCommand(draft.id, save_input(examples.semantic_update(1))),
        )
    expected = revision(test_engine, draft.id)
    versions_before = count("kg_versions", f"draft_id = '{draft.id}'")
    barrier = threading.Barrier(5)
    outcomes: list[str] = []
    lock = threading.Lock()

    def attempt(i: int):
        body = make_body(expected)
        body["layout"]["viewport"] = {"x": i, "y": i, "zoom": 1 + i}
        cmd = service.SaveDraftCommand(draft.id, save_input(body))
        barrier.wait()
        try:
            run(db, service.SaveDraft, cmd)
            result = "ok"
        except EditRevisionConflict as exc:
            assert exc.details["current_edit_revision"] == expected + 1
            result = "conflict"
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(outcomes) == ["conflict"] * 4 + ["ok"]
    assert revision(test_engine, draft.id) == expected + 1
    created_versions = count("kg_versions", f"draft_id = '{draft.id}'") - versions_before
    assert created_versions == (1 if make_body is examples.semantic_update else 0)


def test_outbox_payload_references_the_committed_snapshot(db, test_engine):
    draft = create(db)
    result = run(
        db,
        service.SaveDraft,
        service.SaveDraftCommand(draft.id, save_input(examples.semantic_update(1))),
    )
    with test_engine.connect() as conn:
        payload = conn.execute(
            text("SELECT payload FROM outbox_events WHERE id = :e"), {"e": result.outbox_event_id}
        ).scalar_one()
        exists = conn.execute(
            text("SELECT count(*) FROM kg_versions WHERE id = :v"), {"v": payload["version_id"]}
        ).scalar_one()
    assert exists == 1
    assert payload["edit_revision"] == 2 and payload["version_number"] == 2
    assert payload["node_count"] == 7 and "nodes" not in payload
