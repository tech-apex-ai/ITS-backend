# Architecture

> **Historical: describes the V1 PoC (before 2026-12-11).** The API now uses the V2GraphSave contract. See [`docs/KG_DRAFT_V2_IMPLEMENTATION.md`](../../KG_DRAFT_V2_IMPLEMENTATION.md). This page is kept as a record of the V1 design.

## Layers and where they live

```
HTTP client (Swagger UI, curl, Invoke-RestMethod) ─ JSON + Bearer token
   │
   ▼  HTTP (localhost, no TLS)
API Gateway      core/gateway.py         request id, rate limit, logging, trace capture
Interface        interface/auth.py       bearer token → Actor (from DB, never from the client)
                 interface/schemas.py    Pydantic contract, extra="forbid"
                 interface/policies.py   READ / EDIT decisions per curriculum
                 interface/router.py     HTTP ↔ workflow mapping, status codes
                 interface/errors.py     domain exception → {"error": {...}}
Workflows        domain_model/kg_draft/service.py     SaveDraft, GetDraft, ListDrafts,
                                                      UpdateDraft, DeleteDraft (+ versions)
Core rules       domain_model/kg_draft/entities.py    KGDraft, KGVersion, SLONode, Edge
                 domain_model/kg_draft/rules.py       graph validation, cycle detection
Ports            domain_model/kg_draft/ports.py       KGVersionRepository, AccessPolicy (Protocols)
Data access      persistence/repository.py            SqlAlchemyKGVersionRepository
                 persistence/models.py, mappers.py
PostgreSQL       its_poc: slos, kg_versions, kg_nodes, edges, audit_log, outbox_events (+ support tables)
```

The domain package imports neither FastAPI nor SQLAlchemy. Workflows depend on the `ports.py` Protocols. The SQLAlchemy repository and the policy class are injected in `router.py` (`Deps`).

## File-to-diagram map

| Diagram box | Files |
|---|---|
| KG editor page, `useKgDraft`, API client | Not built: the PoC is driven directly over HTTP (`docs/poc/kg-draft-crud/samples/`) |
| API Gateway | `services/api/app/core/gateway.py` |
| `router.py` | `services/api/app/interface/router.py` |
| `schemas.py` | `services/api/app/interface/schemas.py` |
| Auth + `policies.py` | `services/api/app/interface/auth.py`, `interface/policies.py` |
| `service.py` workflows | `services/api/app/domain_model/kg_draft/service.py` |
| `entities.py` core rules | `domain_model/kg_draft/entities.py`, `rules.py`, `value_objects.py`, `exceptions.py` |
| `repository.py` (`KGVersionRepository`, one transaction) | `services/api/app/persistence/repository.py`, `ports.py` |
| Postgres tables | `migrations/versions/20261209_0001_kg_draft_poc.py`, `persistence/models.py` |
| Request Journey (PoC only) | `core/tracing.py`, `interface/dev_trace.py` |

## Business workflow

1. A teacher chooses a curriculum (`GET /curricula`, `GET /curricula/{id}/slos`).
2. They describe a graph: SLOs placed at (x, y) as nodes, connected by `prerequisite`, `related` or `part-of` edges.
3. `POST /kg/drafts` creates the draft and its immutable version 1.
4. Later edits are sent with `PUT /kg/drafts/{id}`. Each update creates version *n+1* based on the version the teacher started from. Old versions are never overwritten.
5. If someone else saved in the meantime, the update is rejected (409). The teacher reloads and reapplies their change.
6. `DELETE /kg/drafts/{id}` hides the draft from lists. Its version history is kept for audit.
7. Every change is attributed (`created_by`, `audit_log.actor_id`) and announced through an outbox event for future consumers, such as a Neo4j projection.

## Technical workflow: `PUT /kg/drafts/{id}` (UpdateDraft)

