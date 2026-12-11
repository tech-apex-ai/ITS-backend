"""Domain model tables: curriculum catalog and Knowledge Graph (Step 6).

Generated with `alembic revision --autogenerate -m "domain model tables"`, then
reviewed and adjusted by hand:

1. Circular reference kg_drafts.current_version_id <-> kg_versions.draft_id:
   fk_kg_drafts_current_version is created AFTER both tables (op.create_foreign_key)
   and dropped FIRST on downgrade. Autogenerate rendered it inside CREATE TABLE
   kg_drafts, which fails because kg_versions does not exist yet.
2. Append-only protection of graph history (triggers are invisible to autogenerate):
   - kg_nodes, kg_edges, kg_edit_history: no UPDATE, no DELETE.
   - kg_versions: no DELETE; UPDATE may change `status` only.
   TRUNCATE is not a row operation and is not blocked (test databases use it).

The CHECK constraint value lists (node kinds, relationship kinds, statuses, Bloom
levels) are literal copies: this migration does not change if Python code changes.

Downgrade drops every table created here, with ALL their data (catalog, graphs,
history). Only run it on a disposable database.

Revision ID: 2b1be329ef51
Revises:
Create Date: 2026-12-11
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "2b1be329ef51"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID_PK = dict(server_default=sa.text("gen_random_uuid()"), nullable=False)
NOW = sa.text("now()")
TS = sa.DateTime(timezone=True)
JSONB = postgresql.JSONB(astext_type=sa.Text())
FINITE = "{0} NOT IN ('NaN'::float8, 'Infinity'::float8, '-Infinity'::float8)"
OBJECT_ARRAY = (
    "jsonb_typeof(source_refs) = 'array' AND "
    "NOT jsonb_path_exists(source_refs, '$[*] ? (@.type() != \"object\")')"
)
APPEND_ONLY = ("kg_nodes", "kg_edges", "kg_edit_history")


def upgrade() -> None:
    # --- curriculum catalog --------------------------------------------------------------
    op.create_table(
        "grade_levels",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.CheckConstraint("length(btrim(name)) > 0", name=op.f("ck_grade_levels_name_not_blank")),
        sa.CheckConstraint("level >= 0", name=op.f("ck_grade_levels_level_non_negative")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_grade_levels")),
        sa.UniqueConstraint("level", name=op.f("uq_grade_levels_level")),
    )
    op.create_table(
        "subjects",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.CheckConstraint("length(btrim(code)) > 0", name=op.f("ck_subjects_code_not_blank")),
        sa.CheckConstraint("length(btrim(name)) > 0", name=op.f("ck_subjects_name_not_blank")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subjects")),
        sa.UniqueConstraint("code", name=op.f("uq_subjects_code")),
    )
    op.create_table(
        "grade_subjects",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("grade_level_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(
            ["grade_level_id"],
            ["grade_levels.id"],
            name=op.f("fk_grade_subjects_grade_level_id_grade_levels"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["subject_id"],
            ["subjects.id"],
            name=op.f("fk_grade_subjects_subject_id_subjects"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_grade_subjects")),
        sa.UniqueConstraint("subject_id", "grade_level_id", name="uq_grade_subjects_subject_grade"),
    )
    op.create_index(op.f("ix_grade_subjects_grade_level_id"), "grade_subjects", ["grade_level_id"])
    op.create_table(
        "slos",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("grade_subject_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("bloom_level", sa.String(length=16), nullable=True),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.CheckConstraint(
            "bloom_level IS NULL OR bloom_level IN "
            "('remember', 'understand', 'apply', 'analyze', 'evaluate', 'create')",
            name=op.f("ck_slos_bloom_level"),
        ),
        sa.CheckConstraint("length(btrim(code)) > 0", name=op.f("ck_slos_code_not_blank")),
        sa.CheckConstraint("length(btrim(title)) > 0", name=op.f("ck_slos_title_not_blank")),
        sa.ForeignKeyConstraint(
            ["grade_subject_id"],
            ["grade_subjects.id"],
            name=op.f("fk_slos_grade_subject_id_grade_subjects"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_slos")),
        sa.UniqueConstraint("grade_subject_id", "code", name="uq_slos_grade_subject_code"),
    )

    # --- knowledge graph: draft identity and semantic versions ---------------------------
    op.create_table(
        "kg_drafts",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("2"), nullable=False),
        sa.Column("edit_revision", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("current_version_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("updated_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.Column("updated_at", TS, server_default=NOW, nullable=False),
        sa.Column("deleted_at", TS, nullable=True),
        sa.CheckConstraint(
            "current_version_id IS NULL OR edit_revision >= 1",
            name=op.f("ck_kg_drafts_saved_if_versioned"),
        ),
        sa.CheckConstraint(
            "edit_revision >= 0", name=op.f("ck_kg_drafts_edit_revision_non_negative")
        ),
        sa.CheckConstraint(
            "schema_version >= 1", name=op.f("ck_kg_drafts_schema_version_positive")
        ),
        sa.CheckConstraint(
            "title IS NULL OR length(title) >= 1", name=op.f("ck_kg_drafts_title_not_empty")
        ),
        sa.ForeignKeyConstraint(
            ["subject_id"],
            ["subjects.id"],
            name=op.f("fk_kg_drafts_subject_id_subjects"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kg_drafts")),
        sa.UniqueConstraint("id", "current_version_id", name="uq_kg_drafts_id_current_version"),
    )
    op.create_index(op.f("ix_kg_drafts_subject_id"), "kg_drafts", ["subject_id"])
    op.create_table(
        "kg_versions",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("based_on_version_id", sa.Uuid(), nullable=True),
        sa.Column("schema_version", sa.Integer(), server_default=sa.text("2"), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "status", sa.String(length=16), server_default=sa.text("'draft'"), nullable=False
        ),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.CheckConstraint(
            "content_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_kg_versions_content_hash_sha256")
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'in_review', 'approved', 'published')",
            name=op.f("ck_kg_versions_status"),
        ),
        sa.CheckConstraint(
            "based_on_version_id IS NULL OR based_on_version_id <> id",
            name=op.f("ck_kg_versions_not_based_on_self"),
        ),
        sa.CheckConstraint(
            "based_on_version_id IS NULL OR number > 1",
            name=op.f("ck_kg_versions_first_has_no_base"),
        ),
        sa.CheckConstraint("number >= 1", name=op.f("ck_kg_versions_number_positive")),
        sa.CheckConstraint(
            "schema_version >= 1", name=op.f("ck_kg_versions_schema_version_positive")
        ),
        sa.ForeignKeyConstraint(
            ["draft_id", "based_on_version_id"],
            ["kg_versions.draft_id", "kg_versions.id"],
            name="fk_kg_versions_based_on",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["draft_id"],
            ["kg_drafts.id"],
            name=op.f("fk_kg_versions_draft_id_kg_drafts"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kg_versions")),
        sa.UniqueConstraint("draft_id", "id", name="uq_kg_versions_draft_id_id"),
        sa.UniqueConstraint("draft_id", "number", name="uq_kg_versions_draft_number"),
    )
    # Closes the draft <-> version cycle now that both tables exist.
    op.create_foreign_key(
        "fk_kg_drafts_current_version",
        "kg_drafts",
        "kg_versions",
        ["id", "current_version_id"],
        ["draft_id", "id"],
        ondelete="RESTRICT",
    )

    # --- knowledge graph: snapshot content -----------------------------------------------
    op.create_table(
        "kg_nodes",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("properties", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("source_refs", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.CheckConstraint(
            "jsonb_typeof(properties) = 'object'", name=op.f("ck_kg_nodes_properties_object")
        ),
        sa.CheckConstraint(
            "kind IN ('Curriculum', 'DevelopmentDomain', 'Area', 'AbstractKnowledge', "
            "'ConcreteKnowledge', 'Subject', 'SkillFamily', 'TransferableSkill', "
            "'GradeOrganisation', 'GradeStage', 'GradeLevel', 'GradeSubject', 'Topic', "
            "'Subtopic', 'ContentItem', 'SLO', 'LearningSequence', 'SequenceItem')",
            name=op.f("ck_kg_nodes_kind"),
        ),
        sa.CheckConstraint(OBJECT_ARRAY, name=op.f("ck_kg_nodes_source_refs_objects")),
        sa.CheckConstraint("ordinal >= 0", name=op.f("ck_kg_nodes_ordinal_non_negative")),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["kg_versions.id"],
            name=op.f("fk_kg_nodes_version_id_kg_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("version_id", "node_id", name=op.f("pk_kg_nodes")),
        sa.UniqueConstraint("version_id", "ordinal", name="uq_kg_nodes_version_ordinal"),
    )
    op.create_index("ix_kg_nodes_version_kind", "kg_nodes", ["version_id", "kind"])
    op.create_table(
        "kg_edges",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("edge_id", sa.Uuid(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("properties", JSONB, server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("source_refs", JSONB, server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.CheckConstraint(
            "jsonb_typeof(properties) = 'object'", name=op.f("ck_kg_edges_properties_object")
        ),
        sa.CheckConstraint(
            "kind <> 'PREREQUISITE_FOR' OR source_id <> target_id",
            name=op.f("ck_kg_edges_prerequisite_not_self"),
        ),
        sa.CheckConstraint(
            "kind IN ('HAS_DOMAIN', 'HAS_AREA', 'HAS_ABSTRACT_KNOWLEDGE', 'SPECIALISED_AS', "
            "'HAS_SUBJECT', 'HAS_TOPIC', 'HAS_SKILL_FAMILY', 'HAS_SKILL', "
            "'HAS_GRADE_ORGANISATION', 'HAS_STAGE', 'HAS_GRADE', 'HAS_OFFERING', 'FOR_SUBJECT', "
            "'HAS_SUBTOPIC', 'INCLUDES_CONTENT', 'HAS_SLO', 'PRIMARY_TOPIC', 'ANCHORED_IN', "
            "'COVERS', 'PREREQUISITE_FOR', 'HAS_SEQUENCE', 'HAS_ITEM', 'TARGETS_SLO')",
            name=op.f("ck_kg_edges_kind"),
        ),
        sa.CheckConstraint(OBJECT_ARRAY, name=op.f("ck_kg_edges_source_refs_objects")),
        sa.CheckConstraint("ordinal >= 0", name=op.f("ck_kg_edges_ordinal_non_negative")),
        sa.ForeignKeyConstraint(
            ["version_id", "source_id"],
            ["kg_nodes.version_id", "kg_nodes.node_id"],
            name="fk_kg_edges_source_node",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["version_id", "target_id"],
            ["kg_nodes.version_id", "kg_nodes.node_id"],
            name="fk_kg_edges_target_node",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["kg_versions.id"],
            name=op.f("fk_kg_edges_version_id_kg_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("version_id", "edge_id", name=op.f("pk_kg_edges")),
        sa.UniqueConstraint("version_id", "ordinal", name="uq_kg_edges_version_ordinal"),
    )
    op.create_index("ix_kg_edges_version_kind", "kg_edges", ["version_id", "kind"])
    op.create_index("ix_kg_edges_version_source", "kg_edges", ["version_id", "source_id"])
    op.create_index("ix_kg_edges_version_target", "kg_edges", ["version_id", "target_id"])

    # --- knowledge graph: current layout (mutable presentation) --------------------------
    op.create_table(
        "kg_layouts",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("viewport_x", sa.Float(), nullable=False),
        sa.Column("viewport_y", sa.Float(), nullable=False),
        sa.Column("zoom", sa.Float(), nullable=False),
        sa.Column("updated_at", TS, server_default=NOW, nullable=False),
        sa.CheckConstraint(
            FINITE.format("viewport_x"), name=op.f("ck_kg_layouts_viewport_x_finite")
        ),
        sa.CheckConstraint(
            FINITE.format("viewport_y"), name=op.f("ck_kg_layouts_viewport_y_finite")
        ),
        sa.CheckConstraint(
            FINITE.format("zoom") + " AND zoom > 0", name=op.f("ck_kg_layouts_zoom_positive")
        ),
        sa.ForeignKeyConstraint(
            ["draft_id", "version_id"],
            ["kg_drafts.id", "kg_drafts.current_version_id"],
            name="fk_kg_layouts_draft_current_version",
            onupdate="CASCADE",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kg_layouts")),
        sa.UniqueConstraint("draft_id", name=op.f("uq_kg_layouts_draft_id")),
        sa.UniqueConstraint("id", "version_id", name="uq_kg_layouts_id_version"),
    )
    op.create_table(
        "kg_node_positions",
        sa.Column("layout_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("x", sa.Float(), nullable=False),
        sa.Column("y", sa.Float(), nullable=False),
        sa.CheckConstraint(FINITE.format("x"), name=op.f("ck_kg_node_positions_x_finite")),
        sa.CheckConstraint(FINITE.format("y"), name=op.f("ck_kg_node_positions_y_finite")),
        sa.ForeignKeyConstraint(
            ["layout_id", "version_id"],
            ["kg_layouts.id", "kg_layouts.version_id"],
            name="fk_kg_node_positions_layout",
            onupdate="CASCADE",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["version_id", "node_id"],
            ["kg_nodes.version_id", "kg_nodes.node_id"],
            name="fk_kg_node_positions_node",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("layout_id", "node_id", name=op.f("pk_kg_node_positions")),
    )

    # --- knowledge graph: accepted-edit history ------------------------------------------
    op.create_table(
        "kg_edit_history",
        sa.Column("id", sa.Uuid(), **UUID_PK),
        sa.Column("draft_id", sa.Uuid(), nullable=False),
        sa.Column("edit_revision", sa.Integer(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("change_type", sa.String(length=16), nullable=False),
        sa.Column("title_snapshot", sa.Text(), nullable=True),
        sa.Column("layout_snapshot", JSONB, nullable=False),
        sa.Column("edited_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", TS, server_default=NOW, nullable=False),
        sa.CheckConstraint(
            "change_type IN ('created', 'content', 'presentation', 'none')",
            name=op.f("ck_kg_edit_history_change_type"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(layout_snapshot) = 'object'",
            name=op.f("ck_kg_edit_history_layout_snapshot_object"),
        ),
        sa.CheckConstraint(
            "edit_revision >= 1", name=op.f("ck_kg_edit_history_edit_revision_positive")
        ),
        sa.CheckConstraint(
            "title_snapshot IS NULL OR length(title_snapshot) >= 1",
            name=op.f("ck_kg_edit_history_title_not_empty"),
        ),
        sa.ForeignKeyConstraint(
            ["draft_id", "version_id"],
            ["kg_versions.draft_id", "kg_versions.id"],
            name="fk_kg_edit_history_version",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_kg_edit_history")),
        sa.UniqueConstraint("draft_id", "edit_revision", name="uq_kg_edit_history_draft_revision"),
    )

    # --- immutability of graph history ---------------------------------------------------
    op.execute(
        """
        CREATE FUNCTION kg_forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only: % is not allowed', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$
        """
    )
    for table in APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION kg_forbid_change()"
        )
    op.execute(
        """
        CREATE FUNCTION kg_versions_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'kg_versions is append-only: DELETE is not allowed'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF (NEW.id, NEW.draft_id, NEW.number, NEW.based_on_version_id,
                NEW.schema_version, NEW.content_hash, NEW.created_by, NEW.created_at)
               IS DISTINCT FROM
               (OLD.id, OLD.draft_id, OLD.number, OLD.based_on_version_id,
                OLD.schema_version, OLD.content_hash, OLD.created_by, OLD.created_at) THEN
                RAISE EXCEPTION 'kg_versions is immutable: only status may change'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER trg_kg_versions_immutable BEFORE UPDATE OR DELETE ON kg_versions "
        "FOR EACH ROW EXECUTE FUNCTION kg_versions_guard()"
    )


