"""Migration reversibility on the disposable test database (its_test).

upgrade head -> downgrade base -> upgrade head, then the live schema must match the
SQLAlchemy metadata exactly (Alembic's own comparison) and the triggers must be back.
"""

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from app.core.db import Base
from app.domain_model import models  # noqa: F401

pytestmark = pytest.mark.integration

STEP6_TABLES = set(Base.metadata.tables)
TRIGGERS = {
    "trg_kg_versions_immutable",
    "trg_kg_nodes_append_only",
    "trg_kg_edges_append_only",
    "trg_kg_edit_history_append_only",
}


def tables(engine) -> set[str]:
    return set(inspect(engine).get_table_names()) - {"alembic_version"}


def triggers(engine) -> set[str]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal"))
        return {r.tgname for r in rows}


def test_upgrade_downgrade_upgrade_restores_the_exact_schema(engine, alembic_cfg):
    assert tables(engine) == STEP6_TABLES
    try:
        command.downgrade(alembic_cfg, "base")
        engine.dispose()
        assert tables(engine) == set()
        assert triggers(engine) == set()
    finally:
        command.upgrade(alembic_cfg, "head")
        engine.dispose()
    assert tables(engine) == STEP6_TABLES
    assert triggers(engine) == TRIGGERS
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []
