from fastapi.testclient import TestClient

from app.main import app


def test_healthz():
    # `with` runs the real lifespan (startup + shutdown); schema auto-apply is off for
    # tests (tests/conftest.py) and the Neo4j driver connects lazily, so no database
    # is needed.
    with TestClient(app) as client:
        r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}