def downgrade() -> None:
    """Drops every Step 6 table. ALL catalog and graph data is lost."""
    op.execute("DROP TRIGGER IF EXISTS trg_kg_versions_immutable ON kg_versions")
    for table in APPEND_ONLY:
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_append_only ON {table}")
    op.execute("DROP FUNCTION IF EXISTS kg_versions_guard()")
    op.execute("DROP FUNCTION IF EXISTS kg_forbid_change()")

    op.drop_table("kg_edit_history")
    op.drop_table("kg_node_positions")
    op.drop_table("kg_layouts")
    op.drop_index("ix_kg_edges_version_target", table_name="kg_edges")
    op.drop_index("ix_kg_edges_version_source", table_name="kg_edges")
    op.drop_index("ix_kg_edges_version_kind", table_name="kg_edges")
    op.drop_table("kg_edges")
    op.drop_index("ix_kg_nodes_version_kind", table_name="kg_nodes")
    op.drop_table("kg_nodes")
    # Break the draft <-> version cycle before dropping either table.
    op.drop_constraint("fk_kg_drafts_current_version", "kg_drafts", type_="foreignkey")
    op.drop_table("kg_versions")
    op.drop_index(op.f("ix_kg_drafts_subject_id"), table_name="kg_drafts")
    op.drop_table("kg_drafts")
    op.drop_table("slos")
    op.drop_index(op.f("ix_grade_subjects_grade_level_id"), table_name="grade_subjects")
    op.drop_table("grade_subjects")
    op.drop_table("subjects")
    op.drop_table("grade_levels")
