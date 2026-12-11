"""Domain unit tests for the V2 KG draft: integrity rules, registry, versions, revisions.

Pure Python: no database, no HTTP.
"""

import uuid
from dataclasses import replace

import pytest

from app.domain_model.kg_draft import rules
from app.domain_model.kg_draft.entities import (
    GraphContent,
    GraphLayout,
    KGDraft,
    KGVersion,
)
from app.domain_model.kg_draft.exceptions import (
    DraftNotDeletable,
    EditRevisionConflict,
    GraphRulesViolated,
    LegacyDraftNotMigrated,
    PublishedVersionImmutable,
)
from app.domain_model.kg_draft.rules import (
    RELATIONSHIP_RULES,
    EdgeSpec,
    LayoutSpec,
    NodeSpec,
    Policy,
    RelationshipRule,
    validate_graph,
)
from app.domain_model.kg_draft.value_objects import (
    NodeKind,
    NodePosition,
    RelationshipKind,
    VersionStatus,
    Viewport,
)

A, B, C, D = (uuid.UUID(int=i) for i in range(1, 5))
VIEW = (0, 0, 1)


def node(i, kind="SLO", **props):
    return NodeSpec(i, kind, props, [])


def edge(source, target, kind="PREREQUISITE_FOR", eid=None):
    return EdgeSpec(eid or uuid.uuid4(), source, target, kind, {}, [])


def layout(**positions):
    return LayoutSpec(positions or {}, VIEW)


def codes(validation):
    return sorted(v.code for v in validation.violations)


def valid(nodes, edges, lay=None):
    v = validate_graph(nodes, edges, lay or layout())
    assert v.ok, codes(v)
    return v


# --- registries -------------------------------------------------------------------------
def test_kind_registries_match_the_contract_counts():
    assert len(NodeKind) == 18
    assert len(RelationshipKind) == 23
    assert set(RELATIONSHIP_RULES) == set(RelationshipKind)
    assert set(rules.PROPOSED_ENDPOINT_KINDS) == set(RelationshipKind)


def test_only_prerequisite_for_has_an_enforced_rule():
    enforced = [k for k, r in RELATIONSHIP_RULES.items() if r.enforced]
    assert enforced == [RelationshipKind.PREREQUISITE_FOR]


# --- structural integrity -------------------------------------------------------------
def test_valid_graph_with_mixed_kinds_builds_domain_objects():
    v = valid(
        [node(A, "Topic", name="Fractions"), node(B, "SLO"), node(C, "ContentItem")],
        [edge(A, B, "HAS_SLO"), edge(B, C, "COVERS"), edge(A, B, "PREREQUISITE_FOR")],
        LayoutSpec({A: (-10.5, 3)}, (1, 2, 0.5)),
    )
    assert [n.kind for n in v.content.nodes] == [
        NodeKind.TOPIC,
        NodeKind.SLO,
        NodeKind.CONTENT_ITEM,
    ]
    assert v.content.edges[0].kind is RelationshipKind.HAS_SLO
    assert v.layout.positions[A] == NodePosition(-10.5, 3)
    assert v.layout.viewport == Viewport(1, 2, 0.5)


def test_partial_draft_is_valid():
    valid([node(A, "SLO")], [])  # no Curriculum, no hierarchy: still a valid draft
    valid([], [])


def test_duplicate_node_id():
    assert "DUPLICATE_NODE_ID" in codes(validate_graph([node(A), node(A, "Topic")], [], layout()))


def test_duplicate_edge_id():
    e = uuid.uuid4()
    v = validate_graph(
        [node(A), node(B)], [edge(A, B, eid=e), edge(B, A, "COVERS", eid=e)], layout()
    )
    assert "DUPLICATE_EDGE_ID" in codes(v)


def test_missing_source_and_target():
    v = validate_graph([node(A)], [edge(C, A, "HAS_SLO"), edge(A, D, "HAS_SLO")], layout())
    assert codes(v) == ["EDGE_SOURCE_NOT_FOUND", "EDGE_TARGET_NOT_FOUND"]


def test_unsupported_kinds_are_reported_by_the_domain_too():
    v = validate_graph([node(A, "Lesson"), node(B)], [edge(A, B, "related")], layout())
    assert codes(v) == ["EDGE_KIND_UNSUPPORTED", "NODE_KIND_UNSUPPORTED"]


def test_layout_position_for_unknown_node_is_rejected():
    v = validate_graph([node(A)], [], LayoutSpec({A: (0, 0), D: (1, 1)}, VIEW))
    assert codes(v) == ["LAYOUT_UNKNOWN_NODE"]


