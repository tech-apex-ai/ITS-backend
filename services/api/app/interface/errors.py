"""Centralised exception -> HTTP mapping with one error shape:

    {"error": {"code", "message", "details", "request_id"}}

No stack traces, SQL or credentials are ever returned; unexpected errors are
logged server-side and reported as INTERNAL_ERROR.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core import tracing
from app.domain_model.kg_draft.exceptions import (
    Conflict,
    Forbidden,
    GraphRulesViolated,
    KGDraftError,
    NotFound,
)
from app.interface.auth import AuthenticationError

logger = logging.getLogger("app.errors")


def _request_id(request: Request) -> str | None:
    trace = tracing.current_trace()
    if trace is not None:
        return trace.request_id
    return request.headers.get("x-request-id")


def error_response(
    request: Request,
    status: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details or {},
                "request_id": _request_id(request),
            }
        },
        headers=headers,
    )


def _status_for(exc: KGDraftError) -> int:
    if isinstance(exc, NotFound):
        return 404
    if isinstance(exc, Forbidden):
        return 403
    if isinstance(exc, Conflict):
        return 409
    if isinstance(exc, GraphRulesViolated):
        return 422
    return 400


def _safe_validation_errors(exc: RequestValidationError) -> list[dict[str, Any]]:
    # Keep location, message and type; drop echoed input and non-JSON context.
    return [
        {
            "loc": [str(p) for p in err.get("loc", ())],
            "msg": err.get("msg"),
            "type": err.get("type"),
        }
        for err in exc.errors()
    ]


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(KGDraftError)
    async def _domain(request: Request, exc: KGDraftError):
        return error_response(request, _status_for(exc), exc.code, exc.message, exc.details)

    @app.exception_handler(AuthenticationError)
    async def _auth(request: Request, exc: AuthenticationError):
        return error_response(
            request, 401, exc.code, exc.message, headers={"WWW-Authenticate": "Bearer"}
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        errors = _safe_validation_errors(exc)
        tracing.record(
            "schema_validation",
            "failed",
            f"{len(errors)} schema error(s)",
            errors=errors,
        )
        return error_response(
            request,
            422,
            "REQUEST_VALIDATION_FAILED",
            "The request does not match the expected shape.",
            {"errors": errors},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        return error_response(
            request,
            exc.status_code,
            f"HTTP_{exc.status_code}",
            str(exc.detail),
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return error_response(request, 500, "INTERNAL_ERROR", "An unexpected error occurred.")
