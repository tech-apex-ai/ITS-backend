"""PostgreSQL fixtures for the Step 6 schema tests.

Integration tests (marked `integration`) run only against the disposable database
`its_test`, on the same server and with the same credentials as DATABASE_URL, or
against TEST_DATABASE_URL when that is set. Its name must end in "_test": the
development database `its` is never touched. Each test runs inside a transaction
that is rolled back, so no rows persist between tests.

Run:  uv run pytest -m integration
CI runs `uv run pytest -q`, which deselects these tests (no database needed).
"""

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app.core.config import settings

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE = "its_test"


def test_database_url() -> str:
    explicit = os.environ.get("TEST_DATABASE_URL")
    url = make_url(explicit or settings.database_url)
    if not explicit:
        url = url.set(database=TEST_DATABASE)
    if not (url.database or "").endswith("_test"):
        pytest.fail(f"Refusing to run schema tests against '{url.database}' (not *_test).")
    return url.render_as_string(hide_password=False)


@pytest.fixture(scope="session")
def alembic_cfg() -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    cfg.attributes["database_url"] = test_database_url()
    return cfg


@pytest.fixture(scope="session")
def engine(alembic_cfg) -> Iterator[Engine]:
    command.upgrade(alembic_cfg, "head")
    eng = create_engine(alembic_cfg.attributes["database_url"], pool_pre_ping=True)
    yield eng
    eng.dispose()


@pytest.fixture
def conn(engine) -> Iterator[Connection]:
    """A connection inside a transaction that is always rolled back."""
    with engine.connect() as connection:
        outer = connection.begin()
        try:
            yield connection
        finally:
            outer.rollback()


def run(conn: Connection, sql: str, **params):
    return conn.execute(text(sql), params)


def violates(conn: Connection, constraint: str, sql: str, **params) -> None:
    """Assert that `sql` fails because of the named constraint (or trigger message)."""
    with pytest.raises(DBAPIError) as info, conn.begin_nested():
        conn.execute(text(sql), params)
    diag = getattr(info.value.orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    message = str(info.value.orig)
    assert name == constraint or constraint in message, (name, message)


# --- data builders -------------------------------------------------------------------
HASH = "a" * 64


def new_subject(conn, code="MATH") -> uuid.UUID:
    return run(
        conn,
        "INSERT INTO subjects (code, name) VALUES (:c, :n) RETURNING id",
        c=code,
        n=f"{code} subject",
    ).scalar_one()


def new_grade_subject(conn, subject_id, level=6) -> uuid.UUID:
    grade = run(
        conn,
        "INSERT INTO grade_levels (level, name) VALUES (:l, :n) "
        "ON CONFLICT (level) DO UPDATE SET name = EXCLUDED.name RETURNING id",
        l=level,
        n=f"Grade {level}",
    ).scalar_one()
    return run(
        conn,
        "INSERT INTO grade_subjects (subject_id, grade_level_id) VALUES (:s, :g) RETURNING id",
        s=subject_id,
        g=grade,
    ).scalar_one()


def new_draft(conn, subject_id) -> uuid.UUID:
    return run(
        conn,
        "INSERT INTO kg_drafts (subject_id, created_by, updated_by) "
        "VALUES (:s, 'teacher-1', 'teacher-1') RETURNING id",
        s=subject_id,
    ).scalar_one()


def new_version(conn, draft_id, number=1, based_on=None) -> uuid.UUID:
    return run(
        conn,
        "INSERT INTO kg_versions (draft_id, number, based_on_version_id, content_hash, "
        "created_by) VALUES (:d, :n, :b, :h, 'teacher-1') RETURNING id",
        d=draft_id,
        n=number,
        b=based_on,
        h=HASH,
    ).scalar_one()


def set_current(conn, draft_id, version_id, revision) -> None:
    run(
        conn,
        "UPDATE kg_drafts SET current_version_id = :v, edit_revision = :r WHERE id = :d",
        v=version_id,
        r=revision,
        d=draft_id,
    )


def new_node(conn, version_id, node_id, ordinal, kind="SLO", **json) -> None:
    run(
        conn,
        "INSERT INTO kg_nodes (version_id, node_id, ordinal, kind, properties, source_refs) "
        "VALUES (:v, :n, :o, :k, CAST(:p AS jsonb), CAST(:r AS jsonb))",
        v=version_id,
        n=node_id,
        o=ordinal,
        k=kind,
        p=json.get("properties", "{}"),
        r=json.get("source_refs", "[]"),
    )


def new_edge(conn, version_id, edge_id, ordinal, source, target, kind="PREREQUISITE_FOR"):
    run(
        conn,
        "INSERT INTO kg_edges (version_id, edge_id, ordinal, source_id, target_id, kind) "
        "VALUES (:v, :e, :o, :s, :t, :k)",
        v=version_id,
        e=edge_id,
        o=ordinal,
        s=source,
        t=target,
        k=kind,
    )


@pytest.fixture
def graph(conn):
    """A subject with one draft at revision 1: v1 = (A) -PREREQUISITE_FOR-> (B)."""
    subject = new_subject(conn)
    draft = new_draft(conn, subject)
    v1 = new_version(conn, draft)
    a, b, e = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    new_node(conn, v1, a, 0)
    new_node(conn, v1, b, 1, kind="Topic")
    new_edge(conn, v1, e, 0, a, b)
    set_current(conn, draft, v1, 1)
    return {"subject": subject, "draft": draft, "v1": v1, "a": a, "b": b, "edge": e}
