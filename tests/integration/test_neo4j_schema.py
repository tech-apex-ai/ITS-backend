"""The Neo4j schema against the REAL configured Neo4j (markers: integration, neo4j).

Neo4j Community Edition has one user database, so these tests run on the configured
database (NEO4J_DATABASE, `neo4j` locally). They are safe there:
- schema statements are the idempotent production schema itself (nothing is dropped);
- test data uses fresh random UUIDs and is deleted by exact id in `finally`;
- a fingerprint (node and relationship counts outside the test ids) is compared before
  and after, so existing graph data is proven untouched.
Neo4j unavailable, wrong credentials or a conflicting schema FAIL these tests: nothing
is skipped.

Run:  uv run pytest -m neo4j
"""

import uuid
from collections.abc import Iterator

import pytest
from neo4j import Driver
from neo4j.exceptions import ConstraintError, CypherSyntaxError

from app.core import neo4j_schema as schema
from app.core.config import settings
from app.core.neo4j import create_driver

pytestmark = [pytest.mark.integration, pytest.mark.neo4j]
DB = settings.neo4j_database


@pytest.fixture(scope="module")
def driver() -> Iterator[Driver]:
    """A driver owned by this test module (never the application's)."""
    drv = create_driver()
    drv.verify_connectivity()
    schema.apply_schema(drv, DB)
    yield drv
    drv.close()


def q(driver, cypher, **params):
    return driver.execute_query(cypher, params, database_=DB).records


def fingerprint(driver, version_ids, draft_ids):
    """Counts of everything that is NOT test data."""
    return q(
        driver,
        "MATCH (n) WHERE NOT (coalesce(n.version_id, '') IN $v OR coalesce(n.draft_id, '') IN $d) "
        "OPTIONAL MATCH (n)-[r]->() RETURN count(DISTINCT n) AS nodes, count(r) AS rels",
        v=version_ids,
        d=draft_ids,
    )[0].values()


@pytest.fixture
def ids(driver):
    """Fresh ids for one test; everything created under them is removed afterwards."""
    made = {"version": [], "draft": []}

    def new(kind):
        value = str(uuid.uuid4())
        made[kind].append(value)
        return value

    before = fingerprint(driver, [], [])
    try:
        yield new
    finally:
        q(
            driver,
            "MATCH (n) WHERE (n:KGNode OR n:KGVersion) AND n.version_id IN $v DETACH DELETE n",
            v=made["version"],
        )
        q(
            driver,
            "MATCH (n:PublishedGraph) WHERE n.draft_id IN $d DETACH DELETE n",
            d=made["draft"],
        )
        left = q(
            driver,
            "MATCH (n) WHERE n.version_id IN $v OR n.draft_id IN $d RETURN count(n) AS c",
            v=made["version"],
            d=made["draft"],
        )[0]["c"]
        assert left == 0, "test data was not cleaned up"
        assert fingerprint(driver, [], []) == before, "existing graph data changed"


def plan_operators(driver, cypher, **params) -> list[str]:
    plan = driver.execute_query("EXPLAIN " + cypher, params, database_=DB).summary.plan
    ops = []

    def walk(node):
        ops.append(f"{node['operatorType']} {node.get('args', {}).get('Details', '')}")
        for child in node.get("children", []):
            walk(child)

    walk(plan)
    return ops


# --- server and schema -------------------------------------------------------------------------
def test_server_is_reachable_neo4j_5_community(driver):
    (row,) = q(driver, "CALL dbms.components() YIELD versions, edition RETURN *")
    assert row["versions"][0].startswith("5.") and row["edition"] == "community"


def test_repeated_application_creates_nothing_and_verifies(driver):
    first = schema.apply_schema(driver, DB)
    second = schema.apply_schema(driver, DB)
    assert first.ok and second.ok
    assert second.created == [] and second.already_present == list(schema.REQUIRED_INDEX_NAMES)
    names = [r["name"] for r in q(driver, "SHOW INDEXES YIELD name RETURN name")]
    assert len(names) == len(set(names))


