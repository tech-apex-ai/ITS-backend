"""Live PostgreSQL fixtures for the KG draft PoC (database its_poc_test only).

Run with:  uv run pytest -m integration
Nothing here connects at import time, so CI (which deselects these tests)
never needs a database.
"""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.db import get_session
from app.main import app
from app.persistence.seed import seed

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE = "its_poc_test"
TABLES = (
    "outbox_events, audit_log, kg_legacy_migration_issues, kg_version_layouts, kg_graph_edges, "
    "kg_graph_nodes, edges, kg_nodes, kg_versions, kg_drafts, "
    "curriculum_editors, api_tokens, users, slos, curricula"
)

TEACHER = {"Authorization": "Bearer dev-token-teacher-001"}
OTHER_TEACHER = {"Authorization": "Bearer dev-token-teacher-002"}
VIEWER = {"Authorization": "Bearer dev-token-viewer-001"}


@pytest.fixture(scope="session")
def alembic_cfg():
    url = settings.poc_test_database_url
    if not url:
        pytest.fail("POC_TEST_DATABASE_URL is not set (see .env.poc).")
    if make_url(url).database != TEST_DATABASE:
        pytest.fail(f"Integration tests only run against '{TEST_DATABASE}'.")
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    cfg.attributes["database_url"] = url
    return cfg


@pytest.fixture(scope="session")
def test_engine(alembic_cfg):
    url = alembic_cfg.attributes["database_url"]
    command.upgrade(alembic_cfg, "head")
    engine = create_engine(url, pool_pre_ping=True)
    yield engine
    engine.dispose()


@pytest.fixture
def db(test_engine):
    """A clean, seeded database for each test; returns a session factory."""
    with test_engine.begin() as conn:
        # TRUNCATE is not blocked by the append-only row triggers (test reset only).
        conn.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
    factory = sessionmaker(bind=test_engine, expire_on_commit=False)
    with factory() as session:
        seed(session)
    return factory


@pytest.fixture
def client(db):
    def _session():
        with db() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    # raise_server_exceptions=False: see the 500 response, as an HTTP client would.
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def count(test_engine):
    def _count(table: str, where: str = "true") -> int:
        with test_engine.connect() as conn:
            return conn.execute(text(f"SELECT count(*) FROM {table} WHERE {where}")).scalar_one()

    return _count
