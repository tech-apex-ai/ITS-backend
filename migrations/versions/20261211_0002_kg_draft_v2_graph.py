"""KG draft V2 graph contract (branch poc/kg-draft-crud, databases its_poc / its_poc_test).

Schema changes (additive; nothing is dropped or deleted):
  kg_drafts          + title, schema_version, edit_revision, layout (JSONB), legacy_migration
  kg_versions        + schema_version, edit_revision
  kg_graph_nodes     generic typed nodes per snapshot, PK (version_id, node_id)
  kg_graph_edges     typed relationships per snapshot, composite FKs to kg_graph_nodes
  kg_version_layouts layout captured with each semantic snapshot
  kg_legacy_migration_issues   V1 records that could not be mapped

Data migration of V1 drafts (the SLO-only tables kg_nodes / edges stay untouched):
  - A V1 node (an SLO) becomes a V2 node of kind "SLO" with properties
    {"slo_id": "<business id>"}. Its UUID is deterministic (uuid5 of draft id + SLO id),
    so the same SLO keeps the same node identity in every version of a draft.
  - V1 x/y move into the version's layout positions; V1 had no viewport, so the
    neutral viewport {x: 0, y: 0, zoom: 1} is used (presentation only).
  - V1 "prerequisite" (A before B) becomes PREREQUISITE_FOR from A to B, with a
    deterministic edge UUID. No source_refs or other properties are invented.
  - V1 "related" and "part-of" have no approved V2 equivalent. A draft that has such
    an edge in ANY version is not migrated at all (a partial migration would silently
    drop relationships). It is marked legacy_migration = 'unsupported', every
    unmappable edge is recorded in kg_legacy_migration_issues, and the V2 API answers
    409 LEGACY_DRAFT_NOT_MIGRATED for it. Its V1 rows remain intact.
  - edit_revision of a migrated draft = its V1 version count (accepted V1 saves).

Revision ID: kg_draft_v2_0002
Revises: kg_draft_poc_0001
Create Date: 2026-12-11
"""

import json
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "kg_draft_v2_0002"
down_revision: str | None = "kg_draft_poc_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
NOW = sa.text("now()")

