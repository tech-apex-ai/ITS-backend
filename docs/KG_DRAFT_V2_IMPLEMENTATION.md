# KG Draft V2: the V2GraphSave contract in the ITS backend

**Branch:** `poc/kg-draft-crud` (experimental, uncommitted) · **Databases:** `its_poc`, `its_poc_test` · **Date:** 2026-12-11

The KG Draft CRUD slice now accepts and returns the frontend's **V2GraphSave** contract
([`docs/contracts/V2GraphSave.schema.json`](contracts/V2GraphSave.schema.json), JSON
Schema Draft 2020-12). The schema is the authority: no field was renamed, no required
field was added, and no enum was changed. The layered architecture of the V1 PoC is unchanged:

gateway → auth → schema → policy → workflow → domain rules → repository → one
PostgreSQL transaction.

Contents:

1. [Before and after](#1-before-and-after)
2. [Architecture](#2-architecture)
3. [Save flow and sequence diagram](#3-save-flow)
4. [Domain model](#4-domain-model)
5. [Database (ER diagram)](#5-database)
6. [Edit revision mechanism](#6-edit-revision-mechanism)
7. [Content vs layout](#7-content-vs-layout)
8. [Relationship rules: approved vs proposed](#8-relationship-rules-approved-vs-proposed)
9. [Contract handling details](#9-contract-handling-details)
10. [V1 → V2 data migration](#10-v1--v2-data-migration)
11. [API reference](#11-api-reference)
12. [API examples (real responses)](#api-examples-real-responses)
13. [Edge Gateway, Valkey, Celery, Neo4j](#13-edge-gateway-valkey-celery-neo4j)
14. [Tests and results](#14-tests-and-results)
15. [How to run (PowerShell)](#15-how-to-run-powershell)
16. [pgAdmin / psql queries](#16-pgadmin--psql-queries)
17. [Files changed](#17-files-changed)
18. [Limitations](#18-limitations)
19. [Decisions that need confirmation](#19-decisions-that-need-confirmation)

---

## 1. Before and after

| Aspect | V1 PoC | V2 (now) |
|---|---|---|
| Request body | `{curriculum_id, base_version_id, nodes:[{slo_id,x,y}], edges:[{from,to,type}]}` | `V2GraphSave`: `{schema_version, expected_edit_revision, title?, content:{nodes,edges}, layout:{positions,viewport}}` |
| Node kinds | SLO only (FK to `slos`) | 18 kinds (`NodeKind`), frontend UUIDs, `properties` and `source_refs` as arbitrary JSON |
| Edge kinds | `prerequisite`, `related`, `part-of` | 23 kinds (`RelationshipKind`), frontend UUIDs, `properties` and `source_refs` |
| Layout | x/y inside each node | Separate `layout`: `positions` keyed by node UUID, plus `viewport {x,y,zoom}` |
| Concurrency token | `base_version_id` (must equal the current version) | `edit_revision` integer on the draft: compare-and-swap, 409 with expected and current |
| New version created | On every update | Only when the **semantic content** changes. Layout- and title-only saves update the draft without a new version |
| Curriculum on create | In the body | Query parameter: `POST /kg/drafts?curriculum_id=…`. The contract has no such field (confirmed) |
| PUT response | 201 (a new version was always created) | **200** (a save may or may not create a version: see `changes`) |
| Storage | `kg_nodes(slo_id,x,y)`, `edges(from,to,type)` | `kg_graph_nodes`, `kg_graph_edges` (JSONB metadata), `kg_version_layouts`, `kg_drafts.layout` |
| Trace | Request and response bodies stored | **Summaries only** (counts, revisions, error codes). No graph payloads, `source_refs` or tokens |
| Body size | Unlimited | 5 MiB default (`MAX_REQUEST_BYTES`) → 413 `PAYLOAD_TOO_LARGE` |

The V1 tables (`kg_nodes`, `edges`) still exist. They hold the original V1 rows, untouched.

## 2. Architecture

```mermaid
flowchart LR
  C[HTTP client / Swagger] --> G[GatewayMiddleware<br/>request id, size limit,<br/>rate limit, access log, trace]
  G --> R[router.py<br/>V2GraphSave Pydantic model<br/>strict validators]
  R --> A[auth.py<br/>dev bearer token]
  R --> P[policies.py<br/>CurriculumAccessPolicy]
  R --> W[service.py workflows<br/>CreateDraft / SaveDraft / ...]
  W --> D[domain: entities.py, rules.py<br/>framework-free]
  W --> Repo[repository.py<br/>SqlAlchemyKGVersionRepository]
  Repo --> PG[(PostgreSQL its_poc)]
  W -. outbox row .-> PG
  N[(Neo4j)] -. not touched by drafts .- PG
```

| Layer | File(s) | Responsibility |
|---|---|---|
| Gateway | `core/gateway.py`, `core/tracing.py` | Request ID, body limit, rate limit, request summaries, Request Journey |
| Transport | `interface/schemas.py`, `interface/router.py`, `interface/examples.py` | The V2GraphSave model (the contract), separate response models, Swagger examples |
| Auth / policy | `interface/auth.py`, `interface/policies.py` | Unchanged from V1 |
| Application | `domain_model/kg_draft/service.py` | The 8 workflows, transaction boundary, trace stages |
| Domain | `entities.py`, `rules.py`, `value_objects.py`, `exceptions.py`, `ports.py` | Graph model, integrity and relationship rules, revision and change planning |
| Persistence | `persistence/models.py`, `mappers.py`, `repository.py` | Tables, JSON ↔ domain mapping, CAS update |
| Migration | `migrations/versions/20261211_0002_kg_draft_v2_graph.py` | Additive schema and V1 data migration |

The domain package imports neither FastAPI, Pydantic nor SQLAlchemy.

## 3. Save flow

`PUT /kg/drafts/{id}` (SaveDraft). `POST` (CreateDraft) is the same, except that it
starts from a new draft at revision 0 and needs the `curriculum_id` query parameter.

| # | Step | Where | On failure |
|---|---|---|---|
| 1 | Assign or propagate `X-Request-ID`; buffer the body up to 5 MiB | gateway | 413 `PAYLOAD_TOO_LARGE` |
| 2 | Rate limit (300/min per client, in memory) | gateway | 429 `RATE_LIMITED` |
| 3 | Authenticate the bearer token | auth | 401 |
| 4 | Validate the body against V2GraphSave (strict types, `additionalProperties:false`, enums, UUIDs, zoom > 0) | schemas | 422 `REQUEST_VALIDATION_FAILED` |
| 5 | Load the draft; it must exist and not be deleted | workflow | 404 `DRAFT_NOT_FOUND` |
| 6 | Authorize `edit` on the draft's curriculum | policy | 403 `FORBIDDEN` |
| 7 | Reject a V1 draft that was isolated during migration | domain | 409 `LEGACY_DRAFT_NOT_MIGRATED` |
| 8 | Structural integrity and approved relationship rules (`validate_graph`) | rules | 422 with the first violation's code, all of them in `details.violations` |
| 9 | Current version must be a draft (not published) | domain | 409 `PUBLISHED_VERSION_IMMUTABLE` |
| 10 | Pre-check `expected_edit_revision == draft.edit_revision` | domain | 409 `EDIT_REVISION_CONFLICT` |
| 11 | Change detection: content (semantic), layout, title → `SavePlan` | domain | — |
| 12 | One transaction: CAS `UPDATE kg_drafts … WHERE edit_revision = expected RETURNING`, then (if semantic) insert the version, nodes, edges and layout snapshot, then audit row, then outbox row | repository | 409 `EDIT_REVISION_CONFLICT` if the CAS loses; any error → ROLLBACK, nothing saved |
| 13 | Respond 200 with the full draft and `changes` | router | — |

```mermaid
sequenceDiagram
  autonumber
  participant FE as Client
  participant GW as Gateway
  participant API as Router + schema
  participant WF as SaveDraft
  participant DOM as Domain
  participant DB as PostgreSQL
  FE->>GW: PUT /kg/drafts/{id} (V2GraphSave)
  GW->>GW: request id, size ≤ 5 MiB, rate limit
  GW->>API: body
  API->>API: auth, V2GraphSave validation
  API->>WF: GraphSaveInput
  WF->>DB: SELECT draft + current snapshot
  WF->>WF: authorize edit
  WF->>DOM: validate_graph (integrity + approved rules)
  WF->>DOM: ensure_expected_revision, plan_save
  DOM-->>WF: SavePlan (content / presentation / none)
  WF->>DB: BEGIN
  WF->>DB: UPDATE kg_drafts SET edit_revision = n+1 … WHERE edit_revision = n RETURNING
  alt no row returned
    WF->>DB: ROLLBACK
    WF-->>FE: 409 EDIT_REVISION_CONFLICT {expected, current}
  else content changed
    WF->>DB: INSERT kg_versions, kg_graph_nodes, kg_graph_edges, kg_version_layouts
  end
  WF->>DB: INSERT audit_log, outbox_events
  WF->>DB: COMMIT
  WF-->>FE: 200 {draft…, changes}
```

## 4. Domain model

```mermaid
classDiagram
  class KGDraft {
    UUID id
    str curriculum_id
    str? title
    int schema_version
    int edit_revision
    GraphLayout? layout
    UUID? current_version_id
    int current_number
    str? legacy_migration
    plan_save(expected, content, layout, title) SavePlan
    ensure_expected_revision(n)
    ensure_v2_compatible()
  }
  class KGVersion {
    UUID id
    int number
    VersionStatus status
    UUID? based_on_version_id
    GraphContent content
    GraphLayout layout
    int? edit_revision
    ensure_editable()
  }
  class GraphContent { tuple~GraphNode~ nodes; tuple~GraphEdge~ edges; same_meaning_as() }
  class GraphNode { UUID id; NodeKind kind; JSON properties; JSON[] source_refs }
  class GraphEdge { UUID id; UUID source; UUID target; RelationshipKind kind; JSON properties; JSON[] source_refs }
  class GraphLayout { positions: UUID→NodePosition; Viewport viewport; same_as() }
  class SavePlan { expected/new edit_revision; content_changed; layout_changed; title_changed; KGVersion? new_version; change_kind }
  KGDraft "1" --> "*" KGVersion
  KGVersion --> GraphContent
  KGVersion --> GraphLayout
  GraphContent --> GraphNode
  GraphContent --> GraphEdge
  KGDraft ..> SavePlan
```

- `NodeKind` (18) and `RelationshipKind` (23) are central `StrEnum`s in `value_objects.py`.
  There are no per-kind classes or tables. A contract test asserts that they equal the schema's enums.
- `properties` and `source_refs` are kept as JSON, deep-frozen (read-only) in the domain.
- `GraphContent.same_meaning_as()` compares a canonical fingerprint keyed by node and edge
  id. Array order is ignored. JSON values are compared strictly (`1` ≠ `1.0`, `true` ≠ `1`).
- **Draft validity ≠ publication readiness.** `validate_graph` checks only what makes a
  draft storable and consistent. An empty or partial graph is a valid draft. Publication
  checks (completeness, approved ontology) are not part of this slice.

## 5. Database

```mermaid
erDiagram
  kg_drafts ||--o{ kg_versions : "draft_id"
  kg_drafts |o--o| kg_versions : "current_version_id"
  kg_versions ||--o{ kg_graph_nodes : "version_id"
  kg_versions ||--o{ kg_graph_edges : "version_id"
  kg_versions ||--o| kg_version_layouts : "version_id"
  kg_graph_nodes ||--o{ kg_graph_edges : "(version_id, source_node_id)"
  kg_graph_nodes ||--o{ kg_graph_edges : "(version_id, target_node_id)"
  kg_drafts ||--o{ kg_legacy_migration_issues : "draft_id"
  kg_drafts {
    uuid id PK
    text title "NULL or length >= 1"
    int schema_version
    int edit_revision "CHECK >= 0"
    jsonb layout "current layout (mutable)"
    varchar legacy_migration "NULL / migrated / unsupported"
  }
  kg_versions {
    uuid id PK
    int number
    varchar status
    uuid based_on_version_id
    int schema_version
    int edit_revision "revision that created it"
  }
  kg_graph_nodes {
    uuid version_id PK
    uuid node_id PK "frontend UUID"
    int ordinal "array order"
    varchar kind "CHECK in 18 kinds"
    jsonb properties "object"
    jsonb source_refs "array"
  }
  kg_graph_edges {
    uuid version_id PK
    uuid edge_id PK
    int ordinal
    uuid source_node_id
    uuid target_node_id
    varchar kind "CHECK in 23 kinds"
    jsonb properties
    jsonb source_refs
  }
  kg_version_layouts {
    uuid version_id PK
    jsonb positions
    jsonb viewport
  }
```

- **Hybrid storage.** Nodes and edges are rows, so the database can enforce identity,
  kinds and referential integrity. Open-ended metadata (`properties`, `source_refs`,
  layout) is JSONB.
- **Identity is scoped per snapshot:** PK `(version_id, node_id)`. The same frontend UUID
  appears in v1, v2, … without conflict, and two drafts may even reuse UUIDs.
- **An edge cannot reference another snapshot's node:** the composite FKs
  `(version_id, source_node_id)` → `kg_graph_nodes(version_id, node_id)` enforce it (tested).
- **Immutable history:** `kg_graph_nodes`, `kg_graph_edges` and `kg_version_layouts` have
  `BEFORE UPDATE OR DELETE` triggers (`kg_forbid_change()`), like `kg_versions` in V1.
- `ordinal` preserves the submitted array order, so a GET returns nodes and edges in the
  order they were saved.
- `kg_drafts.layout` is the **current** layout (mutable). `kg_version_layouts` is the
  layout captured with each semantic snapshot.

## 6. Edit revision mechanism

- A new draft is at revision **0**. `POST` must send `expected_edit_revision: 0` (anything
  else → 409). The first save makes it **1** and creates **v1**.
- **Every accepted save increments the revision by exactly 1**: semantic, layout-only,
  title-only, and also a save that changes nothing (see [§19](#19-decisions-that-need-confirmation)).
- The authoritative check is a **compare-and-swap in the same transaction** as everything else:

  ```sql
  UPDATE kg_drafts SET edit_revision = edit_revision + 1, … 
  WHERE id = :id AND edit_revision = :expected AND deleted_at IS NULL
  RETURNING edit_revision
  ```

  No row → re-read the stored revision → `409 EDIT_REVISION_CONFLICT`:

  ```json
  {"error": {"code": "EDIT_REVISION_CONFLICT",
    "message": "The draft was changed by another save. Reload it and re-apply your edits.",
    "details": {"draft_id": "…", "expected_edit_revision": 1, "current_edit_revision": 3,
                "reason": "expected revision is not current"}}}
  ```

- A failed save (validation, conflict, audit or outbox error) **does not** increment: the
  CAS update is rolled back with everything else (tested by monkeypatching audit and outbox to fail).
- **Simultaneous saves:** 5 threads send the same expected revision at the same moment
  (a `threading.Barrier`). Exactly one wins, four get 409 with `current_edit_revision =
  expected + 1`, and at most one version is created. This is tested for both semantic and layout-only saves.
- `DELETE` accepts an optional `?expected_edit_revision=`. When given, the delete
  is guarded the same way.
- Revisions live **only in PostgreSQL**. Valkey is not involved.

## 7. Content vs layout

| Save changes… | `edit_revision` | New `kg_versions` row | Outbox event | `changes` |
|---|---|---|---|---|
| nodes / edges / kinds / properties / source_refs | +1 | yes (v n+1, `based_on` v n) with its layout snapshot | `KGGraphVersionCreated` | `content_changed: true, version_created: true` |
| only positions / viewport | +1 | **no** (`kg_drafts.layout` updated) | `KGDraftPresentationChanged` | `layout_changed: true, version_created: false` |
| only title | +1 | no | `KGDraftPresentationChanged` | `title_changed: true` |
| nothing | +1 | no | none | all false, `outbox_event_id: null` |

**Full-snapshot PUT semantics** (the body replaces the whole draft state):

| Input | Behaviour |
|---|---|
| `title` omitted | The stored title is kept (`title_provided` is false). |
| `"title": null` | The title is cleared. |
| `"title": ""` | 422: the contract requires `minLength: 1`. |
| `"content": {}` | An empty graph. If the stored content was non-empty, this is a semantic change → new version with 0 nodes. Older versions keep their graph. |
| `"positions": {}` or omitted | No stored positions. The client decides where unplaced nodes go. |
| `viewport` | Required by the contract, always replaced. |

**Layout-reference integrity rule (`LAYOUT_REFERENCES_NODES`, enforced):** every key of
`layout.positions` must be the id of a node in the same request's `content.nodes`.
Otherwise 422 `LAYOUT_UNKNOWN_NODE`. The reverse is **not** required: a node without a
position is valid (partial layouts are normal while editing). Rationale: a dangling
position can only come from a client bug or a stale layout, and storing it would
reintroduce positions for nodes that were deleted.

## 8. Relationship rules: approved vs proposed

The relationship-rule registry (`RELATIONSHIP_RULES` in `rules.py`) has one
`RelationshipRule` per kind with these fields:
- source and target kinds;
- directed;
- max outgoing and incoming (cardinality);
- self-loops, duplicates and cycles policies;
- required properties;
- status;
- rationale.

**Only rules with `status = APPROVED` are enforced.**

| Kind | Status | Enforced |
|---|---|---|
| `PREREQUISITE_FOR` | **APPROVED** | Self-loops forbidden (`SELF_LOOP_NOT_ALLOWED`); cycles forbidden (`PREREQUISITE_CYCLE`, the path is in the message). This is the V1 "no circular prerequisites" rule, adapted. It applies to `PREREQUISITE_FOR` edges only: **there is no global DAG requirement**. |
| the other 22 kinds | UNSPECIFIED | Nothing beyond structural integrity |

**Proposed, not enforced:** `PROPOSED_ENDPOINT_KINDS` records the source and target node
kinds per relationship as implemented in the sibling `ITS_complete` backend
(`backend/app/services/kg_graph.py`, `EDGE_ENDPOINTS`). Example: `HAS_SLO` targets `SLO`,
and `COVERS` goes `SLO → ContentItem`. It is the strongest candidate, but it was not
written for this contract and has not been approved. To adopt an entry, copy it into
`RELATIONSHIP_RULES` with `status=APPROVED`. The engine already enforces endpoint kinds
(`RELATIONSHIP_SOURCE_KIND_NOT_ALLOWED` / `…TARGET…`), cardinality, duplicates and required
properties for approved rules. The unit tests exercise the engine with a synthetic approved registry.

**Always-enforced structural (backend-integrity) rules:**
- `NODE_ID_UNIQUE`, `EDGE_ID_UNIQUE`;
- `NODE_KIND_SUPPORTED`, `EDGE_KIND_SUPPORTED`;
- `EDGE_ENDPOINTS_EXIST`;
- `METADATA_IS_JSON` (finite numbers, JSON types);
- `LAYOUT_VALUES_VALID`;
- `LAYOUT_REFERENCES_NODES`.

Duplicate edges (same source, target and kind with different ids) are **allowed**: the
contract does not forbid them, and no rule has been approved.

## 9. Contract handling details

- **Defaults applied explicitly:**
  - `schema_version` defaults to 2;
  - `title` defaults to absent, which keeps the stored title;
  - `content.nodes` and `content.edges` default to `[]`;
  - `layout.positions` defaults to `{}`;
  - `properties` defaults to `{}`;
  - `source_refs` defaults to `[]`.

  Responses always include every field.
- **No silent coercion.** Each type has its own strict validator, because Pydantic's lax mode would coerce:
  - `"3"` is not an integer;
  - `true` is not a number;
  - `"1"` is not a zoom;
  - `3.0` *is* accepted as the integer 3, because JSON Schema treats it as an integer;
  - an integer coordinate stays an integer.
- **UUIDs** must be in the canonical 8-4-4-4-12 hex form (any case). They are returned lowercase.
- **Known intentional divergences from a plain JSON Schema validator** (each is a stricter check):
  1. Two position keys that are case variants of one UUID are rejected. Accepting them would silently drop one.
  2. Odd UUID spellings that `jsonschema`'s format checker lets through are rejected.
- JSONB does not preserve object **key order** inside `properties`. Values and array order are preserved.
- **Contract tests** validate 24 valid and 47 invalid payloads with both `jsonschema`
  (Draft 2020-12, format assertions on) and the Pydantic model, and require the same verdict.
  They also compare the OpenAPI document's enums, required fields and `additionalProperties` with the schema file.

## 10. V1 → V2 data migration

Migration `kg_draft_v2_0002` is **additive**. It drops no table and deletes no row.

| V1 | V2 |
|---|---|
| node `{slo_id, x, y}` | node of kind `SLO`, `properties: {"slo_id": "<id>"}`, `source_refs: []`, id = `uuid5(ns, "{draft}:node:{slo_id}")`. It is deterministic, so the same SLO keeps the same id in every version |
| x, y | `positions[node_id]` in `kg_version_layouts` (and `kg_drafts.layout` for the current version) |
| — (no viewport) | `{"x": 0, "y": 0, "zoom": 1}` (neutral, presentation only) |
| edge `prerequisite` from → to | `PREREQUISITE_FOR` source = from, target = to, id = `uuid5(ns, "{draft}:edge:{from}:{to}:prerequisite")` |
| edge `related`, `part-of` | **not mapped**: see below |
| number of versions | `edit_revision` (one accepted save per V1 version) |
| — (no title) | `title = NULL` (nothing invented) |

**Isolation strategy for unsupported records:**
- A draft with a `related` or `part-of` edge in **any** version is not migrated at all,
  because a partial migration would silently drop relationships.
- It gets `legacy_migration = 'unsupported'`, and each unmappable edge is recorded in
  `kg_legacy_migration_issues` (draft, version, legacy edge id, type, reason).
- Its V1 rows stay intact. The API returns `409 LEGACY_DRAFT_NOT_MIGRATED` for GET, PUT, its version list and its versions
  (after authorization, so unauthorized callers learn nothing). The list endpoint still shows it with
  `legacy_migration: "unsupported"`.
- To resolve: decide a mapping (or decide to drop those edges), write a follow-up
  migration that reads `kg_legacy_migration_issues`, and migrate those drafts.

**Result on `its_poc` (2026-12-11, after a `pg_dump` backup):**

| Draft | Result |
|---|---|
| `00000000-…-d001` (seeded, published) | migrated |
| `d73a53e2…`, `9e8f69de…`, `4835f818…`, `fd43bd97…` | migrated |
| `bf261183…` (v2 has a `related` edge) | isolated, 1 issue row |
| `f3e4996b…` (deleted; v2 has a `related` edge) | isolated, 1 issue row |

The V1 tables were unchanged after the migration: 34 `kg_nodes` rows and 35 `edges` rows.

Backups (git-ignored): `backups/its_poc_before_v2_20261211.sql` and
`backups/its_poc_before_v2_upgrade_20261211.sql`.

`downgrade()` removes the V2 structures. **Warning:** drafts created through the V2 API
would lose their graph content. It is used only by the migration test on `its_poc_test`.

## 11. API reference

| Method and path | Success | Errors |
|---|---|---|
| `POST /kg/drafts?curriculum_id=…` | **201** `KGDraftSaveOut`, `Location` | 401, 403, 404 curriculum, 409 revision ≠ 0, 413, 422 |
| `GET /kg/drafts?curriculum_id=…` | 200 `[DraftSummaryOut]` | 401 |
| `GET /kg/drafts/{id}` | 200 `KGDraftOut` | 401, 403, 404, 409 legacy |
| `PUT /kg/drafts/{id}` | **200** `KGDraftSaveOut` | 401, 403, 404, 409 revision / published / legacy, 413, 422 |
| `DELETE /kg/drafts/{id}[?expected_edit_revision=n]` | 204 | 401, 403, 404, 409 |
| `GET /kg/drafts/{id}/versions` | 200 `[VersionSummaryOut]` (newest first) | 401, 403, 404, 409 legacy |
| `GET /kg/versions/{version_id}` | 200 `KGVersionOut` | 401, 403, 404, 409 legacy |

- `KGDraftOut` fields: `id`, `curriculum_id`, `title`, `schema_version`, `edit_revision`, `version_id`,
  `version_number`, `status`, `based_on_version_id`, `content`, `layout`, `created_by`, `created_at`,
  `updated_by`, `updated_at`. Its `content` and `layout` are directly re-submittable in the next PUT.
- `KGDraftSaveOut` is `KGDraftOut` plus `changes`: `previous_edit_revision`, `content_changed`,
  `layout_changed`, `title_changed`, `version_created`, `outbox_event_id`.
- Swagger (`/docs`) shows the request schema generated from the same model, and the
  examples drop-down offers create, semantic update, layout-only, invalid edge and cycle.

## API examples (real responses)

These were captured from the running server (`http://127.0.0.1:8000`, database `its_poc`) on
2026-12-11. The bodies are the files in `docs/poc/kg-draft-crud/samples/`. Content arrays are abbreviated as counts.

| # | Scenario | Request | Status | Key response fields |
|---|---|---|---|---|
| 1 | Create | `POST /kg/drafts?curriculum_id=curriculum-math-06` + `01-create.json` | **201** | `edit_revision 1`, `version_number 1`, 6 nodes, 7 edges, viewport `{-40, 25, 0.8}`, `changes.version_created true`, `Location: /kg/drafts/7d41e5ca-…` |
| 2 | Read | `GET /kg/drafts/{id}` | **200** | Identical content and layout, nested `properties` and `source_refs` preserved |
| 3 | Semantic update | `PUT` + `02-semantic-update.json` (expected 1) | **200** | `edit_revision 2`, `version_number 2`, `based_on_version_id` = v1, 7 nodes, 8 edges, `content_changed true` |
| 4 | Layout-only | `PUT` + `03-layout-only.json` (expected 2) | **200** | `edit_revision 3`, **`version_number 2`** (same `version_id`), viewport `{10, -30, 1.25}`, `content_changed false`, `layout_changed true`, `version_created false` |
| 5 | Stale save | `PUT` + `04-stale-revision.json` (expected 1) | **409** | `EDIT_REVISION_CONFLICT`, `expected_edit_revision 1`, `current_edit_revision 3` |
| 6 | Invalid edge | `PUT` + `05-invalid-edge.json` | **422** | `EDGE_TARGET_NOT_FOUND`: "Edge e0000000-…-0000000000ff target a0000000-…-0000000000ff is not a node of this graph." |
| 7 | Prerequisite cycle | `PUT` + `06-prerequisite-cycle.json` | **422** | `PREREQUISITE_CYCLE`: "…form a cycle: …0004 -> …0005 -> …0007 -> …0004." |
| 8 | History | `GET /kg/drafts/{id}/versions`, `GET /kg/versions/{v1}` | **200** | v2 (`edit_revision 2`, current), v1 (`edit_revision 1`). v1 still has 6 nodes and the original viewport |
| 9 | Delete | `DELETE …?expected_edit_revision=1`, then `=3`, then GET | **409**, **204**, **404** | The version snapshots remain readable (200) |
| — | Isolated V1 draft | `GET /kg/drafts/bf261183-986c-40f6-9c63-a97e98ce02bf` | **409** | `LEGACY_DRAFT_NOT_MIGRATED` |

The samples `07-layout-unknown-node.json` and `08-extra-field.json` were also sent live:
422 `LAYOUT_UNKNOWN_NODE` and 422 `REQUEST_VALIDATION_FAILED`.

**Request Journey of scenario 4** (`GET /dev/traces/demo-4-layout`, abridged):

```text
request_summary  {"bytes": 3167, "fields": ["content","expected_edit_revision","layout","schema_version"],
                  "schema_version": 2, "expected_edit_revision": 2, "node_count": 7, "edge_count": 8, "position_count": 7}
gateway           ok   request accepted (max_request_bytes 5242880, request_bytes 3167)
authentication    ok   authenticated as teacher-001
schema_validation ok   V2GraphSave (Draft 2020-12 contract) valid
authorization     ok   teacher-001 may edit curriculum-math-06
workflow          ok   SaveDraft  draft_id 7d41e5ca-…, title "omitted", persisted_edit_revision 3
domain_rules      ok   all 17 rules passed
concurrency       ok   atomic compare-and-swap: revision 2 -> 3
change_detection  ok   layout/title only: no new semantic version (content_changed false, layout_changed true)
transaction       ok   COMMIT
audit             ok   kg_draft.saved
outbox            ok   KGDraftPresentationChanged  event_id a9d40c41-…  delivered false
response          ok   HTTP 200
```

The trace of scenario 5 shows `concurrency failed: stale: expected 1, stored 3`, and change
detection, transaction, audit and outbox as `not_executed`. Neither trace contains node ids, properties,
`source_refs` or the token (asserted by `test_request_journey_for_layout_only_save`).

## 13. Edge Gateway, Valkey, Celery, Neo4j

| Component | Status in this slice |
|---|---|
| **Edge Gateway** | In-process ASGI middleware (`core/gateway.py`). It handles the request ID (`X-Request-ID`, 8 to 64 safe characters, otherwise generated), the body limit (5 MiB, 413), the rate limit (300/min per client, in memory, 429), an access log (method, path, status, time, byte count: never bodies or tokens), and the Request Journey with **summaries only**. There is no TLS and no separate process. |
| **Valkey** | Used **only** by `/readyz` (a ping). It is not used for caching drafts, revisions or locks. A draft and its revision exist only in PostgreSQL, as required. A future cache could hold read-only `GET` responses keyed by `(draft_id, edit_revision)`. It is not implemented. |
| **Celery** | **Not implemented.** Nothing consumes `outbox_events`, and `processed_at` stays NULL. The intended next step is an outbox dispatcher: it polls `outbox_events WHERE processed_at IS NULL ORDER BY created_at` with `FOR UPDATE SKIP LOCKED`, publishes each event, and sets `processed_at`. Its consumers would include an analysis task with the contract `analyse_kg_version(version_id)`, which reads the committed snapshot by id (never a request payload). Event payloads already reference committed snapshots: `draft_id`, `version_id`, `version_number`, `edit_revision`, counts. |
| **Neo4j** | Untouched. Used only by `/readyz`. Draft edits are **not** written to Neo4j. Its intended role is the published-graph read model, fed from `KGGraphVersionCreated` (or a future `KGVersionPublished`) events by the dispatcher, never from every draft edit. |

Outbox events:
- `KGDraftCreated`;
- `KGGraphVersionCreated` (semantic change);
- `KGDraftPresentationChanged` (layout or title);
- `KGDraftDeleted`.

No event is written for a no-op save.

## 14. Tests and results

Run on 2026-12-11 (Windows, Python 3.12):

| Command | Result |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 52 files already formatted |
| `uv run pytest -q` (unit + contract, no database) | **118 passed** |
| `uv run pytest -m integration -q` (`its_poc_test`) | **46 passed** |

The only warning comes from a third-party library: Starlette deprecates `httpx` in its `TestClient`.

| Suite | File | Covers |
|---|---|---|
| Contract | `tests/unit/test_v2_contract.py` | 24 valid and 47 invalid payloads, each checked by `jsonschema` and Pydantic; defaults; null vs omitted title; no coercion; case-variant keys; OpenAPI vs schema |
| Domain | `tests/unit/test_kg_domain.py` | Enum = contract; integrity rules; layout rule; registry engine (approved vs unspecified, synthetic rules); cycles only for `PREREQUISITE_FOR`; revisions; change detection (order-insensitive, value-strict); title semantics; published and legacy guards; immutability |
| API | `tests/integration/test_kg_api.py` | Create, read and round-trip (re-submit the GET response); empty and partial drafts; UUID canonicalisation; query param required; 404 curriculum; revision ≠ 0; list; semantic, layout-only, title-null and no-op saves; full-snapshot empty content; stale 409; invalid edge, cycle, duplicate id; contract 422s; published 409; 401 and 403 matrix; delete with and without a stale revision; Request Journey (content-free); 413 |
| Persistence | `tests/integration/test_kg_persistence.py` | JSONB round-trip; cross-snapshot edge blocked by the FK; append-only triggers; rollback when audit or outbox fails (revision unchanged, layout unchanged); one increment per save; **5-thread simultaneous saves** (semantic and layout-only); outbox payload references an existing version |
| Migration | `tests/integration/test_kg_migration.py` | Real downgrade to `kg_draft_poc_0001`, V1 inserts, upgrade. Checks deterministic ids across versions, `PREREQUISITE_FOR` direction, layouts, `edit_revision` = number of versions, and that the migrated draft works via the API. The unsupported draft is isolated, with issue rows; its V1 rows are intact and the API returns 409 |

## 15. How to run (PowerShell)

```powershell
# from the repository root; .env.poc must point at its_poc / its_poc_test
uv sync
uv run alembic upgrade head                      # applies kg_draft_v2_0002 (refuses non-PoC databases)
uv run uvicorn app.main:app --app-dir services/api --host 127.0.0.1 --port 8000
# Swagger: http://127.0.0.1:8000/docs   (Authorize: dev-token-teacher-001)

# tests
uv run ruff check . ; uv run ruff format --check .
uv run pytest -q                                 # unit + contract
uv run pytest -m integration -q                  # needs its_poc_test; also runs the migration test
```

A step-by-step walkthrough of the 8 sample requests with `curl.exe` is in
[`docs/poc/kg-draft-crud/samples/README.md`](poc/kg-draft-crud/samples/README.md).

## 16. pgAdmin / psql queries

```sql
-- Drafts with revision, current version and migration status
SELECT d.id, d.title, d.edit_revision, d.current_number, d.legacy_migration,
       d.deleted_at IS NOT NULL AS deleted, d.updated_at
FROM kg_drafts d ORDER BY d.updated_at DESC;

-- Version history of one draft (node/edge counts per snapshot)
SELECT v.number, v.id, v.status, v.edit_revision, v.based_on_version_id,
       (SELECT count(*) FROM kg_graph_nodes n WHERE n.version_id = v.id) AS nodes,
       (SELECT count(*) FROM kg_graph_edges e WHERE e.version_id = v.id) AS edges
FROM kg_versions v WHERE v.draft_id = :draft_id ORDER BY v.number;

-- The graph of one snapshot, in saved order
SELECT ordinal, node_id, kind, properties, source_refs
FROM kg_graph_nodes WHERE version_id = :version_id ORDER BY ordinal;
SELECT ordinal, edge_id, kind, source_node_id, target_node_id, properties
FROM kg_graph_edges WHERE version_id = :version_id ORDER BY ordinal;

-- Current layout vs the layout captured with the current version
SELECT d.layout AS current_layout, l.positions, l.viewport AS snapshot_viewport
FROM kg_drafts d LEFT JOIN kg_version_layouts l ON l.version_id = d.current_version_id
WHERE d.id = :draft_id;

-- Outbox and audit for one draft
SELECT created_at, event_type, payload, processed_at
FROM outbox_events WHERE aggregate_id = :draft_id ORDER BY created_at;
SELECT timestamp, action, actor_id, version_id, metadata
FROM audit_log WHERE resource_id = :draft_id ORDER BY timestamp;

-- Isolated V1 drafts and why
SELECT draft_id, version_id, legacy_edge_id, legacy_type, reason
FROM kg_legacy_migration_issues ORDER BY draft_id;
```

In pgAdmin, replace `:draft_id` and `:version_id` with quoted UUID literals.

## 17. Files changed

New:
- `docs/contracts/V2GraphSave.schema.json`: the contract, as provided
- `migrations/versions/20261211_0002_kg_draft_v2_graph.py`
- `services/api/app/interface/examples.py`
- `tests/unit/test_v2_contract.py`
- `tests/integration/test_kg_migration.py`
- `docs/KG_DRAFT_V2_IMPLEMENTATION.md`

Rewritten for V2:
- Domain: `domain_model/kg_draft/{value_objects,entities,rules,exceptions,ports,service}.py`
- Interface and core: `interface/{schemas,router}.py`, `core/gateway.py`
- Persistence: `persistence/{models,mappers,repository,seed}.py`
- Tests: `tests/unit/test_kg_domain.py`, `tests/integration/{conftest,test_kg_api,test_kg_persistence}.py`
- Docs: `docs/poc/kg-draft-crud/samples/*`

Edited:
- `core/tracing.py`: summaries, plus the `concurrency` and `change_detection` stages
- `core/config.py`: `max_request_bytes`
- `interface/dev_trace.py`: docstring
- `scripts/poc_seed.py`: reset covers the new tables
- `docs/poc/kg-draft-crud/README.md`; the V1 pages were marked historical
- `.gitignore`: `backups/`
- `pyproject.toml` and `uv.lock`: dev dependency `jsonschema`

Not touched: auth, policies, the catalog endpoints, Neo4j, Valkey, Docker, and every module outside the KG slice.

## 18. Limitations

- Dev bearer tokens only, with no TLS. The rate limit and the traces are in memory, per process.
- No outbox dispatcher, Celery worker or Neo4j projection (see §13).
- Only `PREREQUISITE_FOR` rules are enforced. The ontology (endpoint kinds, cardinalities)
  awaits approval (§8 and §19).
- Publishing is not exposed through the API. The only published version is the seeded one.
- JSONB does not keep the key order of `properties` objects.
- Cycle detection runs in memory on each save. It is linear in the number of edges, which is fine for editor-sized graphs.
- Two V1 drafts in `its_poc` are isolated until a mapping for `related` is decided.

## 19. Decisions that need confirmation

| # | Decision | Current behaviour | Alternative |
|---|---|---|---|
| 1 | Approve the relationship endpoint-kind table | `PROPOSED_ENDPOINT_KINDS` (from ITS_complete) is recorded but not enforced | Approve as is or edit it, then set `status=APPROVED` |
| 2 | Self-loop and duplicate policies for kinds other than `PREREQUISITE_FOR` | Allowed (unspecified) | Forbid per kind |
| 3 | Cardinality and required properties (for example, one `PRIMARY_TOPIC` per SLO) | None enforced | Add per kind once approved |
| 4 | Curriculum on create | `POST /kg/drafts?curriculum_id=` (confirmed during this work) | — |
| 5 | PUT status code | 200 (a save may not create a version) | 201 only when `version_created` |
| 6 | A no-change save | Increments `edit_revision` and writes an audit row, no event | Return 200 without incrementing |
| 7 | Layout-reference rule | Positions must reference existing nodes (422 otherwise); nodes may lack positions | Silently drop unknown positions (rejected: it discards client data) |
| 8 | Layout snapshot per version | Captured at semantic saves only; later layout-only edits update `kg_drafts.layout` | Snapshot layouts too (layout history) |
| 9 | Legacy `related` / `part-of` | Drafts isolated, nothing mapped | Map to a V2 kind (which one?), or drop those edges with approval |
| 10 | Property name for migrated SLOs | `properties.slo_id` | Another key the frontend expects (for example `code`) |
| 11 | Default viewport for migrated drafts | `{x: 0, y: 0, zoom: 1}` | Computed to fit the nodes |
| 12 | `DELETE` revision guard | Optional `?expected_edit_revision=` | Make it mandatory |
