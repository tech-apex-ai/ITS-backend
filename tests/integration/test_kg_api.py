"""API tests: FastAPI + V2 contract + live PostgreSQL (its_poc_test)."""

import copy

import pytest

from app.core import tracing
from app.interface import examples
from app.persistence.seed import PUBLISHED_DRAFT_ID
from tests.integration.conftest import OTHER_TEACHER, TEACHER, VIEWER

pytestmark = pytest.mark.integration

MATH = "curriculum-math-06"
SCIENCE = "curriculum-sci-06"


def create(client, body=None, headers=TEACHER, curriculum=MATH, **kw):
    params = {"curriculum_id": curriculum} if curriculum else {}
    return client.post(
        "/kg/drafts", params=params, json=body or examples.CREATE, headers=headers, **kw
    )


def put(client, draft_id, body, headers=TEACHER, **kw):
    return client.put(f"/kg/drafts/{draft_id}", json=body, headers=headers, **kw)


def normalized(content: dict) -> dict:
    """The request content with the contract defaults applied (what must come back)."""
    return {
        "nodes": [{"properties": {}, "source_refs": [], **n} for n in content.get("nodes", [])],
        "edges": [{"properties": {}, "source_refs": [], **e} for e in content.get("edges", [])],
    }


# --- create / read ---------------------------------------------------------------------
def test_create_returns_identity_revision_and_full_graph(client, count):
    r = create(client)
    assert r.status_code == 201, r.json()
    body = r.json()
    assert r.headers["Location"] == f"/kg/drafts/{body['id']}"
    assert body["edit_revision"] == 1 and body["version_number"] == 1
    assert body["schema_version"] == 2 and body["title"] == examples.CREATE["title"]
    assert body["based_on_version_id"] is None
    assert body["content"] == normalized(examples.CREATE["content"])
    assert body["layout"] == examples.CREATE["layout"]
    assert body["changes"]["version_created"] and body["changes"]["outbox_event_id"]
    assert count("kg_graph_nodes") == 6 + 2  # + seeded published draft
    assert count("outbox_events", "event_type = 'KGDraftCreated'") == 1


def test_get_round_trips_every_field(client):
    created = create(client).json()
    got = client.get(f"/kg/drafts/{created['id']}", headers=TEACHER)
    assert got.status_code == 200
    body = got.json()
    assert body["content"] == normalized(examples.CREATE["content"])
    assert body["layout"] == examples.CREATE["layout"]
    slo = next(n for n in body["content"]["nodes"] if n["id"] == examples.SLO_FRACTIONS)
    assert slo["properties"]["bloom"] == {"level": 2, "verb": "understand"}
    assert slo["source_refs"] == [{"document": examples.SOURCE_DOC, "page": 12, "section": "3.1"}]
    # The response is directly re-submittable as the next save.
    again = {
        "expected_edit_revision": body["edit_revision"],
        "content": body["content"],
        "layout": body["layout"],
    }
    resaved = put(client, body["id"], again)
    assert resaved.status_code == 200, resaved.json()
    assert resaved.json()["changes"]["content_changed"] is False


def test_empty_draft_and_partial_graph(client):
    r = create(
        client,
        {
            "expected_edit_revision": 0,
            "content": {},
            "layout": {"viewport": {"x": 0, "y": 0, "zoom": 1}},
        },
    )
    assert r.status_code == 201
    assert r.json()["content"] == {"nodes": [], "edges": []}
    assert r.json()["layout"]["positions"] == {}
    assert r.json()["title"] is None


def test_uppercase_uuids_are_returned_canonical(client):
    body = copy.deepcopy(examples.CREATE)
    body["content"]["nodes"][0]["id"] = examples.SUBJECT.upper()
    r = create(client, body)
    assert r.status_code == 201
    assert r.json()["content"]["nodes"][0]["id"] == examples.SUBJECT


def test_create_requires_curriculum_query(client):
    r = create(client, curriculum=None)
    assert r.status_code == 422
    assert r.json()["error"]["details"]["errors"][0]["loc"] == ["query", "curriculum_id"]


