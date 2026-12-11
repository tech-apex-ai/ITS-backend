"""Metadata tests (no database): tables, vocabularies and constraint naming.

These run in CI. Database behaviour is tested in test_constraints.py (PostgreSQL).
"""

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint

# Every model module, as migrations/env.py imports them.
from app.audit import models as audit_models  # noqa: F401
from app.core import models as core_models  # noqa: F401
from app.core.db import NAMING, Base
from app.domain_model import models  # noqa: F401
from app.domain_model.vocabulary import (
    GRAPH_SCHEMA_VERSION,
    BloomLevel,
    NodeKind,
    RelationshipKind,
    VersionStatus,
)
from app.notifications import models as notification_models  # noqa: F401

EXPECTED_TABLES = {
    "subjects",
    "grade_levels",
    "grade_subjects",
    "slos",
    "kg_drafts",
    "kg_versions",
    "kg_nodes",
    "kg_edges",
    "kg_layouts",
    "kg_node_positions",
    "kg_edit_history",
}
expected_task_7 = {
    "reviews",
    "audit_log",
    "outbox_events",
    "jobs",
    "notifications",
}

# The enums of the V2GraphSave contract, copied from the frontend's JSON Schema.
V2_NODE_KINDS = [
    "Curriculum", "DevelopmentDomain", "Area", "AbstractKnowledge", "ConcreteKnowledge",
    "Subject", "SkillFamily", "TransferableSkill", "GradeOrganisation", "GradeStage",
    "GradeLevel", "GradeSubject", "Topic", "Subtopic", "ContentItem", "SLO",
    "LearningSequence", "SequenceItem",
]  # fmt: skip
V2_RELATIONSHIP_KINDS = [
    "HAS_DOMAIN", "HAS_AREA", "HAS_ABSTRACT_KNOWLEDGE", "SPECIALISED_AS", "HAS_SUBJECT",
    "HAS_TOPIC", "HAS_SKILL_FAMILY", "HAS_SKILL", "HAS_GRADE_ORGANISATION", "HAS_STAGE",
    "HAS_GRADE", "HAS_OFFERING", "FOR_SUBJECT", "HAS_SUBTOPIC", "INCLUDES_CONTENT",
    "HAS_SLO", "PRIMARY_TOPIC", "ANCHORED_IN", "COVERS", "PREREQUISITE_FOR",
    "HAS_SEQUENCE", "HAS_ITEM", "TARGETS_SLO",
]  # fmt: skip


def table(name):
    return Base.metadata.tables[name]


def constraint(table_name, name):
    return next(c for c in table(table_name).constraints if c.name == name)


def test_domain_tables_registered():
    assert EXPECTED_TABLES <= set(Base.metadata.tables)


def test_task_7_tables_registered_in_the_same_metadata():
    assert expected_task_7 <= set(Base.metadata.tables)
    assert set(Base.metadata.tables) == EXPECTED_TABLES | expected_task_7  # nothing else


def test_vocabularies_match_the_v2_contract():
    assert [k.value for k in NodeKind] == V2_NODE_KINDS
    assert [k.value for k in RelationshipKind] == V2_RELATIONSHIP_KINDS
    assert GRAPH_SCHEMA_VERSION == 2
    assert [b.value for b in BloomLevel] == [
        "remember", "understand", "apply", "analyze", "evaluate", "create"
    ]  # fmt: skip
    assert [s.value for s in VersionStatus] == ["draft", "in_review", "approved", "published"]


def test_kind_checks_list_every_contract_kind():
    node_check = str(constraint("kg_nodes", "ck_kg_nodes_kind").sqltext)
    edge_check = str(constraint("kg_edges", "ck_kg_edges_kind").sqltext)
    assert all(f"'{k}'" in node_check for k in V2_NODE_KINDS)
    assert all(f"'{k}'" in edge_check for k in V2_RELATIONSHIP_KINDS)


def test_shared_metadata_uses_the_naming_convention():
    assert Base.metadata.naming_convention == NAMING
    assert table("subjects").primary_key.name == "pk_subjects"
    names = []
    for t in Base.metadata.tables.values():
        for c in (*t.constraints, *t.indexes):
            assert c.name, f"unnamed constraint on {t.name}"
            names.append(str(c.name))
    assert all(len(n) <= 63 for n in names), "PostgreSQL truncates identifiers > 63 chars"
    assert len(names) == len(set(names)), "constraint names must be unique"


