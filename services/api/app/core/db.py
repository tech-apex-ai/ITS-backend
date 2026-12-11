"""SQLAlchemy engine, session factory and the single declarative base.

The URL comes from application settings (DATABASE_URL in .env), never from code.
Alembic (migrations/env.py) uses the same settings and the same `Base.metadata`.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import MetaData, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

# Predictable constraint names, so migrations can reference (and later alter or drop)
# every constraint by a name that is the same on every database.
# A constraint whose generated name would collide (composite keys that share their
# first column) is given an explicit name in the model instead.
NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    # Fail fast (seconds) instead of hanging when PostgreSQL is unreachable.
    pool_timeout=5,
    connect_args={"connect_timeout": 5},
)

SessionLocal = sessionmaker(
    bind=engine,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """The one declarative base for every persistence model."""

    metadata = MetaData(naming_convention=NAMING)


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed afterwards.

    The session does not commit by itself. A write must open its own transaction
    (`with session.begin(): ...`) so that the transaction boundary stays explicit.
    """
    with SessionLocal() as session:
        yield session


@contextmanager
def session_scope() -> Iterator[Session]:
    """A session plus one transaction: COMMIT on success, ROLLBACK on any error.

    Intended for scripts and application services:
        with session_scope() as session:
            session.add(...)
    """
    with SessionLocal() as session, session.begin():
        yield session