def test_create_in_unknown_curriculum_is_404(client):
    assert create(client, curriculum="curriculum-nope").status_code == 404


def test_create_with_nonzero_revision_is_a_conflict(client, count):
    body = {**examples.CREATE, "expected_edit_revision": 3}
    r = create(client, body)
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "EDIT_REVISION_CONFLICT"
    assert err["details"]["expected_edit_revision"] == 3
    assert err["details"]["current_edit_revision"] == 0
    assert count("kg_drafts") == 1  # only the seed


def test_list_drafts(client):
    created = create(client).json()
    listed = client.get("/kg/drafts", params={"curriculum_id": MATH}, headers=TEACHER).json()
    mine = next(d for d in listed if d["id"] == created["id"])
    assert mine["edit_revision"] == 1 and mine["node_count"] == 6 and mine["edge_count"] == 7
    assert mine["title"] == examples.CREATE["title"] and mine["legacy_migration"] is None


# --- semantic and layout saves ------------------------------------------------------------
def test_semantic_update_creates_next_version_and_keeps_history(client, count):
    created = create(client).json()
    r = put(client, created["id"], examples.semantic_update(1))
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["id"] == created["id"]
    assert body["edit_revision"] == 2 and body["version_number"] == 2
    assert body["based_on_version_id"] == created["version_id"]
    assert body["changes"] == {
        "previous_edit_revision": 1,
        "content_changed": True,
        "layout_changed": True,
        "title_changed": False,
        "version_created": True,
        "outbox_event_id": body["changes"]["outbox_event_id"],
    }
    assert len(body["content"]["nodes"]) == 7

    v1 = client.get(f"/kg/versions/{created['version_id']}", headers=TEACHER).json()
    assert v1["content"] == normalized(examples.CREATE["content"])  # unchanged
    assert v1["layout"] == examples.CREATE["layout"]
    assert v1["edit_revision"] == 1
    history = client.get(f"/kg/drafts/{created['id']}/versions", headers=TEACHER).json()
    assert [(v["number"], v["edit_revision"], v["is_current"]) for v in history] == [
        (2, 2, True),
        (1, 1, False),
    ]
    # Same node UUIDs in v1 and v2: identity is (version_id, node_id), no conflict.
    assert count("kg_graph_nodes", f"node_id = '{examples.SUBJECT}'") == 2
    assert count("outbox_events", "event_type = 'KGGraphVersionCreated'") == 1


def test_layout_only_update_creates_no_version(client, count):
    created = create(client).json()
    v2 = put(client, created["id"], examples.semantic_update(1)).json()
    r = put(client, created["id"], examples.layout_only(2))
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["edit_revision"] == 3
    assert body["version_number"] == 2 and body["version_id"] == v2["version_id"]
    assert body["changes"]["content_changed"] is False
    assert body["changes"]["layout_changed"] is True
    assert body["changes"]["version_created"] is False
    assert body["layout"] == examples.layout_only(2)["layout"]
    assert body["title"] == examples.CREATE["title"]  # title omitted -> kept
    assert count("kg_versions", f"draft_id = '{created['id']}'") == 2
    assert count("outbox_events", "event_type = 'KGDraftPresentationChanged'") == 1
    # The snapshot keeps the layout it was taken with.
    snap = client.get(f"/kg/versions/{v2['version_id']}", headers=TEACHER).json()
    assert snap["layout"] == examples.semantic_update(1)["layout"]


def test_title_null_clears_and_counts_as_presentation_change(client):
    created = create(client).json()
    body = copy.deepcopy(examples.CREATE)
    body.update(expected_edit_revision=1, title=None)
    r = put(client, created["id"], body).json()
    assert r["title"] is None and r["changes"]["title_changed"] is True
    assert r["changes"]["version_created"] is False and r["edit_revision"] == 2


def test_no_change_save_still_advances_revision_without_event(client, count):
    created = create(client).json()
    r = put(client, created["id"], {**examples.CREATE, "expected_edit_revision": 1}).json()
    assert r["edit_revision"] == 2 and r["changes"]["outbox_event_id"] is None
    assert count("outbox_events") == 1  # only KGDraftCreated
    assert count("audit_log", "action = 'kg_draft.saved'") == 1


