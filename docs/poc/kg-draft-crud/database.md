# Database

> **Historical: describes the V1 PoC (before 2026-12-11).** The API now uses the V2GraphSave contract. See [`docs/KG_DRAFT_V2_IMPLEMENTATION.md`](../../KG_DRAFT_V2_IMPLEMENTATION.md). This page is kept as a record of the V1 design.

Database: `its_poc` (demo) and `its_poc_test` (integration tests), both inside the existing `its-postgres` container. The original `its` database is untouched (0 tables).
Migration: `migrations/versions/20261209_0001_kg_draft_poc.py` (revision `kg_draft_poc_0001`, with a downgrade). `migrations/env.py` refuses to run against any database other than `its_poc` or `its_poc_test`.

## Relationships

```
curricula 1──* slos
curricula 1──* curriculum_editors *──1 users 1──* api_tokens
curricula 1──* kg_drafts 1──* kg_versions 1──* kg_nodes *──1 slos
                   │              │   ▲          ▲  ▲
                   │              │   └ based_on │  │ (version_id, slo_id)
                   │              └──────* edges ┴──┘ from / to
                   └ current_version_id ─► kg_versions
audit_log    (actor_id → users; resource_id = draft id; version_id)
outbox_events (aggregate_id = draft id; payload jsonb; processed_at NULL = pending)
```

## Tables from the diagram

| Table | Purpose | Key constraints |
|---|---|---|
| `slos` | Student learning outcomes, the node catalogue | PK `id`; FK `curriculum_id` |
| `kg_versions` | One immutable snapshot of a draft | `UNIQUE (draft_id, number)`; `CHECK (number = 1) = (based_on_version_id IS NULL)`; status `draft` or `published`; composite FK `(draft_id, curriculum_id)` → `kg_drafts`, so a version can never belong to another curriculum; append-only trigger |
| `kg_nodes` | SLO placement (x, y) in a version | `UNIQUE (version_id, slo_id)`; FK `slo_id` → `slos`; append-only trigger |
| `edges` | Relationship between two nodes of a version | `CHECK type IN (prerequisite, related, part-of)`; `CHECK from <> to`; `UNIQUE (version_id, from, to, type)`; composite FKs `(version_id, from/to_slo_id)` → `kg_nodes`; append-only trigger |
| `audit_log` | Who did what, when, with which request id | append-only trigger |
| `outbox_events` | Events to publish after commit (transactional outbox) | partial index on unprocessed rows |

## Extra tables (not in the diagram) and why they exist

| Table | Why |
|---|---|
| `kg_drafts` | The diagram has versions but no stable handle for "the draft". The API needs one id that survives updates (`/kg/drafts/{id}`), a pointer to the current version (the optimistic-concurrency target), and a soft-delete flag that does not touch immutable versions. |
| `curricula` | `slos`, drafts and permissions all refer to a curriculum. A real table enforces this through FKs, instead of relying on free text. |
| `users` | Authors (`created_by`, `audit_log.actor_id`) need a stable referent. The role (`teacher`, `viewer`) lives here, server-side. |
| `api_tokens` | Dev authentication: stores the **SHA-256** of each demo token (never the token), with `revoked_at`. |
| `curriculum_editors` | The authorization fact "teacher X may edit curriculum Y", used by `policies.py`. |

All of these are PoC-local stand-ins for modules that will have their own design later (identity, curriculum).

## Versioning model

- A **draft** (`kg_drafts.id`) is the logical document. A **version** (`kg_versions.id`) is an immutable snapshot of its nodes and edges.
- **SaveDraft** inserts the draft plus v1 (`based_on_version_id = NULL`).
- **UpdateDraft** must send `base_version_id`, and the domain checks it equals the current version. The repository then inserts v(n+1) with `based_on_version_id = base` and runs:

  ```sql
  UPDATE kg_drafts SET current_version_id = :new, current_number = :n, updated_at = now(), updated_by = :actor
  WHERE id = :draft AND current_version_id = :base AND deleted_at IS NULL
  ```

  If this compare-and-swap affects 0 rows, or `UNIQUE (draft_id, number)` fires because two writers raced, the result is `VERSION_CONFLICT` (409) and the whole transaction rolls back.
- History is never rewritten. Triggers raise on `UPDATE` or `DELETE` of `kg_versions`, `kg_nodes`, `edges` and `audit_log`. An integration test confirms that a direct SQL `UPDATE` is refused.
- **DeleteDraft** sets `deleted_at` and `deleted_by` on `kg_drafts` only, with the same compare-and-swap guard. All versions stay readable via `/kg/versions/{id}`.
- `published` exists as a status, with rules attached: a published version is immutable, and a draft whose current version is published cannot be updated or deleted. No publish endpoint is exposed, though; the seed provides one published draft for testing.

## Seed data (`scripts/poc_seed.py`, idempotent)

- Curricula: `curriculum-math-06` (Mathematics, Grade 6) and `curriculum-sci-06`.
- SLOs: `SLO-MATH-001` to `SLO-MATH-004`, plus `SLO-SCI-001`. The science SLO is used to test "SLO from another curriculum".
- Users: `teacher-001` (edits maths), `teacher-002` (edits science only), `viewer-001` (read-only).
- A published maths draft `00000000-0000-4000-8000-00000000d001` (2 nodes, 1 edge).
- `--reset` empties `kg_drafts`, the versions, nodes, edges, `audit_log` and `outbox_events`, then re-seeds. It refuses to run outside `its_poc` and `its_poc_test`.

## Inspecting the data

```powershell
docker exec its-postgres psql -U its -d its_poc -c "SELECT number, id, based_on_version_id FROM kg_versions ORDER BY created_at"
docker exec its-postgres psql -U its -d its_poc -c "SELECT action, actor_id, resource_id, metadata FROM audit_log"
docker exec its-postgres psql -U its -d its_poc -c "SELECT event_type, aggregate_id, processed_at FROM outbox_events"
```
