# Step 9 — Neo4j schema for published Knowledge Graphs

Branch: `feature/domain-model` · Neo4j 5.26.35 Community, database `neo4j` · PostgreSQL `its`
(head `ce57797529e6`, unchanged)

## 1. Task 9 objective

Prepare Neo4j to hold **published** Knowledge Graphs:

- uniqueness constraints and indexes for the published-graph model;
- idempotent initialisation that checks every definition;
- startup integration, controlled by configuration;
- a manual CLI;
- tests and documentation.

No graph data is written. The PostgreSQL→Neo4j publication workflow is Task 18. An
empty Neo4j database with a verified schema is the intended result of this step, and
that is the current state: 0 nodes, 0 relationships.

## 2. Relationship with Tasks 6, 7 and 8

| Task | What Task 9 takes from it |
|---|---|
| 6 | Ownership (a KG draft belongs to a subject, and a subject may have many drafts), the identity rules (`kg_nodes` primary key `(version_id, node_id)`), and the 18 node kinds and 23 relationship kinds of `app/domain_model/vocabulary.py` |
| 7 | `outbox_events` and `jobs`: the future publication pipeline (section 25) will use them |
| 8 | Seed data stays in PostgreSQL. It is **not** copied into Neo4j. The migration history (`2b1be329ef51 → ce57797529e6`) is untouched, and there is still no migration `0001` (Step 8 §4) |

## 3. PostgreSQL versus Neo4j responsibilities

```mermaid
flowchart LR
  subgraph PG["PostgreSQL: source of truth"]
    cat[Curriculum catalog]
    drafts[KG drafts, versions, nodes, edges]
    lay[Layouts, edit history]
    ops[Reviews, audit, outbox, jobs, notifications]
  end
  subgraph N4J["Neo4j: derived, read-optimised projection"]
    pub[Published graphs only]
  end
  drafts -- "Task 18: publish an approved version (outbox → worker)" --> pub
  pub -. "never written back" .-> PG
  editor[Graph editor] -- draft saves --> drafts
  tutor[Tutoring queries: prerequisites, neighbourhoods, paths] --> pub
```

- **PostgreSQL:** everything editable or auditable. It is the only source of truth.
- **Neo4j:** published versions only, for traversal, prerequisite closure, learning
  paths, recommendations and analytics. Draft saves never touch Neo4j. Neo4j can always
  be rebuilt from PostgreSQL.

## 4. Approved publication scope

These decisions were approved on 2026-12-11 after the Task 6 model was inspected:

| Question | Answer |
|---|---|
| Does a KG belong to a curriculum or a subject? | To a **subject** (`kg_drafts.subject_id`). There is no curriculum table; `Curriculum` is a node kind inside the graph |
| Can several drafts share a subject? | Yes (Task 6 decision) |
| **Publication scope** | **One KG draft.** Each draft has at most one *current* published version |
| Can several published graphs coexist? | Yes: one per draft, so a subject may have several |
| Can a published graph contain several subjects? | Nothing prevents it; the graph content is free V2 content |
| Can node UUIDs repeat across drafts? | PostgreSQL only guarantees uniqueness **within a version**, so yes. A global constraint on `node_id` would wrongly merge graphs |

## 5. Neo4j node label architecture

There is **one identity system** for all semantic nodes. Every projected graph node
carries:

- the shared base label `KGNode`, which holds the identity constraint and the
  version-wide index;
- exactly one **semantic label** equal to its V2 kind, for type-specific traversal
  (`MATCH (s:SLO)`).

```cypher
(:KGNode:Curriculum)  (:KGNode:Subject)  (:KGNode:GradeLevel)  (:KGNode:Topic)  (:KGNode:SLO) …
```

Three **infrastructure labels** hold publication metadata: `PublishedGraph`,
`KGVersion` and `KGNode`. None of them equals a V2 kind, and a unit test guards that, so
publication metadata can never be confused with a semantic `Curriculum` or `Subject`
node. Semantic labels need no schema objects of their own: label lookups use Neo4j's
built-in label (token lookup) index.

