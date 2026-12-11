"""Seed fixture, demo-graph plan and safety checks: pure Python, no database (runs in CI)."""

import copy
import json
from collections import Counter

import pytest
from sqlalchemy.engine import make_url

import seed
from app.domain_model.vocabulary import NodeKind, RelationshipKind

RAW = json.loads(seed.DEFAULT_FIXTURE.read_text(encoding="utf-8"))
FIXTURE = seed.parse_fixture(RAW)


def variant(edges=None, **changes):
    """A modified copy of the real fixture (the committed file is never touched)."""
    data = copy.deepcopy(RAW)
    if edges is not None:
        data["demo_kg"]["edges"] = edges
    for path, value in changes.items():
        target = data
        *keys, last = path.split("__")
        for k in keys:
            target = target[int(k)] if k.isdigit() else target[k]
        target[int(last) if last.isdigit() else last] = value
    return data


def slos(fixture=FIXTURE):
    return [o for s in fixture.subjects for g in s.grades for o in g.slos]


# --- fixture content ---------------------------------------------------------------------
def test_fixture_holds_the_whole_cambridge_primary_science_framework():
    (science,) = FIXTURE.subjects
    assert (science.code, science.name) == ("SCI", "Science")
    assert [(g.level, g.name) for g in science.grades] == [(n, f"Stage {n}") for n in range(1, 7)]
    per_stage = Counter(g.level for g in science.grades for _ in g.slos)
    assert per_stage == {1: 35, 2: 44, 3: 51, 4: 63, 5: 59, 6: 59}
    assert len(slos()) == 311
    assert all(o.code[0] == str(g.level) for g in science.grades for o in g.slos)


def test_every_objective_keeps_its_strand_substrand_and_source_page():
    for o in slos():
        assert o.strand is not None and o.title.strip() and 14 <= o.page <= 29
        assert (o.substrand is None) == (o.strand.code == "SIC")
        assert o.code[1:].startswith(o.substrand.code if o.substrand else "SIC")
        assert o.bloom is None  # the framework gives no Bloom levels; none are invented
    first = slos()[0]
    assert (first.code, first.title) == (
        "1TWSp.01",
        "Ask questions about the world around us and talk about how to find answers.",
    )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"subjects__0__grades__0__strands__0__substrands__0__slos__0__title": "  "}, "title"),
        ({"subjects__0__grades__0__strands__0__substrands__0__slos__1__code": "1TWSp.01"}, "dup"),
        ({"subjects__0__grades__0__strands__0__substrands__0__slos__0__bloom": "guess"}, "bloom"),
        ({"subjects__0__grades__1__level": 1}, "duplicate grade level"),
        ({"demo_kg__subject": "MATH"}, "not in the fixture"),
        ({"fixture_version": 2}, "fixture_version"),
    ],
)
def test_invalid_fixtures_are_rejected(change, message):
    with pytest.raises(seed.SeedDataError, match=message):
        seed.parse_fixture(variant(**change))


def test_missing_or_malformed_fixture_file_is_a_seed_data_error(monkeypatch):
    with pytest.raises(seed.SeedDataError, match="Cannot read"):
        seed.load_fixture(seed.REPO_ROOT / "seed" / "does-not-exist.json")
    monkeypatch.setattr(seed.Path, "read_text", lambda self, encoding=None: "{")
    with pytest.raises(seed.SeedDataError, match="not valid JSON"):
        seed.load_fixture(seed.DEFAULT_FIXTURE)


# --- demo graph plan ---------------------------------------------------------------------
def test_demo_graph_is_the_curriculum_hierarchy():
    plan = seed.build_graph(FIXTURE)
    assert Counter(n.kind for n in plan.nodes) == {
        "Curriculum": 1,
        "GradeStage": 1,
        "Subject": 1,
        "GradeLevel": 6,
        "GradeSubject": 6,
        "Topic": 36,
        "Subtopic": 89,
        "SLO": 311,
    }
    assert Counter(e.kind for e in plan.edges) == {
        "HAS_STAGE": 1,
        "HAS_GRADE": 6,
        "HAS_OFFERING": 6,
        "FOR_SUBJECT": 42,  # 6 grade subjects + 36 topics
        "HAS_TOPIC": 36,
        "HAS_SUBTOPIC": 89,
        "HAS_SLO": 311,
    }
    assert len(plan.nodes) == 451 and len(plan.edges) == 491
    assert not plan.warnings
    seed.validate_graph(plan)


def test_every_slo_has_exactly_one_parent_and_every_node_a_position():
    plan = seed.build_graph(FIXTURE)
    slo_ids = {n.id for n in plan.nodes if n.kind == NodeKind.SLO}
    parents = Counter(e.target for e in plan.edges if e.kind == RelationshipKind.HAS_SLO)
    assert parents == dict.fromkeys(slo_ids, 1)
    assert set(plan.positions) == {n.id for n in plan.nodes}
    assert plan.viewport == (0.0, 0.0, 1.0)
    snapshot = plan.layout_snapshot()
    assert len(snapshot["positions"]) == 451 and snapshot["viewport"]["zoom"] == 1.0


