# ITS-backend

[![CI](https://github.com/tech-apex-ai/ITS-backend/actions/workflows/ci.yml/badge.svg)](https://github.com/tech-apex-ai/ITS-backend/actions/workflows/ci.yml)

Backend for the Intelligent Tutoring System (ITS): a FastAPI application with
PostgreSQL, Neo4j and Valkey as its data stores.

## Local database infrastructure

FastAPI runs directly on Windows. Only the three databases run in Docker,
defined in [`docker-compose.yml`](docker-compose.yml).

| Service    | Image               | Responsibility                                                     | Host ports                     | Volume        |
|------------|---------------------|--------------------------------------------------------------------|--------------------------------|---------------|
| PostgreSQL | `postgres:16`       | Relational data, structured entities, transactions, domain persistence | `5432`                         | `pg_data`     |
| Neo4j      | `neo4j:5-community` | Knowledge graph: concepts, prerequisites, graph traversal          | `7474` (Browser), `7687` (Bolt) | `neo4j_data`  |
| Valkey     | `valkey/valkey:8`   | Caching, temporary state, future background-task infrastructure    | `6379`                         | `valkey_data` |

All ports are bound to `127.0.0.1` only, so the databases are not reachable
from other machines on your network.

### Prerequisites

- Docker Desktop (WSL 2 backend) running
- [uv](https://docs.astral.sh/uv/) and Python 3.12 (`uv sync` installs dependencies)

### Environment variables

The root `.env` is shared by Docker Compose (to create the databases) and by
the application (via Pydantic Settings in `services/api/app/core/config.py`).
Create it from the template:

```powershell
Copy-Item .env.example .env
```

| Variable            | Used by          | Purpose                                                  |
|---------------------|------------------|----------------------------------------------------------|
| `POSTGRES_USER`     | Compose          | PostgreSQL superuser created on first start              |
| `POSTGRES_PASSWORD` | Compose          | Its password                                             |
| `POSTGRES_DB`       | Compose          | Database created on first start                          |
| `DATABASE_URL`      | App, Alembic     | SQLAlchemy URL; must match the three values above        |
| `NEO4J_USER`        | Compose, App     | Must be `neo4j` for the official image                   |
| `NEO4J_PASSWORD`    | Compose, App     | Neo4j password (8+ characters)                           |
| `NEO4J_URI`         | App              | Bolt URI, `bolt://localhost:7687`                         |
| `NEO4J_DATABASE`    | App, CLI         | Neo4j database used by every session (`neo4j`)           |
| `NEO4J_SCHEMA_AUTO_APPLY` | App        | `true` locally: create/verify the Neo4j schema at startup; `false` in production (use `services/api/neo4j_schema_cli.py`) |
| `APP_ENV`           | App, seed        | `development`, `test`, `staging` or `production`; the seed script runs only in development/test |
| `VALKEY_URL`        | App              | `redis://localhost:6379/0` (Valkey speaks the Redis protocol) |

Database credentials are applied only when a volume is **first** initialised.
Changing a password in `.env` later does not change it inside an existing
database; change it in the database itself or recreate that volume.

### Everyday commands

```powershell
docker compose up -d      # start all three databases in the background
docker compose ps         # status and health (wait for "healthy")
docker compose logs -f neo4j   # follow one service's logs
docker compose stop       # stop containers, keep them and their data
docker compose down       # remove containers and network, keep data volumes
```

> **Warning:** `docker compose down -v` also deletes the named volumes
> (`pg_data`, `neo4j_data`, `valkey_data`) and **all data stored in them**.
> Only use it when you deliberately want to wipe the local databases.

Data persists across `stop`, `down`, Docker restarts and reboots. Compose
prefixes volume names with the project name, for example
`its-backend_pg_data` (`docker volume ls`).

### Verifying each database

```powershell
# PostgreSQL
docker exec -it its-postgres psql -U its -d its -c "select version();"

# Neo4j (Browser: http://localhost:7474)
docker exec -it its-neo4j cypher-shell -u neo4j -p <NEO4J_PASSWORD> "RETURN 1;"

# Valkey
docker exec -it its-valkey valkey-cli ping
```

### Python connection modules

| Module                                 | Provides                                                    |
|----------------------------------------|-------------------------------------------------------------|
| `services/api/app/core/config.py`      | `settings`: all connection settings, loaded from `.env`     |
| `services/api/app/core/db.py`          | SQLAlchemy `engine`, `SessionLocal`, `Base`, `get_session`  |
| `services/api/app/core/neo4j.py`       | `create_driver()` for Neo4j (official `neo4j` package); the app's driver lives in `app.state.neo4j_driver` |
| `services/api/app/core/neo4j_schema.py` | Neo4j constraints/indexes for published graphs: `apply_schema`, `verify_schema` |
| `services/api/app/core/cache.py`       | Shared Valkey client `valkey` (`redis` package)             |

Each client uses short connect timeouts and connects lazily, so the app starts
even when Docker is not running. The Neo4j driver is created in the FastAPI
lifespan; all three clients are closed there on shutdown. The Neo4j schema is
applied by `uv run python services/api/neo4j_schema_cli.py` (or at startup when
`NEO4J_SCHEMA_AUTO_APPLY=true`); see `docs/STEP_09_NEO4J_SCHEMA.md`. Schema changes for PostgreSQL
go through Alembic (`migrations/`), never `create_all()`.

### Health versus readiness

```powershell
uv run uvicorn app.main:app --app-dir services/api --reload --reload-include .env
```

Settings are read from `.env` once, when the server process starts. Plain
`--reload` only watches `*.py` files, so `--reload-include .env` is needed for
`.env` edits (e.g. a corrected password) to take effect; without it, restart
the server after changing `.env`.

| Endpoint       | Question it answers                        | Touches databases |
|----------------|--------------------------------------------|-------------------|
| `GET /healthz` | Is the FastAPI process running?            | No (always 200)   |
| `GET /readyz`  | Are PostgreSQL, Neo4j and Valkey reachable? | Yes               |

`/readyz` checks every database independently and returns 200 with
`{"postgres": "ok", "neo4j": "ok", "neo4j_schema": "ok", "valkey": "ok"}` when
all are reachable and the Neo4j schema is verified (re-checked at most every 30 s),
or 503 with the failing one(s) marked `"unavailable"`. The cause is logged
by the server (e.g. `password authentication failed for user "its"`), with
configured passwords scrubbed; it is never returned in the response.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/healthz
curl.exe -i http://127.0.0.1:8000/readyz
```

### Port conflicts

If `docker compose up` reports `port is already allocated` or `bind: address already in use`:

- **7474 / 7687:** Neo4j Desktop uses the same ports. Stop any running
  Neo4j Desktop database before starting Compose (your Desktop databases are
  not affected).
- **5432:** a locally installed PostgreSQL service. Stop it in `services.msc`.
- **6379:** a local Redis/Memurai/Valkey install.

Find the process holding a port:

```powershell
Get-NetTCPConnection -LocalPort 7687 -State Listen | Select-Object OwningProcess
Get-Process -Id <OwningProcess>
```

### Memory on an 8 GB laptop

Memory limits are set in `docker-compose.yml` so the stack stays at about 2.4 GB in the worst case:

| Service    | Container limit | Notes                                                                         |
|------------|-----------------|-------------------------------------------------------------------------------|
| PostgreSQL | 512 MB          | Default `shared_buffers` (128 MB)                                             |
| Neo4j      | 1.5 GB          | Heap fixed at 512 MB, page cache 256 MB; otherwise Neo4j sizes itself from host RAM |
| Valkey     | 384 MB          | `maxmemory 256mb`, policy `noeviction`                                        |

`noeviction` means Valkey rejects writes with an out-of-memory error when full
instead of silently deleting keys. Revisit this policy when caching is
implemented (a pure cache may prefer `allkeys-lru`).

Run `docker compose stop` when you are not developing to free memory. Docker
Desktop's WSL 2 VM can also be capped through `%UserProfile%\.wslconfig`.

### Local versus production credentials

The values in `.env.example` are **local development placeholders**. `.env`
is git-ignored and must never be committed. Production and shared
environments must use their own strong credentials, supplied through the
deployment platform's secret management. Moving to hosted databases only
requires changing the connection variables, not application code.

## Continuous Integration

Continuous Integration (CI) means every change is checked automatically on a
clean machine as soon as it is pushed, so broken code, style drift and stale
dependency locks are caught before they reach a shared branch rather than on
someone else's laptop.

The workflow is [`.github/workflows/ci.yml`](.github/workflows/ci.yml)
(workflow `CI`, job `lint-and-test`, Ubuntu, Python 3.12). It runs on:

- every push to any branch, and
- every pull request opened or updated against `main` or `develop`.

| Gate | Command | Fails when |
|------|---------|------------|
| 1. Dependencies | `uv sync --locked` | `uv.lock` is out of date with `pyproject.toml` (`--locked`, unlike `--frozen`, checks this) |
| 2. Lint | `uv run --locked ruff check .` | Ruff rules (`E`, `F`, `I`, `B`, `UP`) are violated, e.g. unused or unsorted imports |
| 3. Format | `uv run --locked ruff format --check .` | Any file is not Ruff-formatted (CI reports, never rewrites) |
| 4. Tests | `uv run --locked pytest -q` | Any unit test fails |

CI needs no secrets, no `.env` and no Docker: settings fall back to defaults
and database clients connect lazily, so importing the app opens no
connections. Database integration tests (with service containers) are
planned separately (Step 32); until then `/readyz` is verified manually.

### Running the same checks locally

```powershell
uv lock --check
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest -q
```

To fix findings locally: `uv run ruff check . --fix` and `uv run ruff format .`;
after editing dependencies, run `uv lock` and commit the updated `uv.lock`.

### Inspecting a failed run

GitHub → **Actions** tab → **CI** → select the run → job **lint-and-test** →
expand the red step to see its log. The same status appears as a check on
the commit and on the pull request. Fix locally, push again, and the
workflow re-runs.

### Protecting `main` and `develop`

Once `lint-and-test` has run successfully at least once, a repository admin
can make it mandatory: **Settings → Rules → Rulesets → New branch ruleset**
(or **Settings → Branches → Add classic branch protection rule**), target the
branch, and enable *Require a pull request before merging*, *Require status
checks to pass* (select `lint-and-test`), *Block force pushes* and *Restrict
deletions*. Merges into protected branches then require a green CI run.
