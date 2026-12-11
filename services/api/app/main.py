import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.core.cache import valkey
from app.core.config import settings
from app.core.db import engine
from app.core.gateway import GatewayMiddleware
from app.core.neo4j import driver
from app.interface.dev_trace import dev_router
from app.interface.errors import install_error_handlers
from app.interface.router import catalog_router, kg_router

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


@asynccontextmanager
async def lifespan(app: FastAPI):
    # No connectivity is required at startup: clients connect lazily, so the
    # app (and /healthz) works even when the databases are not running.
    yield
    driver.close()
    valkey.close()
    engine.dispose()


app = FastAPI(title=settings.app_name, lifespan=lifespan)

# PoC (poc/kg-draft-crud): KG draft vertical slice, tested directly over HTTP.
app.add_middleware(GatewayMiddleware)
install_error_handlers(app)
app.include_router(kg_router)
app.include_router(catalog_router)
if settings.poc_trace_enabled:
    app.include_router(dev_router)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


def _check_postgres() -> None:
    with engine.connect() as connection:
        connection.execute(text("select 1"))


def _check_neo4j() -> None:
    driver.verify_connectivity()


def _check_valkey() -> None:
    valkey.ping()


_READINESS_CHECKS: dict[str, Callable[[], None]] = {
    "postgres": _check_postgres,
    "neo4j": _check_neo4j,
    "valkey": _check_valkey,
}


@app.get("/readyz")
def readyz():
    results: dict[str, str] = {}
    for name, check in _READINESS_CHECKS.items():
        try:
            check()
            results[name] = "ok"
        except Exception as exc:
            # Details go to the server log only; the response says "unavailable".
            logger.warning("Readiness check failed for %s: %s", name, _describe_failure(exc))
            results[name] = "unavailable"

    all_ok = all(status == "ok" for status in results.values())
    return JSONResponse(status_code=200 if all_ok else 503, content=results)
