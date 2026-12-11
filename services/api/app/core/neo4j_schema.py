"""Neo4j schema for PUBLISHED Knowledge Graphs (Step 9): constraints and indexes only.

Neo4j is a derived, read-optimised projection of approved PostgreSQL graph versions;
PostgreSQL stays the source of truth. Nothing here writes graph data: publication
(PostgreSQL -> Neo4j) is Task 18.

Published graph model (see docs/STEP_09_NEO4J_SCHEMA.md):

    (:PublishedGraph {draft_id, subject_id})      one per KG draft (publication scope)
        -[:CURRENT]->
    (:KGVersion {version_id, draft_id, number, published_at})
    (:KGNode:<Kind> {version_id, node_id, kind, ...})   every node of a projected version
        -[:<RELATIONSHIP_KIND> {version_id, edge_id}]->
    (:KGNode:<Kind> {...})

Identity = PostgreSQL's: a KGNode is (version_id, node_id), exactly the kg_nodes primary
key, as strings. Each projected version is its own node set, so versions never merge and
a node UUID reused by another draft can never collide.

Every statement is idempotent (`IF NOT EXISTS`). `IF NOT EXISTS` does not prove that an
existing object has the intended definition, so `verify_schema` compares the live
definitions (SHOW CONSTRAINTS / SHOW INDEXES) with the expected ones. Nothing is ever
dropped or replaced automatically: a conflicting object is reported.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from neo4j import Driver

logger = logging.getLogger(__name__)

# Infrastructure labels: never equal to a V2 node kind (the semantic labels).
PUBLISHED_GRAPH = "PublishedGraph"
KG_VERSION = "KGVersion"
KG_NODE = "KGNode"
INFRASTRUCTURE_LABELS = frozenset({PUBLISHED_GRAPH, KG_VERSION, KG_NODE})

# Property names owned by the projection. User-provided V2 `properties` must never be
# written over these (Task 18 contract).
RESERVED_PROPERTIES = frozenset(
    {"version_id", "node_id", "edge_id", "draft_id", "subject_id", "kind", "number"}
    | {"published_at"}
)
# The activation relationship (PublishedGraph -> its current KGVersion).
CURRENT = "CURRENT"


@dataclass(frozen=True)
class ConstraintSpec:
    """A node property uniqueness constraint (Community Edition) and why it exists."""

    name: str
    label: str
    properties: tuple[str, ...]
    purpose: str

    @property
    def cypher(self) -> str:
        props = ", ".join(f"n.{p}" for p in self.properties)
        target = props if len(self.properties) == 1 else f"({props})"
        return (
            f"CREATE CONSTRAINT {self.name} IF NOT EXISTS "
            f"FOR (n:{self.label}) REQUIRE {target} IS UNIQUE"
        )


@dataclass(frozen=True)
class IndexSpec:
    """A node RANGE index and the query it supports."""

    name: str
    label: str
    properties: tuple[str, ...]
    purpose: str

    @property
    def cypher(self) -> str:
        props = ", ".join(f"n.{p}" for p in self.properties)
        return f"CREATE INDEX {self.name} IF NOT EXISTS FOR (n:{self.label}) ON ({props})"


CONSTRAINTS: tuple[ConstraintSpec, ...] = (
    ConstraintSpec(
        "published_graph_draft_id",
        PUBLISHED_GRAPH,
        ("draft_id",),
        "One publication scope per KG draft: the entry point of tutoring queries.",
    ),
    ConstraintSpec(
        "kg_version_version_id",
        KG_VERSION,
        ("version_id",),
        "A PostgreSQL kg_versions row is projected at most once.",
    ),
    ConstraintSpec(
        "kg_node_identity",
        KG_NODE,
        ("version_id", "node_id"),
        "Node identity = kg_nodes primary key; shared by all 18 semantic labels.",
    ),
)

INDEXES: tuple[IndexSpec, ...] = (
    IndexSpec(
        "kg_node_version_id",
        KG_NODE,
        ("version_id",),
        "All nodes of one version (verification, deletion of an obsolete version). "
        "Verified on 5.26: the composite identity index cannot serve version_id alone "
        "(Neo4j rejects that index hint), so this index is not redundant.",
    ),
    IndexSpec(
        "kg_version_draft_id",
        KG_VERSION,
        ("draft_id",),
        "All projected versions of a draft: stale-job checks and cleanup of versions "
        "that are not CURRENT (failed or superseded projections).",
    ),
    IndexSpec(
        "published_graph_subject_id",
        PUBLISHED_GRAPH,
        ("subject_id",),
        "The published graphs of a subject (a subject may have several drafts).",
    ),
)

STATEMENTS: tuple[str, ...] = tuple(c.cypher for c in CONSTRAINTS) + tuple(
    i.cypher for i in INDEXES
)
# Every index the schema needs ONLINE: the explicit ones plus the constraint-backed ones
# (a uniqueness constraint owns a RANGE index of the same name).
REQUIRED_INDEX_NAMES: tuple[str, ...] = tuple(c.name for c in CONSTRAINTS) + tuple(
    i.name for i in INDEXES
)


class SchemaError(RuntimeError):
    """The schema could not be applied, or the live schema differs from the intended one."""

    def __init__(self, message: str, problems: list[str] | None = None):
        self.problems = problems or []
        detail = "; ".join(self.problems)
        super().__init__(f"{message}: {detail}" if detail else message)


@dataclass
class SchemaReport:
    database: str
    constraints: list[dict[str, Any]] = field(default_factory=list)  # ours, as found
    indexes: list[dict[str, Any]] = field(default_factory=list)  # ours, as found
    other_constraints: list[str] = field(default_factory=list)  # not managed here
    other_indexes: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)  # set by apply_schema
    already_present: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


# --- reading the live schema ------------------------------------------------------------
_SHOW_CONSTRAINTS = (
    "SHOW CONSTRAINTS YIELD name, type, entityType, labelsOrTypes, properties, ownedIndex "
    "RETURN name, type, entityType, labelsOrTypes, properties, ownedIndex"
)
_SHOW_INDEXES = (
    "SHOW INDEXES YIELD name, type, entityType, labelsOrTypes, properties, state, "
    "owningConstraint RETURN name, type, entityType, labelsOrTypes, properties, state, "
    "owningConstraint"
)


def read_schema(driver: Driver, database: str) -> tuple[list[dict], list[dict]]:
    with driver.session(database=database) as session:
        constraints = session.run(_SHOW_CONSTRAINTS).data()
        indexes = session.run(_SHOW_INDEXES).data()
    return constraints, indexes


def compare_schema(database: str, constraints: list[dict], indexes: list[dict]) -> SchemaReport:
    """Compare live definitions with the intended ones (pure: no database access)."""
    report = SchemaReport(database)
    by_name_c = {c["name"]: c for c in constraints}
    by_name_i = {i["name"]: i for i in indexes}

    for spec in CONSTRAINTS:
        found = by_name_c.get(spec.name)
        if found is None:
            report.problems.append(
                f"constraint {spec.name} is missing" + _equivalent(constraints, spec)
            )
            continue
        report.constraints.append(found)
        expected = ("UNIQUENESS", "NODE", [spec.label], list(spec.properties), spec.name)
        actual = (
            found["type"],
            found["entityType"],
            found["labelsOrTypes"],
            found["properties"],
            found["ownedIndex"],
        )
        if actual != expected:
            report.problems.append(
                f"constraint {spec.name} is {_fmt(actual)}, expected {_fmt(expected)} "
                "(not changed automatically)"
            )

    for spec in INDEXES:
        found = by_name_i.get(spec.name)
        if found is None:
            report.problems.append(f"index {spec.name} is missing" + _equivalent(indexes, spec))
            continue
        expected = ("RANGE", "NODE", [spec.label], list(spec.properties), None)
        actual = (
            found["type"],
            found["entityType"],
            found["labelsOrTypes"],
            found["properties"],
            found["owningConstraint"],
        )
        if actual != expected:
            report.problems.append(
                f"index {spec.name} is {_fmt(actual)}, expected {_fmt(expected)} "
                "(not changed automatically)"
            )

    for name in REQUIRED_INDEX_NAMES:
        found = by_name_i.get(name)
        if found is None:
            if name in by_name_c:
                report.problems.append(f"constraint {name} has no backing index {name}")
            continue
        report.indexes.append(found)
        if found["state"] != "ONLINE":
            report.problems.append(f"index {name} is {found['state']}, not ONLINE")

    managed = set(REQUIRED_INDEX_NAMES)
    report.other_constraints = sorted(set(by_name_c) - managed)
    report.other_indexes = sorted(set(by_name_i) - managed)
    return report


def _equivalent(objects: list[dict], spec: ConstraintSpec | IndexSpec) -> str:
    """Name an object with the same schema under another name (IF NOT EXISTS skips it)."""
    for obj in objects:
        if obj.get("labelsOrTypes") == [spec.label] and obj.get("properties") == list(
            spec.properties
        ):
            return f" (an equivalent object exists under the name {obj['name']!r})"
    return ""


def _fmt(definition: tuple) -> str:
    return "/".join(str(part) for part in definition)


def verify_schema(driver: Driver, database: str) -> SchemaReport:
    """Read-only check of the live schema against the intended definitions."""
    constraints, indexes = read_schema(driver, database)
    return compare_schema(database, constraints, indexes)


# --- applying ----------------------------------------------------------------------------
def apply_schema(driver: Driver, database: str, await_seconds: int = 60) -> SchemaReport:
    """Create the missing constraints and indexes, wait until ONLINE, then verify.

    Idempotent. Raises (never swallows) on a Neo4j error, on an index that is not ONLINE
    within `await_seconds`, or on a live definition that differs from the intended one.
    """
    constraints, indexes = read_schema(driver, database)
    before = {c["name"] for c in constraints} | {i["name"] for i in indexes}
    with driver.session(database=database) as session:
        for statement in STATEMENTS:
            session.run(statement).consume()
        for name in REQUIRED_INDEX_NAMES:
            # Bounded wait for this index only (raises if not ONLINE in time).
            session.run(
                "CALL db.awaitIndex($name, $seconds)", name=name, seconds=await_seconds
            ).consume()

    report = verify_schema(driver, database)
    report.created = [n for n in REQUIRED_INDEX_NAMES if n not in before]
    report.already_present = [n for n in REQUIRED_INDEX_NAMES if n in before]
    if not report.ok:
        logger.error("Neo4j schema verification failed on %s: %s", database, report.problems)
        raise SchemaError(
            f"Neo4j schema on database '{database}' is not as intended", report.problems
        )
    logger.info(
        "Neo4j schema verified on %s: %d constraints, %d indexes ONLINE (created: %s)",
        database,
        len(report.constraints),
        len(report.indexes),
        ", ".join(report.created) or "none",
    )
    return report
