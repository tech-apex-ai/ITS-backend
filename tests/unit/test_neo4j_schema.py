"""Neo4j schema module, CLI and FastAPI lifecycle with FAKE drivers (no Neo4j; runs in CI).

These prove the wiring: which statements run, against which database, in which order,
how failures propagate and that drivers are closed. They do NOT prove that Neo4j
enforces anything; tests/integration/test_neo4j_schema.py does that on a real server.
"""

import re
import threading

import pytest
from fastapi.testclient import TestClient
from neo4j.exceptions import ServiceUnavailable

import neo4j_schema_cli
from app import main
from app.core import neo4j_schema as schema
from app.core.config import settings
from app.domain_model.vocabulary import NodeKind, RelationshipKind

ENTERPRISE_ONLY = re.compile(r"IS NOT NULL|IS NODE KEY|IS RELATIONSHIP KEY|IS ::|IS TYPED")


def expected_constraint(spec):
    return {
        "name": spec.name,
        "type": "UNIQUENESS",
        "entityType": "NODE",
        "labelsOrTypes": [spec.label],
        "properties": list(spec.properties),
        "ownedIndex": spec.name,
    }


def expected_index(name, label, properties, owner=None, state="ONLINE"):
    return {
        "name": name,
        "type": "RANGE",
        "entityType": "NODE",
        "labelsOrTypes": [label],
        "properties": list(properties),
        "state": state,
        "owningConstraint": owner,
    }


def live_schema():
    constraints = [expected_constraint(c) for c in schema.CONSTRAINTS]
    indexes = [expected_index(c.name, c.label, c.properties, c.name) for c in schema.CONSTRAINTS]
    indexes += [expected_index(i.name, i.label, i.properties) for i in schema.INDEXES]
    indexes.append(expected_index("index_lookup", None, [], None) | {"type": "LOOKUP"})
    return constraints, indexes


class FakeResult:
    def __init__(self, rows=()):
        self.rows = list(rows)

    def consume(self):
        return None

    def data(self):
        return self.rows


class FakeSession:
    def __init__(self, driver, database):
        self.driver, self.database = driver, database

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, cypher, **params):
        d = self.driver
        d.calls.append((self.database, cypher, params))
        d.threads.add(threading.current_thread().name)
        if d.error is not None and d.fail_on in cypher:
            raise d.error
        if cypher.startswith("CREATE"):
            d.applied = True
        if cypher.startswith("SHOW CONSTRAINTS"):
            return FakeResult(d.schema()[0])
        if cypher.startswith("SHOW INDEXES"):
            return FakeResult(d.schema()[1])
        return FakeResult()


class FakeDriver:
    """Emulates an empty Neo4j that holds the intended schema after the CREATE statements."""

    instances: list["FakeDriver"] = []

    def __init__(self, applied=False, error=None, fail_on="", live=None):
        self.applied, self.error, self.fail_on, self.live = applied, error, fail_on, live
        self.calls, self.threads, self.closed = [], set(), False
        self.connectivity_error = None
        FakeDriver.instances.append(self)

    def schema(self):
        if self.live is not None:
            return self.live
        return live_schema() if self.applied else ([], [])

    def session(self, database=None):
        assert not self.closed, "a closed driver must never be used again"
        return FakeSession(self, database)

    def verify_connectivity(self):
        if self.connectivity_error:
            raise self.connectivity_error

    def execute_query(self, cypher, database_=None, **kwargs):
        class R:
            records = [{"v": "5.26.0", "edition": "community"}]

        return R()

    def close(self):
        self.closed = True


def statements(driver):
    return [c for _, c, _ in driver.calls]


# --- statement definitions -----------------------------------------------------------------
def test_every_statement_is_idempotent_and_community_compatible():
    assert len(schema.STATEMENTS) == len(schema.CONSTRAINTS) + len(schema.INDEXES)
    for statement in schema.STATEMENTS:
        assert " IF NOT EXISTS " in statement
        assert not ENTERPRISE_ONLY.search(statement), statement


def test_schema_objects_have_stable_unique_names():
    assert [c.name for c in schema.CONSTRAINTS] == [
        "published_graph_draft_id",
        "kg_version_version_id",
        "kg_node_identity",
    ]
    assert [i.name for i in schema.INDEXES] == [
        "kg_node_version_id",
        "kg_version_draft_id",
        "published_graph_subject_id",
    ]
    names = list(schema.REQUIRED_INDEX_NAMES)
    assert len(names) == len(set(names)) == 6