def test_nodes_without_positions_are_allowed():
    valid([node(A), node(B)], [], LayoutSpec({A: (0, 0)}, VIEW))


@pytest.mark.parametrize("zoom", [0, -1, float("inf"), float("nan")])
def test_invalid_viewport(zoom):
    assert codes(validate_graph([], [], LayoutSpec({}, (0, 0, zoom)))) == ["INVALID_VIEWPORT"]


def test_non_json_metadata_is_rejected():
    bad = NodeSpec(A, "SLO", {"x": float("nan")}, [])
    refs = NodeSpec(B, "SLO", {}, ["page 3"])
    assert codes(validate_graph([bad, refs], [], layout())) == ["INVALID_METADATA"] * 2


def test_metadata_is_copied_not_shared():
    props = {"nested": {"list": [1, 2]}}
    v = valid([NodeSpec(A, "Topic", props, [{"doc": "x"}])], [])
    props["nested"]["list"].append(3)
    assert v.content.nodes[0].properties == {"nested": {"list": [1, 2]}}


# --- relationship registry -------------------------------------------------------------
def test_prerequisite_cycle_is_rejected():
    v = validate_graph(
        [node(A), node(B), node(C)],
        [edge(A, B), edge(B, C), edge(C, A)],
        layout(),
    )
    assert codes(v) == ["PREREQUISITE_CYCLE"]
    assert v.violations[0].details["cycle"][0] == v.violations[0].details["cycle"][-1]


def test_prerequisite_self_loop_is_rejected():
    assert codes(validate_graph([node(A)], [edge(A, A)], layout())) == ["SELF_LOOP_NOT_ALLOWED"]


@pytest.mark.parametrize("kind", ["HAS_SUBTOPIC", "COVERS", "HAS_ITEM"])
def test_cycles_of_other_kinds_are_not_globally_forbidden(kind):
    valid([node(A, "Topic"), node(B, "Topic")], [edge(A, B, kind), edge(B, A, kind)])


def test_mixed_kind_loop_is_not_a_prerequisite_cycle():
    valid([node(A), node(B)], [edge(A, B), edge(B, A, "COVERS")])


def test_unapproved_rules_are_not_enforced():
    # A guessed ontology rule (HAS_SLO must end at an SLO) is NOT applied.
    valid([node(A, "SLO"), node(B, "Topic")], [edge(A, B, "HAS_SLO")])


def test_registry_can_enforce_approved_rules_generically():
    registry = dict(RELATIONSHIP_RULES)
    registry[RelationshipKind.HAS_SLO] = RelationshipRule(
        RelationshipKind.HAS_SLO,
        status=rules.APPROVED,
        target_kinds=frozenset({NodeKind.SLO}),
        duplicates=Policy.FORBID,
        max_incoming_per_target=1,
        required_properties=("order",),
    )
    v = validate_graph(
        [node(A, "Topic"), node(B, "Topic"), node(C, "SLO")],
        [edge(A, B, "HAS_SLO"), edge(A, C, "HAS_SLO"), edge(A, C, "HAS_SLO")],
        layout(),
        registry,
    )
    assert set(codes(v)) == {
        "RELATIONSHIP_TARGET_KIND_NOT_ALLOWED",
        "DUPLICATE_RELATIONSHIP",
        "RELATIONSHIP_CARDINALITY_EXCEEDED",
        "RELATIONSHIP_PROPERTY_MISSING",
    }


def test_all_violations_are_reported_together():
    v = validate_graph(
        [node(A), node(A, "Bogus")],
        [edge(A, D), edge(A, A)],
        LayoutSpec({C: (0, 0)}, VIEW),
    )
    with pytest.raises(GraphRulesViolated) as exc:
        v.raise_if_invalid()
    assert exc.value.code == "GRAPH_RULES_VIOLATED"
    assert len(exc.value.details["violations"]) >= 4


def test_find_cycle_on_acyclic_graph():
    assert rules.find_cycle([("a", "b"), ("b", "c"), ("a", "c")]) is None


# --- aggregate: revisions, versions, change detection ---------------------------------
def content_and_layout(nodes, edges, lay=None):
    v = valid(nodes, edges, lay)
    return v.content, v.layout


def saved_draft():
    draft = KGDraft.new("curriculum-math-06", "teacher-001")
    content, lay = content_and_layout(
        [node(A, "Topic", name="F"), node(B)], [edge(A, B, "HAS_SLO")]
    )
    plan = draft.plan_save(expected_edit_revision=0, content=content, layout=lay, actor_id="t")
    draft.edit_revision = plan.new_edit_revision
    draft.layout = plan.layout
    draft.current_version = plan.new_version
    draft.current_version_id = plan.new_version.id
    draft.current_number = 1
    return draft, content, lay


