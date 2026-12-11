import asyncio
import logging
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from neo4j import Driver
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.cache import valkey
from app.core.config import settings
from app.core.db import engine
from app.core.neo4j import create_driver, describe_target
from app.core.neo4j_schema import apply_schema, verify_schema

logger = logging.getLogger(__name__)

# Configured passwords, scrubbed from anything logged by the readiness checks.
_SECRETS = tuple(
    s
    for s in (
        make_url(settings.database_url).password,
        settings.neo4j_password,
        urlsplit(settings.valkey_url).password,
    )
    if s
)


def _describe_failure(exc: Exception) -> str:
    """Summarise a failed check for the log: the driver's own error (e.g.
    'password authentication failed for user ...'), never a stack trace or secret.
    """
    orig = getattr(exc, "orig", None) or exc  # SQLAlchemy wraps the DBAPI error
    lines = str(orig).strip().splitlines()
    message = lines[0][:300] if lines else ""
    for secret in _SECRETS:
        message = message.replace(secret, "***")
    kind = type(exc).__name__
    if orig is not exc:
        kind += f"/{type(orig).__module__.split('.')[0]}.{type(orig).__name__}"
    sqlstate = getattr(orig, "sqlstate", None)  # None for connection-time errors
    if sqlstate:
        kind += f" sqlstate={sqlstate}"
    return f"{kind}: {message}"


class Neo4jSchemaStatus:
    """Cached result of the last Neo4j schema verification (thread-safe).

    Readiness never APPLIES the schema; it only re-verifies it (SHOW CONSTRAINTS /
    SHOW INDEXES, read-only), and at most once per `recheck_seconds`.
    """

    def __init__(self, recheck_seconds: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self._lock = threading.Lock()
        self._recheck = recheck_seconds
        self._clock = clock
        self.ok = False
        self.detail = "not checked yet"
        self.checked_at: float | None = None

    def record(self, ok: bool, detail: str) -> None:
        self.ok, self.detail, self.checked_at = ok, detail, self._clock()

    def is_ready(self, driver: Driver, database: str) -> bool:
        with self._lock:
            if self.checked_at is not None and self._clock() - self.checked_at < self._recheck:
                return self.ok
            try:
                report = verify_schema(driver, database)
                self.record(report.ok, "; ".join(report.problems) or "verified")
            except Exception as exc:
                self.record(False, _describe_failure(exc))
            return self.ok


async def _auto_apply_neo4j_schema(app: FastAPI) -> None:
    """Apply + verify the schema in a worker thread (the sync driver must not block the
    event loop). Policy: DEGRADED START. A failure is logged and recorded, the app keeps
    running, and /readyz reports neo4j_schema "unavailable" until a later verification
    succeeds (after the CLI is run or the app is restarted with Neo4j available)."""
    status: Neo4jSchemaStatus = app.state.neo4j_schema
    try:
        report = await asyncio.to_thread(
            apply_schema,
            app.state.neo4j_driver,
            settings.neo4j_database,
            settings.neo4j_schema_await_seconds,
        )
    except Exception as exc:
        status.record(False, _describe_failure(exc))
        logger.error(
            "Neo4j schema auto-apply failed for %s; continuing in degraded mode: %s",
            describe_target(),
            status.detail,
        )
        return
    status.record(True, "verified")
    logger.info(
        "Neo4j schema ready on %s (created: %s)",
        describe_target(),
        ", ".join(report.created) or "none",
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # No connectivity is required at startup: clients connect lazily, so the app (and
    # /healthz) works even when the databases are not running.
    # A NEW Neo4j driver per lifespan: a closed driver can never be reused, even when the
    # same app object is started again (tests, reloads).
    neo4j_driver = create_driver()
    app.state.neo4j_driver = neo4j_driver
    app.state.neo4j_schema = Neo4jSchemaStatus()
    try:
        if settings.neo4j_schema_auto_apply:
            await _auto_apply_neo4j_schema(app)
        else:
            logger.info("Neo4j schema auto-apply is disabled (NEO4J_SCHEMA_AUTO_APPLY)")
        yield
    finally:
        neo4j_driver.close()
        valkey.close()
        engine.dispose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


def _check_postgres(app: FastAPI) -> None:
    with engine.connect() as connection:
        connection.execute(text("select 1"))


def _check_neo4j(app: FastAPI) -> None:
    app.state.neo4j_driver.verify_connectivity()


def _check_neo4j_schema(app: FastAPI) -> None:
    status: Neo4jSchemaStatus = app.state.neo4j_schema
    if not status.is_ready(app.state.neo4j_driver, settings.neo4j_database):
        raise RuntimeError(f"Neo4j schema not verified: {status.detail}")


def _check_valkey(app: FastAPI) -> None:
    valkey.ping()


_READINESS_CHECKS: dict[str, Callable[[FastAPI], None]] = {
    "postgres": _check_postgres,
    "neo4j": _check_neo4j,
    "neo4j_schema": _check_neo4j_schema,
    "valkey": _check_valkey,
}


@app.get("/readyz")
def readyz(request: Request):
    results: dict[str, str] = {}
    for name, check in _READINESS_CHECKS.items():
        try:
            check(request.app)
            results[name] = "ok"
        except Exception as exc:
            # Details go to the server log only; the response says "unavailable".
            logger.warning("Readiness check failed for %s: %s", name, _describe_failure(exc))
            results[name] = "unavailable"

    all_ok = all(status == "ok" for status in results.values())
    return JSONResponse(status_code=200 if all_ok else 503, content=results)