## 6. Supported semantic node kinds

All 18 V2 kinds are supported, as the semantic label (and the `kind` property):

- Curriculum, DevelopmentDomain, Area, AbstractKnowledge, ConcreteKnowledge, Subject;
- SkillFamily, TransferableSkill;
- GradeOrganisation, GradeStage, GradeLevel, GradeSubject;
- Topic, Subtopic, ContentItem, SLO;
- LearningSequence, SequenceItem.

The source is `NodeKind` in `app/domain_model/vocabulary.py`. Task 18 must take the
label only from this enum, never from user input.

## 7. Supported relationship kinds

All 23 V2 kinds are used as the Neo4j relationship **type**, with the same name and
direction:

- HAS_DOMAIN, HAS_AREA, HAS_ABSTRACT_KNOWLEDGE, SPECIALISED_AS, HAS_SUBJECT, HAS_TOPIC;
- HAS_SKILL_FAMILY, HAS_SKILL;
- HAS_GRADE_ORGANISATION, HAS_STAGE, HAS_GRADE, HAS_OFFERING, FOR_SUBJECT;
- HAS_SUBTOPIC, INCLUDES_CONTENT, HAS_SLO, PRIMARY_TOPIC, ANCHORED_IN, COVERS;
- PREREQUISITE_FOR, HAS_SEQUENCE, HAS_ITEM, TARGETS_SLO.

For example, `(a:KGNode:SLO)-[:PREREQUISITE_FOR]->(b:KGNode:SLO)` means *a* must be
learnt before *b*. There is no legacy `PREREQUISITE`, `RELATED` or `PART_OF`. No
source/target restrictions are added: the endpoint table is still only a proposal.

## 8. Publication metadata model

```mermaid
graph LR
  G["(:PublishedGraph)<br/>draft_id, subject_id"] -- ":CURRENT" --> V["(:KGVersion)<br/>version_id, draft_id,<br/>number, published_at"]
  N1["(:KGNode:SLO)<br/>version_id, node_id, kind, …"] -- ":PREREQUISITE_FOR<br/>{version_id, edge_id}" --> N2["(:KGNode:SLO)<br/>version_id, node_id, kind, …"]
  T["(:KGNode:Topic)"] -- ":HAS_SLO {version_id, edge_id}" --> N1
  V -. "shares version_id with its nodes (no edges needed)" .- N1
```

| Element | Purpose | Minimum properties |
|---|---|---|
| `PublishedGraph` | The publication scope (one KG draft): the stable entry point for tutoring queries | `draft_id`, `subject_id` |
| `KGVersion` | A projected, immutable semantic version | `version_id`, `draft_id`, `number`, `published_at` |
| `CURRENT` | Activation: which projected version is live for the scope | — |
| `KGNode` (+ kind) | A node of one projected version | `version_id`, `node_id`, `kind` |
| relationship | An edge of one projected version | `version_id`, `edge_id` |

There is no `KGVersion→KGNode` relationship: the shared `version_id` plus the
`kg_node_version_id` index replaces thousands of membership relationships. A
curriculum ID is not stored separately, because the curriculum is semantic content
(a `Curriculum` node) and not an ownership entity.

## 9. PostgreSQL-to-Neo4j identity mapping

The approved option is **B, version-scoped composite identity**. All UUIDs are stored as
strings, and Neo4j internal IDs or element IDs are never used as business identifiers.

| Neo4j | Identity | PostgreSQL source |
|---|---|---|
| `(:PublishedGraph {draft_id})` | `draft_id` | `kg_drafts.id` |
| `(:KGVersion {version_id})` | `version_id` | `kg_versions.id` (`number` = `kg_versions.number`) |
| `(:KGNode {version_id, node_id})` | `(version_id, node_id)` | `kg_nodes` primary key `(version_id, node_id)` |
| relationship `{version_id, edge_id}` | `(version_id, edge_id)` | `kg_edges` primary key `(version_id, edge_id)` |
| `PublishedGraph.subject_id` | — | `kg_drafts.subject_id` |

