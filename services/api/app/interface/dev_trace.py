"""Request Journey read API (PoC, local development only).

Mounted only when POC_TRACE_ENABLED=true, and answers only loopback clients.
Traces hold request/response *summaries* (sizes, counts, revisions, error codes)
and stage outcomes. They never hold graph payloads, source_refs, tokens (only
"authorization header present/absent"), passwords or connection strings.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.core import tracing
from app.domain_model.kg_draft.exceptions import Forbidden, NotFound

LOOPBACK = {"127.0.0.1", "::1", "localhost", "testclient"}

dev_router = APIRouter(prefix="/dev", tags=["Dev: Request Journey"])


def _local_only(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in LOOPBACK:
        raise Forbidden("Request traces are only available from this machine.")


@dev_router.get("/traces")
def recent_traces(request: Request, limit: Annotated[int, Query(ge=1, le=100)] = 20):
    _local_only(request)
    return tracing.store.recent(limit)


@dev_router.get("/traces/{request_id}")
def get_trace(request_id: str, request: Request):
    _local_only(request)
    trace = tracing.store.get(request_id)
    if trace is None:
        raise NotFound("No trace for this request id.", {"request_id": request_id})
    return trace