def test_node_identity_is_the_postgresql_kg_nodes_primary_key():
    (identity,) = [c for c in schema.CONSTRAINTS if c.label == schema.KG_NODE]
    assert identity.properties == ("version_id", "node_id")
    assert identity.cypher == (
        "CREATE CONSTRAINT kg_node_identity IF NOT EXISTS "
        "FOR (n:KGNode) REQUIRE (n.version_id, n.node_id) IS UNIQUE"
    )


def test_no_index_duplicates_a_constraint_index():
    constraint_keys = {(c.label, c.properties) for c in schema.CONSTRAINTS}
    assert not constraint_keys & {(i.label, i.properties) for i in schema.INDEXES}


def test_infrastructure_labels_and_reserved_names_cannot_collide_with_the_ontology():
    assert not schema.INFRASTRUCTURE_LABELS & {k.value for k in NodeKind}
    assert schema.CURRENT not in {k.value for k in RelationshipKind}
    assert {"version_id", "node_id", "edge_id", "draft_id"} <= schema.RESERVED_PROPERTIES


def test_no_relationship_schema_objects_are_created():
    assert not any("()-[" in s for s in schema.STATEMENTS)


# --- apply / verify --------------------------------------------------------------------------
def test_apply_runs_every_statement_on_the_explicit_database_then_waits_and_verifies():
    driver = FakeDriver()
    report = schema.apply_schema(driver, "graphdb", await_seconds=7)
    assert {database for database, _, _ in driver.calls} == {"graphdb"}
    creates = [c for c in statements(driver) if c.startswith("CREATE")]
    assert creates == list(schema.STATEMENTS)
    waits = [p for _, c, p in driver.calls if "awaitIndex" in c]
    assert waits == [{"name": n, "seconds": 7} for n in schema.REQUIRED_INDEX_NAMES]
    assert statements(driver)[-2:][0].startswith("SHOW CONSTRAINTS")
    assert report.ok and report.created == list(schema.REQUIRED_INDEX_NAMES)
    assert report.already_present == []
    assert report.other_indexes == ["index_lookup"]


def test_second_apply_creates_nothing_new():
    report = schema.apply_schema(FakeDriver(applied=True), "neo4j")
    assert report.created == [] and report.already_present == list(schema.REQUIRED_INDEX_NAMES)


def test_neo4j_errors_are_propagated_not_swallowed():
    driver = FakeDriver(error=ServiceUnavailable("down"), fail_on="CREATE CONSTRAINT")
    with pytest.raises(ServiceUnavailable):
        schema.apply_schema(driver, "neo4j")


def test_apply_raises_when_the_live_schema_differs_from_the_intended_one():
    constraints, indexes = live_schema()
    indexes[-2]["properties"] = ["something_else"]  # published_graph_subject_id
    driver = FakeDriver(live=(constraints, indexes))
    with pytest.raises(schema.SchemaError, match="published_graph_subject_id"):
        schema.apply_schema(driver, "neo4j")


@pytest.mark.parametrize(
    ("mutate", "problem"),
    [
        (lambda c, i: c.pop(0), "constraint published_graph_draft_id is missing"),
        (lambda c, i: c[2].update(properties=["node_id"]), "constraint kg_node_identity is"),
        (lambda c, i: c[1].update(type="RELATIONSHIP_UNIQUENESS"), "kg_version_version_id"),
        (lambda c, i: i[3].update(type="TEXT"), "index kg_node_version_id is TEXT"),
        (lambda c, i: i[4].update(state="POPULATING"), "kg_version_draft_id is POPULATING"),
        (lambda c, i: i[0].update(state="FAILED"), "kg_version_version_id"),
    ],
)
def test_verification_detects_incompatible_definitions(mutate, problem):
    constraints, indexes = live_schema()
    indexes.insert(0, indexes.pop(1))  # order must not matter
    mutate(constraints, indexes)
    report = schema.compare_schema("neo4j", constraints, indexes)
    assert not report.ok
    assert any(problem in p for p in report.problems), report.problems


def test_an_equivalent_object_under_another_name_is_reported_not_renamed():
    constraints, indexes = live_schema()
    renamed = next(i for i in indexes if i["name"] == "kg_node_version_id")
    renamed["name"] = "legacy_version_index"
    report = schema.compare_schema("neo4j", constraints, indexes)
    assert report.problems == [
        "index kg_node_version_id is missing "
        "(an equivalent object exists under the name 'legacy_version_index')"
    ]


def test_unmanaged_schema_objects_are_listed_but_not_problems():
    constraints, indexes = live_schema()
    constraints.append({"name": "someone_elses", "labelsOrTypes": ["X"], "properties": ["y"]})
    report = schema.compare_schema("neo4j", constraints, indexes)
    assert report.ok and report.other_constraints == ["someone_elses"]