def test_new_draft_starts_at_revision_zero_and_first_save_creates_v1():
    draft, _, _ = saved_draft()
    assert draft.edit_revision == 1
    assert draft.current_version.number == 1
    assert draft.current_version.based_on_version_id is None
    assert draft.current_version.edit_revision == 1


def test_stale_revision_is_a_conflict_with_both_revisions():
    draft, content, lay = saved_draft()
    with pytest.raises(EditRevisionConflict) as exc:
        draft.plan_save(expected_edit_revision=0, content=content, layout=lay, actor_id="t")
    assert exc.value.details["expected_edit_revision"] == 0
    assert exc.value.details["current_edit_revision"] == 1


def test_layout_only_change_creates_no_version():
    draft, content, _ = saved_draft()
    moved = GraphLayout({A: NodePosition(5, 5)}, Viewport(3, 3, 2))
    plan = draft.plan_save(expected_edit_revision=1, content=content, layout=moved, actor_id="t")
    assert (plan.content_changed, plan.layout_changed, plan.new_version) == (False, True, None)
    assert plan.new_edit_revision == 2
    assert plan.change_kind == "presentation"


def test_node_order_alone_is_not_a_semantic_change():
    draft, content, lay = saved_draft()
    reordered = GraphContent(tuple(reversed(content.nodes)), content.edges)
    plan = draft.plan_save(expected_edit_revision=1, content=reordered, layout=lay, actor_id="t")
    assert plan.content_changed is False and plan.change_kind == "none"


@pytest.mark.parametrize(
    "change",
    [
        lambda c: replace(c, nodes=(replace(c.nodes[0], properties={"name": "G"}), c.nodes[1])),
        lambda c: replace(c, nodes=(replace(c.nodes[0], source_refs=({"p": 1},)), c.nodes[1])),
        lambda c: replace(c, nodes=(replace(c.nodes[0], kind=NodeKind.SUBTOPIC), c.nodes[1])),
        lambda c: replace(c, edges=(replace(c.edges[0], kind=RelationshipKind.COVERS),)),
        lambda c: replace(c, edges=()),
        lambda c: replace(c, nodes=(replace(c.nodes[0], properties={"name": "F", "n": 1}),)
                          + c.nodes[1:]),
    ],
)  # fmt: skip
def test_semantic_changes_create_next_version(change):
    draft, content, lay = saved_draft()
    plan = draft.plan_save(
        expected_edit_revision=1, content=change(content), layout=lay, actor_id="t"
    )
    assert plan.content_changed and plan.new_version.number == 2
    assert plan.new_version.based_on_version_id == draft.current_version.id


def test_true_and_1_are_different_property_values():
    draft, content, lay = saved_draft()
    one = replace(
        content, nodes=(replace(content.nodes[0], properties={"name": 1}),) + content.nodes[1:]
    )
    true = replace(
        content, nodes=(replace(content.nodes[0], properties={"name": True}),) + content.nodes[1:]
    )
    assert not one.same_meaning_as(true)
    assert lay.same_as(lay)


def test_title_semantics():
    draft, content, lay = saved_draft()
    draft.title = "Old"
    kept = draft.plan_save(expected_edit_revision=1, content=content, layout=lay, actor_id="t")
    assert kept.title == "Old" and kept.title_changed is False
    cleared = draft.plan_save(
        expected_edit_revision=1, content=content, layout=lay, actor_id="t", title=None
    )
    assert cleared.title is None and cleared.title_changed is True


def test_published_current_version_blocks_saves_and_delete():
    draft, content, lay = saved_draft()
    draft.current_version = replace(draft.current_version, status=VersionStatus.PUBLISHED)
    with pytest.raises(PublishedVersionImmutable):
        draft.plan_save(expected_edit_revision=1, content=content, layout=lay, actor_id="t")
    with pytest.raises(DraftNotDeletable):
        draft.ensure_deletable()


def test_isolated_legacy_draft_cannot_be_used_through_v2():
    draft = KGDraft.new("c", "t")
    draft.legacy_migration = "unsupported"
    with pytest.raises(LegacyDraftNotMigrated):
        draft.ensure_v2_compatible()


def test_version_is_immutable():
    draft, _, _ = saved_draft()
    with pytest.raises(AttributeError):
        draft.current_version.number = 9  # type: ignore[misc]
    assert isinstance(draft.current_version, KGVersion)