def test_live_definitions_match_and_every_required_index_is_online(driver):
    report = schema.verify_schema(driver, DB)
    assert report.ok, report.problems
    constraints = {c["name"]: c for c in report.constraints}
    assert constraints["kg_node_identity"]["properties"] == ["version_id", "node_id"]
    assert {c["type"] for c in report.constraints} == {"UNIQUENESS"}
    assert {c["entityType"] for c in report.constraints} == {"NODE"}
    indexes = {i["name"]: i for i in report.indexes}
    assert set(indexes) == set(schema.REQUIRED_INDEX_NAMES)
    assert {i["state"] for i in report.indexes} == {"ONLINE"}
    assert {i["type"] for i in report.indexes} == {"RANGE"}
    owned = {n for n, i in indexes.items() if i["owningConstraint"]}
    assert owned == {c.name for c in schema.CONSTRAINTS}
    relationship_objects = q(
        driver,
        "SHOW CONSTRAINTS YIELD name, entityType WHERE entityType = 'RELATIONSHIP' "
        "AND name IN $names RETURN name",
        names=list(schema.REQUIRED_INDEX_NAMES),
    )
    assert relationship_objects == []


# --- uniqueness enforcement ----------------------------------------------------------------
def test_duplicate_node_identity_is_rejected_even_under_another_semantic_label(driver, ids):
    version, node = ids("version"), str(uuid.uuid4())
    q(driver, "CREATE (:KGNode:SLO {version_id: $v, node_id: $n, kind: 'SLO'})", v=version, n=node)
    with pytest.raises(ConstraintError):
        q(driver, "CREATE (:KGNode:SLO {version_id: $v, node_id: $n})", v=version, n=node)
    with pytest.raises(ConstraintError):
        q(driver, "CREATE (:KGNode:Topic {version_id: $v, node_id: $n})", v=version, n=node)
    assert q(driver, "MATCH (n:KGNode {version_id: $v}) RETURN count(n) AS c", v=version)[0][
        "c"
    ] == (1)


def test_distinct_identities_and_the_same_node_id_in_other_versions_are_accepted(driver, ids):
    v1, v2, other_draft_version = ids("version"), ids("version"), ids("version")
    node = str(uuid.uuid4())
    for version in (v1, v2, other_draft_version):  # node UUID reused across versions/drafts
        q(driver, "CREATE (:KGNode:SLO {version_id: $v, node_id: $n})", v=version, n=node)
    q(driver, "CREATE (:KGNode:SLO {version_id: $v, node_id: $n})", v=v1, n=str(uuid.uuid4()))
    counts = q(
        driver,
        "MATCH (n:KGNode) WHERE n.version_id IN $vs RETURN n.version_id AS v, count(n) AS c",
        vs=[v1, v2, other_draft_version],
    )
    assert {r["v"]: r["c"] for r in counts} == {v1: 2, v2: 1, other_draft_version: 1}


def test_publication_scope_and_version_identity_are_unique(driver, ids):
    draft, version = ids("draft"), ids("version")
    q(driver, "CREATE (:PublishedGraph {draft_id: $d, subject_id: 's'})", d=draft)
    with pytest.raises(ConstraintError):
        q(driver, "CREATE (:PublishedGraph {draft_id: $d, subject_id: 's'})", d=draft)
    q(driver, "CREATE (:KGVersion {version_id: $v, draft_id: $d, number: 1})", v=version, d=draft)
    with pytest.raises(ConstraintError):
        q(
            driver,
            "CREATE (:KGVersion {version_id: $v, draft_id: $d, number: 2})",
            v=version,
            d=draft,
        )
    other_draft = ids("draft")
    q(driver, "CREATE (:PublishedGraph {draft_id: $d, subject_id: 's'})", d=other_draft)


def test_relationship_identity_is_not_enforced_by_the_database(driver, ids):
    """Approved decision: no relationship constraints. Two relationships with the same
    edge_id are accepted, so Task 18 must guarantee edge identity (MERGE by edge_id)."""
    version, edge = ids("version"), str(uuid.uuid4())
    q(
        driver,
        "CREATE (a:KGNode:SLO {version_id: $v, node_id: $a}), (b:KGNode:SLO {version_id: $v, "
        "node_id: $b}), (a)-[:PREREQUISITE_FOR {version_id: $v, edge_id: $e}]->(b), "
        "(a)-[:PREREQUISITE_FOR {version_id: $v, edge_id: $e}]->(b)",
        v=version,
        a=str(uuid.uuid4()),
        b=str(uuid.uuid4()),
        e=edge,
    )
    count = q(
        driver, "MATCH ()-[r:PREREQUISITE_FOR {edge_id: $e}]->() RETURN count(r) AS c", e=edge
    )
    assert count[0]["c"] == 2