def test_graph_identity_is_scoped_per_version():
    assert [c.name for c in table("kg_nodes").primary_key.columns] == ["version_id", "node_id"]
    assert [c.name for c in table("kg_edges").primary_key.columns] == ["version_id", "edge_id"]


def test_edge_endpoints_use_composite_foreign_keys_into_the_same_version():
    fks = {
        c.name: ([col.name for col in c.columns], [e.target_fullname for e in c.elements])
        for c in table("kg_edges").constraints
        if isinstance(c, ForeignKeyConstraint)
    }
    assert fks["fk_kg_edges_source_node"] == (
        ["version_id", "source_id"],
        ["kg_nodes.version_id", "kg_nodes.node_id"],
    )
    assert fks["fk_kg_edges_target_node"] == (
        ["version_id", "target_id"],
        ["kg_nodes.version_id", "kg_nodes.node_id"],
    )


def test_catalog_deletions_cannot_cascade_into_graph_history():
    for t in ("grade_subjects", "slos", "kg_drafts", "kg_versions", "kg_nodes", "kg_edges"):
        for fk in table(t).foreign_key_constraints:
            assert fk.ondelete == "RESTRICT", (t, fk.name)


def test_layout_is_separate_from_semantic_nodes():
    assert {"x", "y"}.isdisjoint(table("kg_nodes").columns.keys())
    assert {"x", "y"} <= set(table("kg_node_positions").columns.keys())
    uniques = [
        [c.name for c in u.columns]
        for u in table("kg_layouts").constraints
        if isinstance(u, UniqueConstraint)
    ]
    assert ["draft_id"] in uniques  # one current layout per draft


def test_versions_and_history_are_unique_per_draft():
    assert isinstance(constraint("kg_versions", "uq_kg_versions_draft_number"), UniqueConstraint)
    assert isinstance(
        constraint("kg_edit_history", "uq_kg_edit_history_draft_revision"), UniqueConstraint
    )
    assert isinstance(
        constraint("kg_drafts", "ck_kg_drafts_edit_revision_non_negative"), CheckConstraint
    )


def test_draft_current_version_is_created_after_both_tables():
    fk = constraint("kg_drafts", "fk_kg_drafts_current_version")
    assert fk.use_alter is True


# --- Step 7 ---------------------------------------------------------------------------
def index(table_name, name):
    return next(i for i in table(table_name).indexes if i.name == name)


def test_task_7_indexes():
    cols = {
        ("audit_log", "ix_audit_target"): ["target_type", "target_id"],
        ("audit_log", "ix_audit_actor_at"): ["actor_id", "at"],
        ("outbox_events", "ix_outbox_pending"): ["created_at"],
        ("jobs", "ix_jobs_creator_status"): ["created_by", "status"],
        ("notifications", "ix_notifications_inbox"): ["user_id", "read_at", "created_at"],
        ("reviews", "ix_reviews_version_id"): ["version_id"],
    }
    for (t, name), expected in cols.items():
        assert [c.name for c in index(t, name).columns] == expected, name
    where = index("outbox_events", "ix_outbox_pending").dialect_options["postgresql"]["where"]
    assert str(where) == "status = 'pending'"


def test_reviews_reference_one_exact_version_without_cascade():
    (fk,) = table("reviews").foreign_key_constraints
    assert [e.target_fullname for e in fk.elements] == ["kg_versions.id"]
    assert fk.ondelete == "RESTRICT"


def test_identity_columns_have_no_user_foreign_keys_yet():
    for t, col in [
        ("reviews", "reviewer_id"),
        ("audit_log", "actor_id"),
        ("jobs", "created_by"),
        ("notifications", "user_id"),
    ]:
        assert not table(t).columns[col].foreign_keys, (t, col)
    assert not table("jobs").columns["result_id"].foreign_keys  # generic result reference


def test_audit_log_uses_a_bigint_identity_key():
    pk = table("audit_log").columns["id"]
    assert pk.primary_key and pk.identity is not None
    assert str(pk.type) == "BIGINT"