# Frozen copies (a migration must not change when application code changes later).
NODE_KINDS = (
    "Curriculum", "DevelopmentDomain", "Area", "AbstractKnowledge", "ConcreteKnowledge",
    "Subject", "SkillFamily", "TransferableSkill", "GradeOrganisation", "GradeStage",
    "GradeLevel", "GradeSubject", "Topic", "Subtopic", "ContentItem", "SLO",
    "LearningSequence", "SequenceItem",
)  # fmt: skip
EDGE_KINDS = (
    "HAS_DOMAIN", "HAS_AREA", "HAS_ABSTRACT_KNOWLEDGE", "SPECIALISED_AS", "HAS_SUBJECT",
    "HAS_TOPIC", "HAS_SKILL_FAMILY", "HAS_SKILL", "HAS_GRADE_ORGANISATION", "HAS_STAGE",
    "HAS_GRADE", "HAS_OFFERING", "FOR_SUBJECT", "HAS_SUBTOPIC", "INCLUDES_CONTENT",
    "HAS_SLO", "PRIMARY_TOPIC", "ANCHORED_IN", "COVERS", "PREREQUISITE_FOR",
    "HAS_SEQUENCE", "HAS_ITEM", "TARGETS_SLO",
)  # fmt: skip
LEGACY_EDGE_MAP = {"prerequisite": "PREREQUISITE_FOR"}  # the only approved mapping
LEGACY_NAMESPACE = uuid.UUID("6f1b0c3e-5a2d-4c8e-9b7a-2d4f8e1c0a51")
LEGACY_VIEWPORT = {"x": 0, "y": 0, "zoom": 1}
NEW_APPEND_ONLY = ("kg_graph_nodes", "kg_graph_edges", "kg_version_layouts")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    # --- kg_drafts: draft metadata, edit revision, current layout ------------------------
    op.add_column("kg_drafts", sa.Column("title", sa.Text))
    op.add_column(
        "kg_drafts", sa.Column("schema_version", sa.Integer, nullable=False, server_default="1")
    )
    op.alter_column("kg_drafts", "schema_version", server_default="2")  # existing rows: 1
    op.add_column(
        "kg_drafts", sa.Column("edit_revision", sa.Integer, nullable=False, server_default="0")
    )
    op.add_column("kg_drafts", sa.Column("layout", pg.JSONB))
    op.add_column("kg_drafts", sa.Column("legacy_migration", sa.String(16)))
    op.create_check_constraint("ck_kg_drafts_edit_revision", "kg_drafts", "edit_revision >= 0")
    op.create_check_constraint(
        "ck_kg_drafts_title_not_empty", "kg_drafts", "title IS NULL OR length(title) >= 1"
    )
    op.create_check_constraint(
        "ck_kg_drafts_layout_object",
        "kg_drafts",
        "layout IS NULL OR jsonb_typeof(layout) = 'object'",
    )
    op.create_check_constraint(
        "ck_kg_drafts_legacy_migration",
        "kg_drafts",
        "legacy_migration IS NULL OR legacy_migration IN ('migrated', 'unsupported')",
    )

    # --- kg_versions: schema version and the edit revision that created a snapshot -------
    # ADD COLUMN is DDL: the append-only row trigger does not fire.
    op.add_column(
        "kg_versions", sa.Column("schema_version", sa.Integer, nullable=False, server_default="1")
    )
    op.alter_column("kg_versions", "schema_version", server_default="2")
    op.add_column("kg_versions", sa.Column("edit_revision", sa.Integer))
    op.create_check_constraint(
        "ck_kg_versions_edit_revision", "kg_versions", "edit_revision IS NULL OR edit_revision >= 1"
    )

    # --- generic graph tables ------------------------------------------------------------
    op.create_table(
        "kg_graph_nodes",
        sa.Column(
            "version_id", pg.UUID(as_uuid=True), sa.ForeignKey("kg_versions.id"), primary_key=True
        ),
        sa.Column("node_id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("properties", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("source_refs", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.CheckConstraint(_in("kind", NODE_KINDS), name="ck_kg_graph_nodes_kind"),
        sa.CheckConstraint(
            "jsonb_typeof(properties) = 'object'", name="ck_kg_graph_nodes_properties_object"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(source_refs) = 'array'", name="ck_kg_graph_nodes_source_refs_array"
        ),
        sa.UniqueConstraint("version_id", "ordinal", name="uq_kg_graph_nodes_ordinal"),
    )
    op.create_index("ix_kg_graph_nodes_version_kind", "kg_graph_nodes", ["version_id", "kind"])
    op.create_table(
        "kg_graph_edges",
        sa.Column(
            "version_id", pg.UUID(as_uuid=True), sa.ForeignKey("kg_versions.id"), primary_key=True
        ),
        sa.Column("edge_id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("source_node_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("target_node_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("properties", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("source_refs", pg.JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        # An edge can only join nodes of its own snapshot (hence of its own draft).
        sa.ForeignKeyConstraint(
            ["version_id", "source_node_id"],
            ["kg_graph_nodes.version_id", "kg_graph_nodes.node_id"],
            name="fk_kg_graph_edges_source",
        ),
        sa.ForeignKeyConstraint(
            ["version_id", "target_node_id"],
            ["kg_graph_nodes.version_id", "kg_graph_nodes.node_id"],
            name="fk_kg_graph_edges_target",
        ),
        sa.CheckConstraint(_in("kind", EDGE_KINDS), name="ck_kg_graph_edges_kind"),
        sa.CheckConstraint(
            "jsonb_typeof(properties) = 'object'", name="ck_kg_graph_edges_properties_object"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(source_refs) = 'array'", name="ck_kg_graph_edges_source_refs_array"
        ),
        sa.UniqueConstraint("version_id", "ordinal", name="uq_kg_graph_edges_ordinal"),
    )
    op.create_index("ix_kg_graph_edges_version_kind", "kg_graph_edges", ["version_id", "kind"])
    op.create_table(
        "kg_version_layouts",
        sa.Column(
            "version_id", pg.UUID(as_uuid=True), sa.ForeignKey("kg_versions.id"), primary_key=True
        ),
        sa.Column("positions", pg.JSONB, nullable=False),
        sa.Column("viewport", pg.JSONB, nullable=False),
        sa.CheckConstraint(
            "jsonb_typeof(positions) = 'object'", name="ck_kg_version_layouts_positions"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(viewport) = 'object'", name="ck_kg_version_layouts_viewport"
        ),
    )
    op.create_table(
        "kg_legacy_migration_issues",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("draft_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("version_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("legacy_edge_id", sa.BigInteger),
        sa.Column("legacy_type", sa.String(32)),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("detected_at", TS, nullable=False, server_default=NOW),
    )
    op.create_index(
        "ix_kg_legacy_migration_issues_draft_id", "kg_legacy_migration_issues", ["draft_id"]
    )
    for table in NEW_APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION kg_forbid_change()"
        )

    _migrate_v1_data()


def _migrate_v1_data() -> None:
    conn = op.get_bind()
    q = conn.execute
    drafts = q(sa.text("SELECT id, current_version_id, current_number FROM kg_drafts")).all()
    for draft in drafts:
        unmappable = q(
            sa.text(
                "SELECT e.id, e.version_id, e.type FROM edges e "
                "JOIN kg_versions v ON v.id = e.version_id "
                "WHERE v.draft_id = :d AND e.type <> ALL(:mapped) ORDER BY e.id"
            ),
            {"d": draft.id, "mapped": list(LEGACY_EDGE_MAP)},
        ).all()
        if unmappable:
            for edge in unmappable:
                q(
                    sa.text(
                        "INSERT INTO kg_legacy_migration_issues "
                        "(draft_id, version_id, legacy_edge_id, legacy_type, reason) "
                        "VALUES (:d, :v, :e, :t, :r)"
                    ),
                    {
                        "d": draft.id,
                        "v": edge.version_id,
                        "e": edge.id,
                        "t": edge.type,
                        "r": f"V1 relationship '{edge.type}' has no approved V2 relationship "
                        "kind; the draft was isolated instead of partially migrated.",
                    },
                )
            q(
                sa.text(
                    "UPDATE kg_drafts SET legacy_migration = 'unsupported', "
                    "edit_revision = current_number WHERE id = :d"
                ),
                {"d": draft.id},
            )
            continue

        current_layout = None
        versions = q(
            sa.text("SELECT id FROM kg_versions WHERE draft_id = :d ORDER BY number"),
            {"d": draft.id},
        ).all()
        for version in versions:
            positions = {}
            node_ids = {}
            nodes = q(
                sa.text("SELECT slo_id, x, y FROM kg_nodes WHERE version_id = :v ORDER BY id"),
                {"v": version.id},
            ).all()
            for i, node in enumerate(nodes):
                node_id = uuid.uuid5(LEGACY_NAMESPACE, f"{draft.id}:node:{node.slo_id}")
                node_ids[node.slo_id] = node_id
                positions[str(node_id)] = {"x": node.x, "y": node.y}
                q(
                    sa.text(
                        "INSERT INTO kg_graph_nodes "
                        "(version_id, node_id, ordinal, kind, properties, source_refs) "
                        "VALUES (:v, :n, :o, 'SLO', CAST(:p AS jsonb), '[]'::jsonb)"
                    ),
                    {
                        "v": version.id,
                        "n": node_id,
                        "o": i,
                        "p": json.dumps({"slo_id": node.slo_id}),
                    },
                )
            edges = q(
                sa.text(
                    "SELECT from_slo_id, to_slo_id, type FROM edges "
                    "WHERE version_id = :v ORDER BY id"
                ),
                {"v": version.id},
            ).all()
            for i, edge in enumerate(edges):
                q(
                    sa.text(
                        "INSERT INTO kg_graph_edges (version_id, edge_id, ordinal, "
                        "source_node_id, target_node_id, kind) VALUES (:v, :e, :o, :s, :t, :k)"
                    ),
                    {
                        "v": version.id,
                        "e": uuid.uuid5(
                            LEGACY_NAMESPACE,
                            f"{draft.id}:edge:{edge.from_slo_id}:{edge.to_slo_id}:{edge.type}",
                        ),
                        "o": i,
                        "s": node_ids[edge.from_slo_id],
                        "t": node_ids[edge.to_slo_id],
                        "k": LEGACY_EDGE_MAP[edge.type],
                    },
                )
            q(
                sa.text(
                    "INSERT INTO kg_version_layouts (version_id, positions, viewport) "
                    "VALUES (:v, CAST(:p AS jsonb), CAST(:vp AS jsonb))"
                ),
                {"v": version.id, "p": json.dumps(positions), "vp": json.dumps(LEGACY_VIEWPORT)},
            )
            if version.id == draft.current_version_id:
                current_layout = {"positions": positions, "viewport": LEGACY_VIEWPORT}
        q(
            sa.text(
                "UPDATE kg_drafts SET legacy_migration = 'migrated', "
                "edit_revision = current_number, layout = CAST(:l AS jsonb) WHERE id = :d"
            ),
            {"d": draft.id, "l": json.dumps(current_layout) if current_layout else None},
        )


def downgrade() -> None:
    """Removes the V2 structures. WARNING: drafts created through the V2 API lose their
    graph content (only V1 rows survive). Never run against data you need."""
    for table in NEW_APPEND_ONLY:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_append_only ON {table}")
    op.drop_table("kg_legacy_migration_issues")
    op.drop_table("kg_version_layouts")
    op.drop_table("kg_graph_edges")
    op.drop_table("kg_graph_nodes")
    op.drop_constraint("ck_kg_versions_edit_revision", "kg_versions", type_="check")
    op.drop_column("kg_versions", "edit_revision")
    op.drop_column("kg_versions", "schema_version")
    for name in (
        "ck_kg_drafts_legacy_migration",
        "ck_kg_drafts_layout_object",
        "ck_kg_drafts_title_not_empty",
        "ck_kg_drafts_edit_revision",
    ):
        op.drop_constraint(name, "kg_drafts", type_="check")
    for column in ("legacy_migration", "layout", "edit_revision", "schema_version", "title"):
        op.drop_column("kg_drafts", column)