def test_published_graph_structure_can_be_traversed(driver, ids):
    draft, version = ids("draft"), ids("version")
    a, b = str(uuid.uuid4()), str(uuid.uuid4())
    q(
        driver,
        "CREATE (g:PublishedGraph {draft_id: $d, subject_id: 's'})-[:CURRENT]->"
        "(:KGVersion {version_id: $v, draft_id: $d, number: 1}), "
        "(:KGNode:SLO {version_id: $v, node_id: $a})-[:PREREQUISITE_FOR "
        "{version_id: $v, edge_id: $e}]->(:KGNode:SLO {version_id: $v, node_id: $b})",
        d=draft,
        v=version,
        a=a,
        b=b,
        e=str(uuid.uuid4()),
    )
    rows = q(
        driver,
        "MATCH (:PublishedGraph {draft_id: $d})-[:CURRENT]->(v:KGVersion) "
        "MATCH (s:KGNode {version_id: v.version_id, node_id: $a})-[:PREREQUISITE_FOR]->(t) "
        "RETURN t.node_id AS target",
        d=draft,
        a=a,
    )
    assert [r["target"] for r in rows] == [b]


# --- indexes serve the intended queries -------------------------------------------------------
# Plain EXPLAIN is cost-based: on a nearly empty graph the planner may prefer a label scan,
# so asserting on it would be flaky. An index HINT is deterministic: Neo4j refuses to plan
# the query unless an index exists that can serve exactly that predicate.
@pytest.mark.parametrize(
    ("query", "operator", "index"),
    [
        (
            "MATCH (n:KGNode) USING INDEX n:KGNode(version_id, node_id) "
            "WHERE n.version_id = $v AND n.node_id = $n RETURN n",
            "NodeUniqueIndexSeek",
            "KGNode(version_id, node_id)",
        ),
        (
            "MATCH (n:KGNode) USING INDEX n:KGNode(version_id) WHERE n.version_id = $v RETURN n",
            "NodeIndexSeek",
            "KGNode(version_id)",
        ),
        (
            "MATCH (g:PublishedGraph) USING INDEX g:PublishedGraph(subject_id) "
            "WHERE g.subject_id = $s RETURN g",
            "NodeIndexSeek",
            "PublishedGraph(subject_id)",
        ),
        (
            "MATCH (v:KGVersion) USING INDEX v:KGVersion(draft_id) WHERE v.draft_id = $d RETURN v",
            "NodeIndexSeek",
            "KGVersion(draft_id)",
        ),
    ],
)
def test_each_index_serves_its_intended_query(driver, query, operator, index):
    ops = plan_operators(driver, query)
    assert any(op.startswith(operator) and index in op for op in ops), ops


def test_the_composite_identity_index_alone_cannot_serve_a_version_only_lookup(driver):
    """Why kg_node_version_id exists: hinting the composite index for version_id alone is
    rejected by the planner, so without the extra index every version-wide query would
    scan all KGNode nodes."""
    with pytest.raises(CypherSyntaxError, match="Cannot use index hint"):
        plan_operators(
            driver,
            "MATCH (n:KGNode) USING INDEX n:KGNode(version_id, node_id) "
            "WHERE n.version_id = $v RETURN n",
        )


# --- application startup against the real Neo4j ------------------------------------------------
def test_app_startup_applies_and_readiness_verifies_the_real_schema(driver, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    monkeypatch.setattr(settings, "neo4j_schema_auto_apply", True)
    with TestClient(main.app) as client:
        app_driver = main.app.state.neo4j_driver
        assert app_driver is not driver  # the app owns its own driver
        ready = client.get("/readyz").json()
        assert client.get("/healthz").status_code == 200
    assert ready["neo4j"] == "ok" and ready["neo4j_schema"] == "ok"
    assert main.app.state.neo4j_schema.ok
    driver.verify_connectivity()  # the test module's driver is unaffected by app shutdown
