"""Migration reversibility on the disposable test database (its_test).

After each round trip the live schema must match the SQLAlchemy metadata exactly
(Alembic's own comparison), and the triggers and functions must be back.
"""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from app.audit import models as audit_models  # noqa: F401
from app.core import models as core_models  # noqa: F401
from app.core.db import Base
from app.domain_model import models  # noqa: F401
from app.notifications import models as notification_models  # noqa: F401

pytestmark = pytest.mark.integration

STEP6 = "2b1be329ef51"
TASK7_TABLES = {"reviews", "audit_log", "outbox_events", "jobs", "notifications"}
ALL_TABLES = set(Base.metadata.tables)
STEP6_TABLES = ALL_TABLES - TASK7_TABLES
STEP6_TRIGGERS = {
    "trg_kg_versions_immutable",
    "trg_kg_nodes_append_only",
    "trg_kg_edges_append_only",
    "trg_kg_edit_history_append_only",
}
TASK7_TRIGGERS = {"audit_log_append_only", "audit_log_no_truncate", "jobs_set_updated_at"}
TASK7_FUNCTIONS = {"audit_log_no_change", "set_updated_at"}


def tables(engine) -> set[str]:
    return set(inspect(engine).get_table_names()) - {"alembic_version"}


def triggers(engine) -> set[str]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"))
        return {r.tgname for r in rows}


def functions(engine) -> set[str]:
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace")
        )
        return {r.proname for r in rows}


def assert_matches_metadata(engine) -> None:
    with engine.connect() as conn:
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []


def test_task_7_downgrade_removes_only_task_7_objects(engine, alembic_cfg):
    assert tables(engine) == ALL_TABLES
    try:
        command.downgrade(alembic_cfg, STEP6)
        engine.dispose()
        assert tables(engine) == STEP6_TABLES  # Step 6 untouched
        assert triggers(engine) == STEP6_TRIGGERS
        assert functions(engine).isdisjoint(TASK7_FUNCTIONS)
    finally:
        command.upgrade(alembic_cfg, "head")
        engine.dispose()
    assert tables(engine) == ALL_TABLES
    assert triggers(engine) == STEP6_TRIGGERS | TASK7_TRIGGERS
    assert TASK7_FUNCTIONS <= functions(engine)
    assert_matches_metadata(engine)


def test_full_downgrade_and_upgrade_restore_the_exact_schema(engine, alembic_cfg):
    try:
        command.downgrade(alembic_cfg, "base")
        engine.dispose()
        assert tables(engine) == set()
        assert triggers(engine) == set()
    finally:
        command.upgrade(alembic_cfg, "head")
        engine.dispose()
    assert tables(engine) == ALL_TABLES
    assert triggers(engine) == STEP6_TRIGGERS | TASK7_TRIGGERS
    assert_matches_metadata(engine)