Each published version is its own node set. A node UUID kept across v1 and v2 of a
draft, or reused by another draft, can therefore never merge two graphs. Going back to
PostgreSQL is a direct primary-key lookup: no derived identifiers, nothing to decode.

## 10. Uniqueness constraint inventory

All three are **node property uniqueness** constraints. They are Community Edition
features, and each owns a RANGE index of the same name.

| Name | Definition | Why |
|---|---|---|
| `published_graph_draft_id` | `(:PublishedGraph) draft_id IS UNIQUE` | One publication scope per draft, so one `CURRENT` anchor |
| `kg_version_version_id` | `(:KGVersion) version_id IS UNIQUE` | A PostgreSQL version is projected at most once |
| `kg_node_identity` | `(:KGNode) (version_id, node_id) IS UNIQUE` | The node identity, shared by all 18 semantic labels. The test shows that an `SLO` and a `Topic` with the same identity are rejected |

**Relationship constraints: none** (approved). Relationship uniqueness constraints *are*
available in Community 5.26: this was checked with a temporary probe constraint, which
was then dropped. But they are per relationship type, so 23 constraints would be needed.
Because nodes are version-scoped, an edge can only connect nodes of one version, so no
relationship filter is needed for isolation. Edge identity is therefore Task 18's
responsibility (MERGE by `edge_id`). A test documents that the database does not
enforce it.

A uniqueness constraint does not make a property mandatory: a node without `node_id`
is accepted. Existence constraints are Enterprise-only, so required properties must be
guaranteed by the Task 18 projection code and its tests.

## 11. Node index inventory

| Name | Definition | Duplicate of a constraint index? |
|---|---|---|
| `kg_node_version_id` | RANGE `(:KGNode) version_id` | **No.** Verified on 5.26: Neo4j rejects using the composite `(version_id, node_id)` index for a `version_id`-only predicate ("Cannot use index hint … Must use the properties `version_id`, `node_id`") |
| `kg_version_draft_id` | RANGE `(:KGVersion) draft_id` | No |
| `published_graph_subject_id` | RANGE `(:PublishedGraph) subject_id` | No |

The three constraint-owned indexes (section 10) make **6 required indexes**. Together
with Neo4j's 2 built-in LOOKUP indexes, the server shows 8 indexes.

Considered and **not** created:

- **`kind`:** the semantic label already serves kind lookups (`MATCH (n:SLO)`).
- **SLO code:** V2 `properties` are free-form. The PoC samples use `slo_id`, while the
  Step 8 seed uses `code`, so no contract yet says where an SLO code lives. Task 18 must
  define the native SLO properties first; then add a `(:SLO) code` index (with
  `version_id` if lookups are per version).
- **`curriculum_id`:** there is no curriculum ownership entity (section 8).

## 12. Relationship index inventory

**None** (approved decision).

- Traversal starts from an indexed node and follows relationships without scanning, so
  relationship property indexes would not speed it up.
- Version isolation is already guaranteed by the version-scoped nodes.
- Deleting an obsolete version is `MATCH (n:KGNode {version_id: $v}) DETACH DELETE n`,
  using `kg_node_version_id`.

Revisit this only if Task 18 or later measurements show a query that looks up a
relationship by its own properties, for example a direct edge lookup by `edge_id`.

## 13. Query patterns supported by each index

| Query (future) | Index used |
|---|---|
| Entry point: `MATCH (g:PublishedGraph {draft_id: $d})-[:CURRENT]->(v)` | `published_graph_draft_id` |
| Published graphs of a subject: `MATCH (g:PublishedGraph {subject_id: $s})` | `published_graph_subject_id` |
| Start a traversal: `MATCH (n:KGNode {version_id: $v, node_id: $n})-[:PREREQUISITE_FOR*]->(m)` | `kg_node_identity` |
| Everything in one version (verify, delete obsolete, export): `MATCH (n:KGNode {version_id: $v})` | `kg_node_version_id` |
| Versions of a draft that are not current (stale-job checks, cleanup) | `kg_version_draft_id` |
| Has this version already been projected? (idempotency) | `kg_version_version_id` |