# --- CLI ---------------------------------------------------------------------------------------
def test_cli_succeeds_prints_a_summary_and_closes_its_driver(capsys):
    driver = FakeDriver()
    assert neo4j_schema_cli.main([], driver_factory=lambda: driver) == 0
    out = capsys.readouterr().out
    assert "Created this run: published_graph_draft_id" in out
    assert "completed successfully" in out
    assert driver.closed


def test_cli_second_run_reports_nothing_created(capsys):
    assert neo4j_schema_cli.main([], driver_factory=lambda: FakeDriver(applied=True)) == 0
    assert "Created this run: none" in capsys.readouterr().out


def test_cli_fails_closes_its_driver_and_never_prints_the_password(capsys, monkeypatch):
    monkeypatch.setattr(settings, "neo4j_password", "s3cret-pw")
    driver = FakeDriver()
    driver.connectivity_error = ServiceUnavailable("cannot reach neo4j with s3cret-pw")
    assert neo4j_schema_cli.main([], driver_factory=lambda: driver) == 1
    captured = capsys.readouterr()
    assert "s3cret-pw" not in captured.out + captured.err
    assert "ServiceUnavailable" in captured.err
    assert driver.closed


def test_cli_reports_verification_problems_with_a_non_zero_exit(capsys):
    constraints, indexes = live_schema()
    constraints.pop()
    driver = FakeDriver(live=(constraints, indexes))
    assert neo4j_schema_cli.main([], driver_factory=lambda: driver) == 1
    assert "constraint kg_node_identity is missing" in capsys.readouterr().err
    assert driver.closed


# --- FastAPI lifespan and readiness --------------------------------------------------------------
@pytest.fixture
def fake_drivers(monkeypatch):
    FakeDriver.instances = []
    made = []

    def factory():
        driver = FakeDriver(**made.pop(0)) if made else FakeDriver()
        return driver

    monkeypatch.setattr(main, "create_driver", factory)
    monkeypatch.setitem(main._READINESS_CHECKS, "postgres", lambda app: None)
    monkeypatch.setitem(main._READINESS_CHECKS, "valkey", lambda app: None)
    return made


def test_startup_does_not_touch_the_schema_when_auto_apply_is_off(fake_drivers):
    with TestClient(main.app) as client:
        assert client.get("/healthz").status_code == 200
    (driver,) = FakeDriver.instances
    assert not any(c.startswith("CREATE") for c in statements(driver))
    assert driver.closed


def test_startup_applies_the_schema_off_the_event_loop_on_the_configured_database(
    fake_drivers, monkeypatch
):
    monkeypatch.setattr(settings, "neo4j_schema_auto_apply", True)
    monkeypatch.setattr(settings, "neo4j_database", "graphdb")
    with TestClient(main.app) as client:
        ready = client.get("/readyz")
    (driver,) = FakeDriver.instances
    assert [c for c in statements(driver) if c.startswith("CREATE")] == list(schema.STATEMENTS)
    assert {database for database, _, _ in driver.calls} == {"graphdb"}
    assert threading.main_thread().name not in driver.threads  # worker thread, not the loop
    assert ready.status_code == 200
    assert ready.json() == {"postgres": "ok", "neo4j": "ok", "neo4j_schema": "ok", "valkey": "ok"}


def test_failed_schema_startup_degrades_readiness_but_not_liveness(fake_drivers, monkeypatch):
    monkeypatch.setattr(settings, "neo4j_schema_auto_apply", True)
    fake_drivers.append({"error": ServiceUnavailable("neo4j down"), "fail_on": ""})
    with TestClient(main.app) as client:  # startup does not fail
        assert client.get("/healthz").status_code == 200
        ready = client.get("/readyz")
    assert ready.status_code == 503
    assert ready.json()["neo4j_schema"] == "unavailable"
    assert FakeDriver.instances[0].closed


def test_each_lifespan_gets_a_new_driver_and_closes_it(fake_drivers):
    for _ in range(2):
        with TestClient(main.app) as client:
            client.get("/healthz")
    first, second = FakeDriver.instances
    assert first is not second and first.closed and second.closed


def test_schema_readiness_is_cached_between_checks():
    now = [0.0]
    status = main.Neo4jSchemaStatus(recheck_seconds=30, clock=lambda: now[0])
    driver = FakeDriver(applied=True)
    assert status.is_ready(driver, "neo4j") and status.is_ready(driver, "neo4j")
    shows = lambda: sum(c.startswith("SHOW CONSTRAINTS") for c in statements(driver))  # noqa: E731
    assert shows() == 1
    now[0] = 31.0
    assert status.is_ready(driver, "neo4j") and shows() == 2
    assert not any(c.startswith("CREATE") for c in statements(driver))  # never applies
