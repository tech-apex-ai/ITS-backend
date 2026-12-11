"""PostgreSQL fixtures for the seed tests (marked `integration`).

The seed COMMITS (that is what it is for), so these tests use their own disposable
database, `its_seed_test` (same server and credentials as DATABASE_URL, or
SEED_TEST_DATABASE_URL), created on first use and migrated to head. The seed-related
tables are emptied before every test. The schema tests' `its_test` and the development
database `its` are never touched.

Run:  uv run pytest -m integration tests/seed
"""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import sessionmaker

from app.core.config import settings

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED_TEST_DATABASE = "its_seed_test"
SEED_TABLES = (
    "subjects, grade_levels, grade_subjects, slos, kg_drafts, kg_versions, kg_nodes, "
    "kg_edges, kg_layouts, kg_node_positions, kg_edit_history, reviews"
)


def seed_test_url() -> URL:
    explicit = os.environ.get("SEED_TEST_DATABASE_URL")
    url = make_url(explicit or settings.database_url)
    if not explicit:
        url = url.set(database=SEED_TEST_DATABASE)
    if not (url.database or "").endswith("_test"):
        pytest.fail(f"Refusing to run seed tests against '{url.database}' (not *_test).")
    return url


@pytest.fixture(scope="session")
def seed_engine() -> Iterator[Engine]:
    url = seed_test_url()
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.scalar(
            text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": url.database}
        )
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    cfg.attributes["database_url"] = url.render_as_string(hide_password=False)
    command.upgrade(cfg, "head")

    engine = create_engine(url, pool_pre_ping=True)
    yield engine
    engine.dispose()


@pytest.fixture
def sessions(seed_engine) -> sessionmaker:
    """A session factory on an its_seed_test whose seed-related tables are empty."""
    with seed_engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {SEED_TABLES} CASCADE"))
    return sessionmaker(bind=seed_engine, expire_on_commit=False)
