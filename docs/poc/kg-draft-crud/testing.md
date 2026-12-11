# Testing

> **Historical: describes the V1 PoC (before 2026-12-11).** The API now uses the V2GraphSave contract. See [`docs/KG_DRAFT_V2_IMPLEMENTATION.md`](../../KG_DRAFT_V2_IMPLEMENTATION.md). This page is kept as a record of the V1 design.

| Suite | Location | Needs | Runs in CI |
|---|---|---|---|
| Domain unit tests | `tests/unit/test_kg_domain.py` | nothing | yes (default `pytest`) |
| API tests (FastAPI + real Postgres) | `tests/integration/test_kg_api.py` | `its_poc_test` | no (`-m integration`) |
| Persistence tests | `tests/integration/test_kg_persistence.py` | `its_poc_test` | no (`-m integration`) |
| Manual end-to-end | [`samples/`](samples/README.md) | backend and `its_poc` running | no |

`pyproject.toml` sets `addopts = "-m 'not integration'"`, so the existing CI job (`pytest`) still needs no database. The integration fixtures run `alembic upgrade head` on `its_poc_test`, refuse any other database name, and truncate and re-seed before each test.

## Commands

```powershell
uv run ruff check . ; uv run ruff format --check .
uv run pytest -q                      # unit + health
uv run pytest -m integration -q       # needs its_poc_test (POC_TEST_DATABASE_URL in .env.poc)

uv run python scripts/poc_seed.py --reset   # fresh demo data (run from the repo root so .env.poc is read)
```

## Results recorded on 2026-12-09

| Check | Result |
|---|---|
| `ruff check .` | All checks passed |
| `ruff format --check .` | 41 files already formatted |
| `pytest -q` | 19 passed, 25 deselected |
| `pytest -m integration -q` | 25 passed, 19 deselected |
| Sample requests against the live API (2026-12-10) | all expected results observed (see [samples/](samples/README.md)) |

Both pytest runs show one third-party warning: Starlette deprecates `httpx` in its `TestClient`. It is unrelated to the PoC.

## What the integration tests prove

- **API contract:** 201/200/204 bodies and headers; 401 (missing or invalid token); 403 for another teacher and for the viewer; 404; 409 for a stale base and for a published version; 422 for malformed JSON, client-supplied identity fields (`created_by`) and rule violations, all with the structured error format.
- **Persistence:**
  - graph, audit and outbox rows are written together;
  - history is immutable (a direct SQL `UPDATE` on `kg_versions` is rejected by the trigger);
  - soft delete keeps every version.
- **Atomicity (scenario 7):** a failure injected into `add_audit` or `add_outbox_event` during save, or into `add_outbox_event` during update, leaves **no** draft, version, node, edge, audit or outbox rows.
- **Concurrency:**
  - a stale writer is rejected by the database compare-and-swap;
  - four threads updating from the same base at once produce exactly one new version; the other three get `VersionConflict` (HTTP 409).
- **Journey:** on a failed request, the stages that were never reached are marked `not_executed`.

## End-to-end evidence

The sample requests were run against the live API and the rows checked with `psql`: 3 audit rows and 3 outbox rows for create, update and delete; nothing written by the 403, 409 or 422 requests; versions kept after the soft delete. [README.md](README.md#verified-scenarios) lists the scenarios.