def test_empty_content_is_a_full_snapshot_replacement(client):
    created = create(client).json()
    body = {"expected_edit_revision": 1, "content": {}, "layout": examples.CREATE["layout"]}
    r = put(client, created["id"], body)
    assert r.status_code == 422  # positions now refer to nodes that are gone
    assert {v["code"] for v in r.json()["error"]["details"]["violations"]} == {
        "LAYOUT_UNKNOWN_NODE"
    }
    body["layout"] = {"positions": {}, "viewport": {"x": 0, "y": 0, "zoom": 1}}
    r = put(client, created["id"], body).json()
    assert r["content"] == {"nodes": [], "edges": []} and r["version_number"] == 2
    old = client.get(f"/kg/versions/{created['version_id']}", headers=TEACHER).json()
    assert len(old["content"]["nodes"]) == 6  # nothing lost: v1 still holds the graph


# --- conflicts and invalid graphs ------------------------------------------------------
def test_stale_revision_is_rejected_without_overwriting(client):
    created = create(client).json()
    assert put(client, created["id"], examples.semantic_update(1)).status_code == 200
    r = put(client, created["id"], examples.semantic_update(1))
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "EDIT_REVISION_CONFLICT"
    assert (err["details"]["expected_edit_revision"], err["details"]["current_edit_revision"]) == (
        1,
        2,
    )
    assert client.get(f"/kg/drafts/{created['id']}", headers=TEACHER).json()["edit_revision"] == 2


def test_invalid_edge_reference_is_422_and_revision_unchanged(client, count):
    created = create(client).json()
    r = put(client, created["id"], examples.invalid_edge(1))
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "EDGE_TARGET_NOT_FOUND"
    assert client.get(f"/kg/drafts/{created['id']}", headers=TEACHER).json()["edit_revision"] == 1
    assert count("kg_versions", f"draft_id = '{created['id']}'") == 1


def test_prerequisite_cycle_is_422(client):
    created = create(client).json()
    r = put(client, created["id"], examples.prerequisite_cycle(1))
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "PREREQUISITE_CYCLE"


def test_duplicate_node_id_is_422(client):
    body = copy.deepcopy(examples.CREATE)
    body["content"]["nodes"].append({"id": examples.TOPIC, "kind": "Subtopic"})
    r = create(client, body)
    assert r.status_code == 422 and r.json()["error"]["code"] == "DUPLICATE_NODE_ID"


@pytest.mark.parametrize(
    ("mutate", "loc"),
    [
        (lambda b: b.update(curriculum_id=MATH), ["body", "curriculum_id"]),
        (lambda b: b["content"]["nodes"][0].update(kind="Lesson"), None),
        (lambda b: b.update(expected_edit_revision="0"), ["body", "expected_edit_revision"]),
        (lambda b: b["layout"]["viewport"].update(zoom=0), None),
        (lambda b: b["content"]["edges"][0].update(source="not-a-uuid"), None),
    ],
)
def test_contract_violations_are_422(client, mutate, loc):
    body = copy.deepcopy(examples.CREATE)
    mutate(body)
    r = create(client, body)
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "REQUEST_VALIDATION_FAILED"
    if loc:
        assert r.json()["error"]["details"]["errors"][0]["loc"] == loc


