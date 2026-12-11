"""KG draft PoC schema (branch poc/kg-draft-crud, database its_poc only).

Diagram tables: slos, kg_versions, kg_nodes, edges, audit_log, outbox_events.
Supporting tables: curricula, users, api_tokens, curriculum_editors, kg_drafts.

Revision ID: kg_draft_poc_0001
Revises:
Create Date: 2026-12-09
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision: str = "kg_draft_poc_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
NOW = sa.text("now()")


def upgrade() -> None:
    # --- reference data and identities --------------------------------------------
    op.create_table(
        "curricula",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("title", sa.Text, nullable=False),
    )
    op.create_table(
        "slos",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("curriculum_id", sa.String(64), sa.ForeignKey("curricula.id"), nullable=False),
        sa.Column("title", sa.Text, nullable=False),
    )
    op.create_index("ix_slos_curriculum_id", "slos", ["curriculum_id"])
    op.create_table(
        "users",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("display_name", sa.Text, nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.CheckConstraint("role IN ('teacher', 'viewer')", name="ck_users_role"),
    )
    op.create_table(
        "api_tokens",
        sa.Column("token_sha256", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("label", sa.Text, nullable=False),
        sa.Column("revoked_at", TS),
    )
    op.create_index("ix_api_tokens_user_id", "api_tokens", ["user_id"])
    op.create_table(
        "curriculum_editors",
        sa.Column("curriculum_id", sa.String(64), sa.ForeignKey("curricula.id"), primary_key=True),
        sa.Column("user_id", sa.String(64), sa.ForeignKey("users.id"), primary_key=True),
    )

    # --- drafts and immutable versions ------------------------------------------------
    op.create_table(
        "kg_drafts",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("curriculum_id", sa.String(64), sa.ForeignKey("curricula.id"), nullable=False),
        sa.Column("current_version_id", pg.UUID(as_uuid=True)),  # FK added below
        sa.Column("current_number", sa.Integer, nullable=False, server_default="0"),
        sa.Column("created_by", sa.String(64), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.Column("updated_at", TS, nullable=False, server_default=NOW),
        sa.Column("updated_by", sa.String(64), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("deleted_at", TS),
        sa.Column("deleted_by", sa.String(64), sa.ForeignKey("users.id")),
        sa.CheckConstraint("current_number >= 0", name="ck_kg_drafts_number"),
        sa.CheckConstraint(
            "(deleted_at IS NULL) = (deleted_by IS NULL)", name="ck_kg_drafts_deleted_pair"
        ),
        # Lets kg_versions prove it belongs to the draft's own curriculum.
        sa.UniqueConstraint("id", "curriculum_id", name="uq_kg_drafts_id_curriculum"),
    )
    op.create_index(
        "ix_kg_drafts_active_by_curriculum",
        "kg_drafts",
        ["curriculum_id", "updated_at"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_table(
        "kg_versions",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("draft_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("curriculum_id", sa.String(64), nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("based_on_version_id", pg.UUID(as_uuid=True), sa.ForeignKey("kg_versions.id")),
        sa.Column("created_by", sa.String(64), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.ForeignKeyConstraint(
            ["draft_id", "curriculum_id"],
            ["kg_drafts.id", "kg_drafts.curriculum_id"],
            name="fk_kg_versions_draft_same_curriculum",
        ),
        sa.UniqueConstraint("draft_id", "number", name="uq_kg_versions_draft_number"),
        sa.CheckConstraint("number >= 1", name="ck_kg_versions_number_positive"),
        sa.CheckConstraint("status IN ('draft', 'published')", name="ck_kg_versions_status"),
        sa.CheckConstraint(
            "(number = 1) = (based_on_version_id IS NULL)",
            name="ck_kg_versions_based_on_iff_not_first",
        ),
    )
    op.create_foreign_key(
        "fk_kg_drafts_current_version", "kg_drafts", "kg_versions", ["current_version_id"], ["id"]
    )
    op.create_table(
        "kg_nodes",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "version_id", pg.UUID(as_uuid=True), sa.ForeignKey("kg_versions.id"), nullable=False
        ),
        sa.Column("slo_id", sa.String(64), sa.ForeignKey("slos.id"), nullable=False),
        sa.Column("x", sa.Float, nullable=False),
        sa.Column("y", sa.Float, nullable=False),
        sa.UniqueConstraint("version_id", "slo_id", name="uq_kg_nodes_version_slo"),
    )
    op.create_table(
        "edges",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "version_id", pg.UUID(as_uuid=True), sa.ForeignKey("kg_versions.id"), nullable=False
        ),
        sa.Column("from_slo_id", sa.String(64), nullable=False),
        sa.Column("to_slo_id", sa.String(64), nullable=False),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("created_by", sa.String(64), sa.ForeignKey("users.id"), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id", "from_slo_id"],
            ["kg_nodes.version_id", "kg_nodes.slo_id"],
            name="fk_edges_from_node",
        ),
        sa.ForeignKeyConstraint(
            ["version_id", "to_slo_id"],
            ["kg_nodes.version_id", "kg_nodes.slo_id"],
            name="fk_edges_to_node",
        ),
        sa.UniqueConstraint(
            "version_id", "from_slo_id", "to_slo_id", "type", name="uq_edges_no_duplicates"
        ),
        sa.CheckConstraint("from_slo_id <> to_slo_id", name="ck_edges_no_self_loop"),
        sa.CheckConstraint("type IN ('prerequisite', 'related', 'part-of')", name="ck_edges_type"),
    )

    # --- audit and outbox ------------------------------------------------------------
    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("actor_id", sa.String(64), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("resource_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("version_id", pg.UUID(as_uuid=True)),
        sa.Column("timestamp", TS, nullable=False, server_default=NOW),
        sa.Column("metadata", pg.JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_audit_log_resource_id", "audit_log", ["resource_id"])
    op.create_table(
        "outbox_events",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("aggregate_id", pg.UUID(as_uuid=True), nullable=False),
        sa.Column("payload", pg.JSONB, nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=NOW),
        sa.Column("processed_at", TS),
    )
    op.create_index("ix_outbox_events_aggregate_id", "outbox_events", ["aggregate_id"])
    op.create_index(
        "ix_outbox_events_unprocessed",
        "outbox_events",
        ["created_at"],
        postgresql_where=sa.text("processed_at IS NULL"),
    )

    # --- immutability: history and audit are append-only ------------------------------
    op.execute(
        """
        CREATE FUNCTION kg_forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only: % is not allowed', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$;
        """
    )
    for table in ("kg_versions", "kg_nodes", "edges", "audit_log"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION kg_forbid_change()"
        )


def downgrade() -> None:
    for table in ("kg_versions", "kg_nodes", "edges", "audit_log"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_append_only ON {table}")
    op.execute("DROP FUNCTION IF EXISTS kg_forbid_change()")
    op.drop_table("outbox_events")
    op.drop_table("audit_log")
    op.drop_table("edges")
    op.drop_table("kg_nodes")
    op.drop_constraint("fk_kg_drafts_current_version", "kg_drafts", type_="foreignkey")
    op.drop_table("kg_versions")
    op.drop_table("kg_drafts")
    op.drop_table("curriculum_editors")
    op.drop_table("api_tokens")
    op.drop_table("users")
    op.drop_table("slos")
    op.drop_table("curricula")