def test_seed_identities_are_deterministic():
    a, b = seed.build_graph(FIXTURE), seed.build_graph(seed.parse_fixture(copy.deepcopy(RAW)))
    assert (a.draft_id, a.version_id, a.layout_id) == (b.draft_id, b.version_id, b.layout_id)
    assert [n.id for n in a.nodes] == [n.id for n in b.nodes]
    assert [e.id for e in a.edges] == [e.id for e in b.edges]
    assert a.content_hash == b.content_hash and len(a.content_hash) == 64
    assert a.draft_id == seed.seed_uuid("cambridge-primary-science-0097-demo", "draft")


def test_slo_nodes_reference_their_catalog_identity_and_source():
    plan = seed.build_graph(FIXTURE)
    node = next(n for n in plan.nodes if n.key == "slo:4ESp.02")
    assert node.properties == {
        "subject_code": "SCI",
        "grade_level": 4,
        "code": "4ESp.02",
        "statement": "Describe common features of volcanoes and know they are found at "
        "breaks in the Earth's crust.",
    }
    assert node.source_refs == [
        {
            "document": "Cambridge Primary Science 0097 Curriculum Framework",
            "version": "1",
            "page": 23,
            "code": "4ESp.02",
        }
    ]


# --- fixture edges -------------------------------------------------------------------------
def test_prerequisite_maps_to_prerequisite_for_and_related_is_excluded_with_a_warning():
    fixture = seed.parse_fixture(
        variant(
            edges=[
                ["1Bs.01", "3Bs.01", "prerequisite"],  # cross-stage
                ["3Bs.01", "5Bs.02", "PREREQUISITE_FOR"],
                ["3Bs.01", "3Bp.02", "related"],
            ]
        )
    )
    plan = seed.build_graph(fixture)
    by_id = {n.id: n.key for n in plan.nodes}
    prereqs = [
        (by_id[e.source], by_id[e.target]) for e in plan.edges if e.kind == "PREREQUISITE_FOR"
    ]
    assert prereqs == [("slo:1Bs.01", "slo:3Bs.01"), ("slo:3Bs.01", "slo:5Bs.02")]
    assert len(plan.edges) == 493
    assert len(plan.warnings) == 1 and "related" in plan.warnings[0]
    seed.validate_graph(plan)


@pytest.mark.parametrize(
    ("edge", "message"),
    [
        (["1Bs.01", "9Xx.99", "prerequisite"], "unknown SLO code"),
        (["1Bs.01", "1Bs.02", "depends_on"], "unsupported relationship kind"),
        (["1Bs.01", "1Bs.01", "prerequisite"], "own prerequisite"),
        (["1Bs.01", "1Bs.02"], "expected"),
    ],
)
def test_invalid_fixture_edges_are_rejected(edge, message):
    with pytest.raises(seed.SeedDataError, match=message):
        seed.parse_fixture(variant(edges=[edge]))


def test_prerequisite_cycles_are_rejected():
    fixture = seed.parse_fixture(
        variant(
            edges=[
                ["1Bs.01", "2Bs.01", "prerequisite"],
                ["2Bs.01", "3Bs.01", "prerequisite"],
                ["3Bs.01", "1Bs.01", "prerequisite"],
            ]
        )
    )
    with pytest.raises(seed.SeedDataError, match="cycle"):
        seed.validate_graph(seed.build_graph(fixture))


def test_layout_problems_are_rejected():
    plan = seed.build_graph(FIXTURE)
    plan.viewport = (0.0, 0.0, 0.0)
    with pytest.raises(seed.SeedDataError, match="viewport"):
        seed.validate_graph(plan)
    plan = seed.build_graph(FIXTURE)
    plan.positions[seed.seed_uuid("x", "unknown")] = (0.0, 0.0)
    with pytest.raises(seed.SeedDataError, match="unknown node"):
        seed.validate_graph(plan)
    plan = seed.build_graph(FIXTURE)
    plan.positions[plan.nodes[0].id] = (float("nan"), 0.0)
    with pytest.raises(seed.SeedDataError, match="not finite"):
        seed.validate_graph(plan)


# --- environment guard ---------------------------------------------------------------------
LOCAL = make_url("postgresql+psycopg://u:p@127.0.0.1:5432/its")


@pytest.mark.parametrize("env", ["production", "staging", "", "  ", "prod", "Development!"])
def test_seed_refuses_any_environment_but_development_or_test(env):
    with pytest.raises(seed.SeedRefused, match="APP_ENV"):
        seed.check_environment(env, LOCAL)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://u:p@db.example.com:5432/its",
        "postgresql+psycopg://u:p@10.0.0.5/its",
        "sqlite:///its.db",
    ],
)
def test_seed_refuses_non_local_or_non_postgresql_targets(url):
    with pytest.raises(seed.SeedRefused):
        seed.check_environment("development", make_url(url))


def test_seed_accepts_development_and_test_on_a_local_database():
    seed.check_environment("development", LOCAL)
    seed.check_environment("TEST", make_url("postgresql+psycopg://u:p@localhost/its_test"))


def test_target_description_never_contains_credentials():
    assert seed.describe(LOCAL) == "127.0.0.1:5432/its"


def test_report_prints_actual_counts():
    report = seed.SeedReport(target="127.0.0.1:5432/its", revision="r", committed=True)
    report.slos.reused = 311
    text = seed.format_report(report)
    assert "SLOs:\n  Created: 0\n  Reused: 311" in text
    assert "Committed successfully" in text