`tests/integration/test_neo4j_schema.py` proves each mapping with an index hint, which
Neo4j refuses to plan unless the index can serve that exact predicate. A plain `EXPLAIN`
is cost-based and may pick a label scan on an almost empty graph. Real performance
figures need real data, so they are deferred to Task 18 and later.

## 14. Neo4j Community Edition limitations

- **One user database.** Tests cannot use a separate Neo4j database, so they run on
  `neo4j` with random IDs and exact-ID cleanup (section 22).
- **Shared container.** The PoC branch uses the *same* `its-neo4j` container and `neo4j`
  database (same `docker-compose.yml` service and volume). Separate PostgreSQL databases
  do **not** isolate Neo4j. The PoC only runs a readiness check against Neo4j and writes
  no graph data, so there is no conflict today. Since the schema objects are
  database-wide, both branches see them.
- **No Enterprise features:** no existence, node key, relationship key or property type
  constraints. A unit test rejects such syntax.
- **No role-based schema privileges:** "app user cannot create schema" cannot be
  configured in Community. Production restrictions need Enterprise or Aura, and
  `NEO4J_SCHEMA_AUTO_APPLY=false` there.

## 15. Flexible JSON property mapping considerations (contract for Task 18)

Neo4j properties must be scalars or homogeneous lists. V2 `properties` and
`source_refs` are arbitrary JSON. The rules for Task 18:

1. **PostgreSQL keeps the complete original** `properties` and `source_refs`. Neo4j is
   never the only copy.
2. **Reserved names are written by the projection only:** `version_id`, `node_id`,
   `edge_id`, `draft_id`, `subject_id`, `kind`, `number`, `published_at`
   (`RESERVED_PROPERTIES` in `app/core/neo4j_schema.py`). A user property with a
   reserved name must never overwrite them: drop it with a warning, or store it under a
   prefix.
3. **Promote explicitly:** a short, approved per-kind list of scalar fields becomes
   native properties (for example `name`, `code`, `statement`). Homogeneous scalar lists
   are allowed.
4. **Do not flatten** nested objects into dotted property names, because that causes
   collisions and unbounded property sets.
5. **JSON strings only where needed:** the rest of the content, if wanted for display,
   goes in one `properties_json` string. Provenance (`source_refs`) is either kept in
   PostgreSQL or summarised explicitly (for example a `source_documents` list).

## 16. Schema initialisation flow

```mermaid
flowchart TD
  A["apply_schema(driver, database, await_seconds)"] --> B[SHOW CONSTRAINTS / SHOW INDEXES: names before]
  B --> C["run 3 CREATE CONSTRAINT … IF NOT EXISTS + 3 CREATE INDEX … IF NOT EXISTS<br/>(one session, explicit database)"]
  C --> D["CALL db.awaitIndex(name, await_seconds) for each of the 6 required indexes"]
  D --> E["verify_schema: compare live definitions with the intended ones"]
  E -->|problems| F["raise SchemaError (nothing dropped or renamed)"]
  E -->|ok| G["SchemaReport: created / already present / other objects"]
  C -.->|Neo4j error| H[propagated, never swallowed]
  D -.->|timeout / FAILED index| H
```

**Where:** `services/api/app/core/neo4j_schema.py`. `CONSTRAINTS` and `INDEXES` are
named specs, each with its purpose. `STATEMENTS` is the generated Cypher.
`compare_schema` is pure (unit-tested) and `verify_schema` is read-only.

**What is compared**, for each managed object, by name:

- type (`UNIQUENESS`, `RANGE`);
- entity type (`NODE`);
- label;
- property list, in order;
- the constraint's owned index, and that an explicit index has no owner;
- state `ONLINE`.

`IF NOT EXISTS` silently skips a *same-name* or *equivalent* object even when its
definition differs. Verification catches that case and reports it, for example "an
equivalent object exists under the name 'x'". Unmanaged objects, such as the built-in
LOOKUP indexes, are listed but are not errors.

## 17. FastAPI startup and shutdown lifecycle

```mermaid
sequenceDiagram
  participant L as lifespan (app/main.py)
  participant T as worker thread
  participant N as Neo4j
  L->>L: driver = create_driver() → app.state.neo4j_driver
  alt NEO4J_SCHEMA_AUTO_APPLY=true
    L->>T: asyncio.to_thread(apply_schema, …)
    T->>N: CREATE … IF NOT EXISTS, awaitIndex, SHOW …
    alt success
      T-->>L: report → neo4j_schema status = verified (logged)
    else failure
      T-->>L: exception → status = failed, logged; app keeps starting (degraded)
    end
  end
  L->>L: yield (serve requests)
  L->>L: finally: driver.close(); valkey.close(); engine.dispose()
```

- **One driver per lifespan.** The module-level driver was removed
  (`app/core/neo4j.py` is now `create_driver()`), so a restarted app never reuses a
  closed driver. Tests start the same app twice and get two drivers, both closed.
- **Sync driver, never on the event loop.** Schema work runs in `asyncio.to_thread`,
  which a test asserts.
- **Unchanged:** PostgreSQL (`engine.dispose()`) and Valkey (`valkey.close()`).
  Cleanup now runs in `finally`.
- **Policy: degraded start (approved).** If auto-apply fails, for example because Neo4j
  is down, the app still starts, logs one error (no secrets) and reports through
  readiness. Verified for real with Neo4j unreachable: startup took about 2 s,
  `/healthz` returned 200, and `/readyz` returned 503 with
  `{"postgres":"ok","neo4j":"unavailable","neo4j_schema":"unavailable","valkey":"ok"}`.

## 18. Manual CLI usage

```powershell
uv run python services/api/neo4j_schema_cli.py                 # default wait 60 s
uv run python services/api/neo4j_schema_cli.py --await-seconds 120
```

The CLI:

1. loads the settings;
2. prints the target without credentials (`bolt://localhost:7687 db=neo4j user=neo4j`);
3. creates its own driver and verifies connectivity;
4. prints the server version and edition;
5. runs `apply_schema` and prints a summary;
6. always closes the driver.

It exits with **0** only when the schema is verified, and **1** on any failure:
connectivity, authentication, a Neo4j error, a timeout or a conflicting definition.
The password is scrubbed from error messages. It never drops anything and is safe to
repeat.

## 19. Configuration settings

| Setting (env var) | Default | Meaning |
|---|---|---|
| `NEO4J_DATABASE` | `neo4j` | Passed explicitly to every session |
| `NEO4J_SCHEMA_AUTO_APPLY` | **`false`** | Create and verify the schema at app startup |
| `NEO4J_SCHEMA_AWAIT_SECONDS` | `60` | Upper bound for indexes to come ONLINE |

| Environment | `NEO4J_SCHEMA_AUTO_APPLY` | Schema is created by |
|---|---|---|
| Local development | `true` (`.env.example`, local `.env`) | App startup, or the CLI |
| Automated tests | forced `false` by `tests/conftest.py`; startup tests switch it on themselves | Tests call `apply_schema` directly |
| CI (current) | not set, so `false`; no Neo4j service | — (unit tests only) |
| Production | `false` | The CLI, as a controlled deployment step |

## 20. Health and readiness behaviour

- **`GET /healthz` (liveness):** unchanged, always 200 while the process runs, whatever
  the state of Neo4j.
- **`GET /readyz` (readiness):** checks `postgres`, `neo4j` (connectivity), the new
  **`neo4j_schema`**, and `valkey`. It returns 200 only if all are `ok`, otherwise 503,
  as before. Error details go to the server log, not the response.