def test_published_draft_cannot_be_saved(client):
    current = client.get(f"/kg/drafts/{PUBLISHED_DRAFT_ID}", headers=TEACHER).json()
    body = {
        "expected_edit_revision": current["edit_revision"],
        "content": current["content"],
        "layout": {**current["layout"], "viewport": {"x": 1, "y": 1, "zoom": 2}},
    }
    r = put(client, PUBLISHED_DRAFT_ID, body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "PUBLISHED_VERSION_IMMUTABLE"


# --- security -------------------------------------------------------------------------
def test_missing_and_invalid_tokens_are_401(client):
    assert create(client, headers={}).status_code == 401
    bad = create(client, headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "AUTH_INVALID"


@pytest.mark.parametrize("headers", [OTHER_TEACHER, VIEWER], ids=["other-teacher", "viewer"])
def test_create_in_curriculum_without_edit_rights_is_403(client, headers, count):
    assert create(client, headers=headers).status_code == 403
    assert count("kg_drafts") == 1


def test_teacher_cannot_create_in_another_teachers_curriculum(client):
    assert create(client, curriculum=SCIENCE).status_code == 403


@pytest.mark.parametrize("headers", [OTHER_TEACHER, VIEWER], ids=["other-teacher", "viewer"])
def test_other_users_may_read_but_not_update_or_delete(client, headers):
    created = create(client).json()
    assert client.get(f"/kg/drafts/{created['id']}", headers=headers).status_code == 200
    r = put(client, created["id"], examples.semantic_update(1), headers=headers)
    assert r.status_code == 403
    assert client.delete(f"/kg/drafts/{created['id']}", headers=headers).status_code == 403
    assert client.get(f"/kg/drafts/{created['id']}", headers=TEACHER).json()["edit_revision"] == 1


# --- delete -------------------------------------------------------------------------------
def test_delete_is_soft_and_keeps_versions(client):
    created = create(client).json()
    stale = client.delete(
        f"/kg/drafts/{created['id']}", params={"expected_edit_revision": 0}, headers=TEACHER
    )
    assert stale.status_code == 409
    ok = client.delete(
        f"/kg/drafts/{created['id']}", params={"expected_edit_revision": 1}, headers=TEACHER
    )
    assert ok.status_code == 204
    assert client.get(f"/kg/drafts/{created['id']}", headers=TEACHER).status_code == 404
    assert put(client, created["id"], examples.semantic_update(1)).status_code == 404
    assert client.get(f"/kg/versions/{created['version_id']}", headers=TEACHER).status_code == 200


# --- gateway and request journey -------------------------------------------------------
def test_request_journey_for_layout_only_save(client):
    created = create(client).json()
    put(client, created["id"], examples.semantic_update(1))
    r = put(
        client,
        created["id"],
        examples.layout_only(2),
        headers={**TEACHER, "X-Request-ID": "journey-layout-0001"},
    )
    assert r.headers["x-request-id"] == "journey-layout-0001"
    trace = tracing.store.get("journey-layout-0001")
    stages = {s["key"]: s for s in trace["stages"]}
    assert stages["workflow"]["details"]["expected_edit_revision"] == 2
    assert stages["workflow"]["details"]["persisted_edit_revision"] == 3
    assert stages["workflow"]["details"]["node_count"] == 7
    assert stages["change_detection"]["details"]["content_changed"] is False
    assert stages["change_detection"]["details"]["layout_changed"] is True
    assert stages["concurrency"]["status"] == "ok"
    assert stages["outbox"]["details"]["event_type"] == "KGDraftPresentationChanged"
    assert stages["transaction"]["details"]["outcome"] == "committed"
    # Summaries only: no graph payload, no source_refs in the trace.
    assert trace["request_summary"]["node_count"] == 7
    dumped = str(trace)
    assert examples.SOURCE_DOC not in dumped  # source_refs content
    assert "understand" not in dumped  # node properties content
    assert examples.SLO_FRACTIONS not in dumped  # node ids
    assert TEACHER["Authorization"].split()[-1] not in dumped  # token


def test_request_journey_for_stale_save(client):
    created = create(client).json()
    put(client, created["id"], examples.semantic_update(1))
    put(
        client,
        created["id"],
        examples.semantic_update(1),
        headers={**TEACHER, "X-Request-ID": "journey-stale-0001"},
    )
    stages = {s["key"]: s for s in tracing.store.get("journey-stale-0001")["stages"]}
    assert stages["concurrency"]["status"] == "failed"
    assert stages["concurrency"]["details"]["current_edit_revision"] == 2
    assert stages["transaction"]["status"] == "not_executed"


def test_oversized_body_is_413(client, count):
    body = copy.deepcopy(examples.CREATE)
    body["content"]["nodes"][0]["properties"]["blob"] = "x" * (5 * 1024 * 1024)
    r = create(client, body)
    assert r.status_code == 413 and r.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert count("kg_drafts") == 1
