# PoC: KG Draft CRUD, a backend vertical slice

**Branch:** `poc/kg-draft-crud` (experimental, not merged)
**Status:** backend-only. Since 2026-12-11 the API speaks the frontend's **V2GraphSave** contract. The full description is in [`docs/KG_DRAFT_V2_IMPLEMENTATION.md`](../../KG_DRAFT_V2_IMPLEMENTATION.md). You test it by sending JSON straight to the API (see [samples/](samples/README.md)).

This proof of concept takes one use case, saving and managing a knowledge-graph (KG) draft, through every backend layer of the target architecture:

API gateway → auth → schemas → policies → workflows → domain rules → repository → one PostgreSQL transaction → response.

Each request is instrumented, and its journey can be read back from `/dev/traces/{request_id}`.

It is a learning and validation exercise, **not** the start of Step 6 of the roadmap. Step 6 resumes separately on `feature/domain-model`.

| Document | Contents |
|---|---|
| [KG_DRAFT_V2_IMPLEMENTATION.md](../../KG_DRAFT_V2_IMPLEMENTATION.md) | **Current.** V2 contract, architecture, edit revisions, content vs layout, relationship rules, migration, API examples, tests, open decisions |
| [samples/](samples/README.md) | **Current.** Ready-to-send V2 JSON requests with their expected results, plus Swagger and PowerShell instructions |
| [architecture.md](architecture.md) | *Historical (V1).* Layers, workflow, transaction boundaries, auth limits. The layering still applies; the payload and versioning details do not |
| [domain-rules.md](domain-rules.md) | *Historical (V1).* Rules of the SLO-only graph |
| [api.md](api.md) | *Historical (V1).* The V1 request format, which is no longer accepted |
| [database.md](database.md) | *Historical (V1).* The V1 tables. They still exist and hold legacy rows |
| [testing.md](testing.md) | *Historical (V1).* The V1 test results |

## What was built

- **Endpoints:** `POST`, `GET` (one), `GET` (list, `?curriculum_id=`), `PUT` and `DELETE` on `/kg/drafts`. Version history is available via `GET /kg/drafts/{id}/versions` and `GET /kg/versions/{version_id}`.
- **Contract:** the V2GraphSave JSON Schema: 18 node kinds, 23 relationship kinds, frontend UUIDs, JSON `properties` / `source_refs`, and a layout separate from content.
- **Versioning:** a draft has a stable id, an `edit_revision` concurrency token (a stale save gets 409 with the expected and current revision), and a chain of **immutable** semantic versions (v1, v2, …) linked by `based_on_version_id`. A layout- or title-only save does not create a version.
- **Domain rules:** validated in framework-free Python (`entities.py`, `rules.py`). These are structural integrity rules plus a relationship-rule registry, in which only the approved `PREREQUISITE_FOR` cycle and self-loop rules are enforced.
- **One transaction per write:** the graph rows, the `audit_log` row and the `outbox_events` row are committed together or not at all.
- **Dev authentication:** bearer tokens issued to three demo identities and checked by the server.
- **Request journey trace:** per-request stage statuses, rule results and SQL operations, served by a dev-only endpoint.

## Quick start (local only)

Prerequisites: the Docker stack from Step 4 is running (`docker compose up -d`), plus `uv`.

```powershell
# 1. One-time: create the isolated PoC databases inside the existing its-postgres container
docker exec its-postgres psql -U its -d postgres -c "CREATE DATABASE its_poc"
docker exec its-postgres psql -U its -d postgres -c "CREATE DATABASE its_poc_test"

# 2. One-time: copy the env template and fill in the local dev password (the file is git-ignored)
Copy-Item .env.poc.example .env.poc

# 3. Migrate and seed its_poc (env.py refuses any database other than its_poc / its_poc_test)
uv run alembic upgrade head
uv run python scripts/poc_seed.py            # add --reset to wipe drafts and keep the seed

# 4. Run the API (Ctrl+C to stop)
uv run uvicorn app.main:app --app-dir services/api --host 127.0.0.1 --port 8000
```

Then open <http://127.0.0.1:8000/docs> (Swagger), or send the files in [samples/](samples/README.md).

### Demo identities

| Identity | Token | Can do |
|---|---|---|
| `teacher-001` | `dev-token-teacher-001` | Read and edit `curriculum-math-06` |
| `teacher-002` | `dev-token-teacher-002` | Read maths (edits get 403); edit `curriculum-sci-06` |
| `viewer-001` | `dev-token-viewer-001` | Read only |
| none / wrong | — | Nothing (401) |

Send the token as `Authorization: Bearer <token>`. These tokens are **demo-only** values from `scripts/poc_seed.py`. The database stores only their SHA-256 hashes.

Seeded SLOs: `SLO-MATH-001` to `SLO-MATH-004` (maths) and `SLO-SCI-001` (science). The V2 graph does not reference them by foreign key: SLO nodes are generic nodes of kind `SLO`.

## Verified scenarios

See [KG_DRAFT_V2_IMPLEMENTATION.md § API examples](../../KG_DRAFT_V2_IMPLEMENTATION.md#api-examples-real-responses) for the V2 scenarios that were run against the live API on 2026-12-11. The integration tests cover the same behaviour.

## Safety notes

- Everything lives in `its_poc` and `its_poc_test`, inside the existing container. `migrations/env.py` and `scripts/poc_seed.py` refuse any other database name.
- `.env.poc` holds local URLs and is git-ignored. `.env.poc.example` is the committable template, with no secrets.
- No Docker volume was deleted. Neo4j and Valkey were not used or modified.
- Traces (`/dev/traces`) are enabled only when `POC_TRACE_ENABLED=true` and are served only to loopback clients. They never contain the `Authorization` header or the token, only "present" or "absent".

## Returning to the roadmap

All PoC work is uncommitted on `poc/kg-draft-crud`. Before you switch back to `feature/domain-model`, either commit it on this branch yourself or stash it, including untracked files:

```powershell
git stash push --include-untracked -m "poc/kg-draft-crud"
git switch feature/domain-model
```

`.env.poc`, `.venv` and the PoC databases are ignored or external, so they stay as they are. They do not affect `feature/domain-model`, which still uses `DATABASE_URL` → `its`.

## Known limitations

- Dev bearer tokens, with no OIDC/JWT, expiry or rotation. Plain HTTP on localhost, with no TLS.
- The gateway is in-process middleware. Its rate limit is held in memory per process.
- Outbox events are written but nothing consumes them (`processed_at` stays NULL). There is no projection to Neo4j and no Celery worker.
- Traces are kept in memory (the last 200) and are lost on restart.
- Publishing a version is not exposed through the API. The only published version is the seeded one, which is used to test immutability.
