"""Suite-wide test configuration.

Database-independent tests must not depend on the developer's .env: the local .env
enables NEO4J_SCHEMA_AUTO_APPLY, which would make every FastAPI lifespan contact Neo4j.
It is switched off here, explicitly, for every test; tests that exercise startup schema
initialisation switch it on themselves (with a fake driver, or against real Neo4j).
"""

import pytest

from app.core.config import settings


@pytest.fixture(autouse=True)
def _no_neo4j_schema_auto_apply(monkeypatch):
    monkeypatch.setattr(settings, "neo4j_schema_auto_apply", False)