- **`neo4j_schema` check:** **read-only** (`SHOW CONSTRAINTS` / `SHOW INDEXES`, no
  CREATE), and its result is cached for 30 s, so readiness never initialises the
  schema and never queries Neo4j on every request. After a failed startup, readiness
  turns `ok` once the schema has been applied (by the CLI or a restart) and the next
  re-check succeeds.

## 21. Database verification queries

These work in Neo4j Browser (<http://localhost:7474>, with the configured credentials)
or `docker exec -it its-neo4j cypher-shell -u neo4j`.

```cypher
SHOW CONSTRAINTS YIELD name, type, labelsOrTypes, properties
RETURN name, type, labelsOrTypes, properties ORDER BY name;
```

| name | type | labelsOrTypes | properties |
|---|---|---|---|
| kg_node_identity | UNIQUENESS | [KGNode] | [version_id, node_id] |
| kg_version_version_id | UNIQUENESS | [KGVersion] | [version_id] |
| published_graph_draft_id | UNIQUENESS | [PublishedGraph] | [draft_id] |

```cypher
SHOW INDEXES YIELD name, type, state, labelsOrTypes, properties, owningConstraint
RETURN name, type, state, labelsOrTypes, properties, owningConstraint ORDER BY name;
```

| name | type | state | labelsOrTypes | properties | owningConstraint |
|---|---|---|---|---|---|
| index_343aff4e | LOOKUP | ONLINE | null | null | null (built-in, node labels) |
| index_f7700477 | LOOKUP | ONLINE | null | null | null (built-in, relationship types) |
| kg_node_identity | RANGE | ONLINE | [KGNode] | [version_id, node_id] | kg_node_identity |
| kg_node_version_id | RANGE | ONLINE | [KGNode] | [version_id] | null |
| kg_version_draft_id | RANGE | ONLINE | [KGVersion] | [draft_id] | null |
| kg_version_version_id | RANGE | ONLINE | [KGVersion] | [version_id] | kg_version_version_id |
| published_graph_draft_id | RANGE | ONLINE | [PublishedGraph] | [draft_id] | published_graph_draft_id |
| published_graph_subject_id | RANGE | ONLINE | [PublishedGraph] | [subject_id] | null |

```cypher
SHOW INDEXES YIELD name, state WHERE state <> 'ONLINE' RETURN name, state;   // → no rows
MATCH (n) OPTIONAL MATCH (n)-[r]->() RETURN count(DISTINCT n), count(r);     // → 0, 0
```

Totals: **3 constraints**, all on nodes, none on relationships. **8 indexes**: the 3
owned by constraints, 3 explicit, and 2 built-in LOOKUP indexes. All are ONLINE.

## 22. Constraint violation demonstration

Run this in Neo4j Browser. It uses throw-away IDs; the last statement removes them.

```cypher
CREATE (:KGNode:SLO   {version_id: 'demo-v', node_id: 'demo-n'});
CREATE (:KGNode:Topic {version_id: 'demo-v', node_id: 'demo-n'});
// → Neo.ClientError.Schema.ConstraintValidationFailed:
//   Node(…) already exists with label `KGNode` and properties `version_id` = 'demo-v', `node_id` = 'demo-n'
CREATE (:KGNode:SLO   {version_id: 'demo-v2', node_id: 'demo-n'});   // accepted: another version
MATCH (n:KGNode) WHERE n.version_id IN ['demo-v', 'demo-v2'] DETACH DELETE n;
```

The automated tests do the same with random UUIDs:

- the duplicate is rejected under the same label and under a different semantic label;
- the same `node_id` is accepted in other versions and drafts;
- a duplicate `PublishedGraph.draft_id` and a duplicate `KGVersion.version_id` are
  rejected.

## 23. Idempotency verification

CLI runs against the real server on 2026-12-11 (both exit code 0):

| Run | Created | Already present |
|---|---|---|
| 1 | `published_graph_draft_id`, `kg_version_version_id`, `kg_node_version_id`, `kg_version_draft_id`, `published_graph_subject_id` | `kg_node_identity`, created earlier the same day while probing the server's composite-constraint support |
| 2 | none | all 6 |

After both runs the server still had 3 constraints and 8 indexes, with no duplicates.
The integration test `test_repeated_application_creates_nothing_and_verifies` repeats
this check on every run.

## 24. Automated test results (2026-12-11)

| Command | Result |
|---|---|
| `uv run ruff format .` / `ruff check .` / `ruff format --check .` | 44 files unchanged / all checks passed / 44 formatted |
| `uv run pytest -q` (CI, no databases) | **79 passed**, 0 failed, 0 skipped |
| `uv run pytest -m neo4j` (real Neo4j 5.26.35, database `neo4j`) | **14 passed**, 0 skipped |
| `uv run pytest -m integration` (PostgreSQL `its_test` + `its_seed_test` + Neo4j) | **104 passed**, 0 failed, 0 skipped (run twice, both green) |
| `uv run alembic current` / `heads` / `check` | `ce57797529e6 (head)` / same / no new operations; `migrations/` unchanged |
| `uv lock --check` | up to date (no new dependency) |

The one warning is the existing Starlette `httpx` deprecation.

New tests:

- **`tests/unit/test_neo4j_schema.py` (fake drivers; these do not prove that Neo4j
  enforces anything):**
  - statements are idempotent and Community-only, with stable names;
  - the identity equals the `kg_nodes` primary key, and no index duplicates a
    constraint index;
  - no infrastructure label or reserved name collides with the ontology;
  - no relationship schema objects are created;
  - every statement runs, in order, on the explicit database, followed by a bounded
    wait and verification;
  - a second apply creates nothing, and errors propagate;
  - mismatches are detected: missing, wrong properties, wrong type, POPULATING or
    FAILED, renamed equivalent;
  - the CLI exits 0 or 1, always closes its driver, and never prints the password;
  - the startup policy works: auto-apply off or on, the schema work runs off the event
    loop, a failure degrades readiness but not liveness, each lifespan gets a new
    closed driver, and readiness caching never applies the schema.
- **`tests/integration/test_neo4j_schema.py` (real server):**
  - connectivity and the server edition;
  - repeated application;
  - live definitions match, and all 6 required indexes are ONLINE;
  - duplicate identities are rejected, including across labels;
  - version and draft isolation;
  - publication-scope and version uniqueness;
  - relationship identity is shown *not* to be enforced;
  - the traversal shape works;
  - each index serves its query (4 cases), and the composite index cannot serve a
    version-only lookup;
  - real app startup applies and verifies the schema.

  Every test cleans up its own random-ID data in `finally` and asserts that all other
  graph data is unchanged.
- **`tests/test_health.py`:** now runs the real lifespan (`with TestClient(app)`)
  instead of bypassing it.

## 25. Future Task 18 publication contract

```mermaid
sequenceDiagram
  participant API as API (PostgreSQL tx)
  participant OB as outbox_events
  participant R as outbox relay
  participant VK as Valkey (broker)
  participant W as Celery worker
  participant N as Neo4j
  API->>OB: version approved → publish request + outbox event (same COMMIT)
  R->>OB: read committed pending event
  R->>VK: enqueue (at-least-once)
  VK->>W: deliver (may be duplicated)
  W->>W: load committed version (nodes, edges) from PostgreSQL
  W->>N: MERGE KGVersion + KGNode/relationships for version_id (not yet CURRENT)
  W->>N: verify counts/ids against PostgreSQL
  W->>N: one tx: move CURRENT to the new version (only if newer)
  W->>API: record job outcome (jobs), mark event sent
  W->>N: later: DETACH DELETE superseded / failed versions (by version_id)
```

**Required guarantees.** Unique node IDs alone do not provide these:

| Concern | Required mechanism |
|---|---|
| Stable node and edge identity | MERGE on `(version_id, node_id)` and on `edge_id` between the two matched endpoints |
| Version isolation | A new node set per version (schema of this step) |
| Duplicate delivery | Idempotent: an already complete `KGVersion` is skipped; MERGE never duplicates nodes. MERGE is **not** exactly-once processing |
| Concurrent requests | Serialise per draft (lock on the `PublishedGraph` node or the job row); only one projection per version |
| Stale jobs | Activate only if `new.number > current.number` (compare inside the activation transaction) |
| Partial graphs never visible | Tutoring queries always start from `PublishedGraph-[:CURRENT]->`; a version is linked only after verification |
| Exactly one `CURRENT` | **Not enforced by any constraint.** The activation transaction must delete the old `CURRENT` and create the new one atomically |
| Failed projection recovery | Retry is safe (MERGE). Unlinked versions are found with `kg_version_draft_id` and deleted by `version_id` |
| Obsolete nodes and edges | Never edited in place: the whole superseded version is removed after activation |
| Property mapping | Section 15 |

## 26. Remaining architectural decisions

1. **SLO (and other) native properties:** which V2 `properties` keys become Neo4j
   properties per kind. This also unblocks an SLO code index (section 11).
2. **Endpoint rules:** source/target kinds per relationship are still a proposal. Neo4j
   enforces none.
3. **Retention:** how many superseded versions to keep in Neo4j (immediate deletion is
   assumed).
4. **Neo4j isolation for the PoC branch:** it shares `its-neo4j/neo4j`. It is harmless
   now, but before the PoC (or a second developer stack) writes graph data, give it its
   own container or volume.
5. **Production privileges:** Community cannot restrict schema changes by role; this
   needs Enterprise or Aura, or operational discipline (`NEO4J_SCHEMA_AUTO_APPLY=false`
   plus the CLI).

## 27. Files created or modified

| File | Change |
|---|---|
| `services/api/app/core/neo4j_schema.py` | **new**: schema specs, apply, verify, report |
| `services/api/neo4j_schema_cli.py` | **new**: manual CLI |
| `services/api/app/core/neo4j.py` | module-level driver replaced by `create_driver()` and `describe_target()` |
| `services/api/app/main.py` | per-lifespan driver, optional schema auto-apply in a worker thread, degraded-start policy, `neo4j_schema` readiness check with caching, `finally` cleanup |
| `services/api/app/core/config.py` | `neo4j_database`, `neo4j_schema_auto_apply`, `neo4j_schema_await_seconds` |
| `.env.example`, `README.md` | the new variables (and `APP_ENV` from Step 8) |
| `pyproject.toml` | `neo4j` pytest marker |
| `tests/conftest.py` | **new**: schema auto-apply forced off for every test |
| `tests/unit/__init__.py`, `tests/unit/test_neo4j_schema.py` | **new** |
| `tests/integration/__init__.py`, `tests/integration/test_neo4j_schema.py` | **new** |
| `tests/test_health.py` | runs the real lifespan |
| `docs/STEP_09_NEO4J_SCHEMA.md` | **new**: this document |

Not modified: PostgreSQL models and migrations, the seed, `poc/kg-draft-crud`,
`its_poc`. The local `.env` (untracked) gained `NEO4J_DATABASE=neo4j` and
`NEO4J_SCHEMA_AUTO_APPLY=true`.

## 28. Readiness for the next task

Task 9 is complete within the approved scope:

- the schema is defined, applied and verified on the real server: 3 constraints and 6
  required indexes, all ONLINE;
- it is idempotent;
- startup integration follows the degraded-start policy;
- the CLI is safe to repeat;
- unit and real-Neo4j tests pass with no skips;
- Neo4j is empty, as intended.

Task 18 can build publication on this schema following section 25. Before it starts,
decide which V2 properties become native Neo4j properties (section 26, item 1).