| # | Stage | What happens | On failure |
|---|---|---|---|
| 1 | Gateway | Assign or accept `X-Request-ID`, apply the rate limit, start the trace | 429 `RATE_LIMITED` |
| 2 | Authentication | SHA-256 of the bearer token → `api_tokens` → `users` → `Actor` | 401 `AUTH_MISSING` / `AUTH_INVALID` |
| 3 | Schema validation | `KGDraftUpdateIn` (`extra="forbid"`, SLO id pattern, coordinates) | 422 `REQUEST_VALIDATION_FAILED` |
| 4 | Workflow | `UpdateDraft.execute` loads the draft (404 if missing or deleted) | 404 `DRAFT_NOT_FOUND` |
| 5 | Authorization | `policies.require(actor, EDIT, draft.curriculum_id)` | 403 `FORBIDDEN` |
| 6 | Domain rules | `ensure_base_version`, `ensure_editable`, `validate_graph` | 409 / 422 |
| 7 | Repository | Insert `kg_versions`, `kg_nodes` and `edges`; compare-and-swap `kg_drafts.current_version_id` | 409 `VERSION_CONFLICT` |
| 8 | Audit | Insert `audit_log` (`kg_draft.version_created`, with request id) | rollback, 500 |
| 9 | Outbox | Insert `outbox_events` (`KGDraftUpdated`, graph payload) | rollback, 500 |
| 10 | Transaction | `COMMIT` (or `ROLLBACK` on any exception) | — |
| 11 | Response | 201 + `KGDraftOut` + `Location` + `X-Request-ID` | — |

Authorization runs **after** loading the draft, because the curriculum to check is taken from the stored draft, not from the request body. As a result, a forbidden update still shows read-only repository operations in the journey, but no writes.

POST follows the same steps. It authorizes against `curriculum_id` in the body, creates the draft plus v1, and emits `KGDraftSaved`. DELETE runs a soft-delete compare-and-swap, then audit and `KGDraftDeleted`. GET and list are read-only, so their journeys mark domain rules, audit and outbox as "not needed".

## Transaction boundary

The workflow owns the unit of work (`service.py: _transaction`). Every write in one request runs in a single SQLAlchemy session and transaction:

```
BEGIN
  INSERT kg_versions / kg_nodes / edges          (graph)
  UPDATE kg_drafts SET current_version_id = :new
         WHERE id = :draft AND current_version_id = :base   -- 0 rows → VersionConflict
  INSERT audit_log
  INSERT outbox_events
COMMIT  -- or ROLLBACK on any exception: no partial graph, audit or event
```

The integration tests inject failures into `add_audit` and `add_outbox_event` and confirm that no rows remain.

## Request Journey instrumentation

- `core/tracing.py` keeps a `RequestTrace` in a `contextvar`. Each layer records its stage, with status `ok`, `failed`, `skipped`, `pending` or `not_executed`, plus a summary and safe details. The repository appends a readable list of the SQL operations it ran.
- The gateway stores the finished trace (last 200, in memory) before it sends the final response byte. This means a client can always fetch it immediately with `GET /dev/traces/{request_id}`.
- The trace never holds the token, the `Authorization` header value, passwords or connection strings. The router is mounted only when `POC_TRACE_ENABLED=true`, and the endpoint accepts loopback clients only.

## Authentication and authorization: limitations

- Tokens are static demo strings created by the seed script. The database stores only SHA-256 hashes. There is no expiry, rotation, revocation UI, refresh or scopes.
- Identity (user id and role) always comes from the server-side `users` row and is never trusted from the client.
- The policy is a simple role check plus curriculum membership (`curriculum_editors`), and it is not configurable.
- There is no CSRF protection. That is acceptable only because the bearer token is held in memory and sent explicitly; it is not a cookie.
- Plain HTTP on localhost. No TLS.

## Differences from the future permanent architecture

| Area | PoC | Permanent target (to be decided in later steps) |
|---|---|---|
| Identity | Dev bearer tokens in Postgres | Real IdP (OIDC/JWT), token validation at the gateway |
| Gateway | ASGI middleware in the API process | Dedicated gateway or ingress with TLS and a shared rate limit (e.g. Valkey) |
| Outbox | Rows written, never consumed | Relay/worker publishing events; Neo4j projection of published graphs |
| Tracing | Custom in-memory `RequestTrace`, dev-only endpoint | OpenTelemetry traces and structured logs |
| Publishing | Seeded only | A `PublishVersion` workflow with its own policy |
| Curricula and SLOs | Minimal local tables seeded by script | Owned by the curriculum module with its own lifecycle |
| Domain package | `kg_draft` only, shaped for this slice | Step 6's domain model, designed on `feature/domain-model` |
| Database | `its_poc`, one experimental migration | Migrations on `its` from the real roadmap |

Nothing in this PoC is meant to be merged as is. It provides evidence for decisions in Step 6 and later.
