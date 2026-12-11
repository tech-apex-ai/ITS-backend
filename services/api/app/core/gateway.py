"""Lightweight in-process edge gateway (PoC, local development only).

Responsibilities: assign or propagate a request ID, enforce a configurable request
size limit, apply a per-client rate limit, log each request, and capture the
Request Journey trace for /kg requests.

Privacy: the trace stores *summaries* of request and response bodies (sizes,
counts, revisions, error codes). Full graph payloads, source_refs, properties and
tokens are never stored or logged.

Limitations (explicit): this is plain HTTP on localhost. There is no TLS
termination, no separate gateway process, and the rate limit is in-memory per
process (it resets on restart and is not shared between workers).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Any

from app.core import tracing
from app.core.config import settings

logger = logging.getLogger("app.gateway")

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_TRACED_PREFIXES = ("/kg",)
_BODY_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class _RateLimiter:
    """Sliding one-minute window per client key."""

    def __init__(self, per_minute: int) -> None:
        self.per_minute = per_minute
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > 60:
                hits.popleft()
            if len(hits) >= self.per_minute:
                return False, 0
            hits.append(now)
            return True, self.per_minute - len(hits)


def _parse(raw: bytes) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return ValueError


def summarize_request(raw: bytes) -> dict[str, Any]:
    """Shape of a request body without its content."""
    summary: dict[str, Any] = {"bytes": len(raw)}
    body = _parse(raw)
    if body is ValueError:
        summary["json"] = "unparseable"
        return summary
    if not isinstance(body, dict):
        return summary
    summary["fields"] = sorted(body)
    for key in ("schema_version", "expected_edit_revision"):
        if isinstance(body.get(key), int | float | str):
            summary[key] = body[key]
    if "title" in body:
        summary["title"] = "null" if body["title"] is None else "present"
    content = body.get("content")
    if isinstance(content, dict):
        for key in ("nodes", "edges"):
            if isinstance(content.get(key), list):
                summary[f"{key[:-1]}_count"] = len(content[key])
    layout = body.get("layout")
    if isinstance(layout, dict) and isinstance(layout.get("positions"), dict):
        summary["position_count"] = len(layout["positions"])
    return summary


def summarize_response(raw: bytes, status: int) -> dict[str, Any]:
    summary: dict[str, Any] = {"bytes": len(raw)}
    body = _parse(raw)
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        err = body["error"]
        summary["error"] = {"code": err.get("code"), "message": err.get("message")}
        details = err.get("details") or {}
        if "errors" in details:  # schema errors: location and type only
            summary["error"]["errors"] = [
                {"loc": e.get("loc"), "type": e.get("type")} for e in details["errors"][:20]
            ]
        if "violations" in details:
            summary["error"]["violations"] = [v.get("code") for v in details["violations"][:50]]
        for key in ("expected_edit_revision", "current_edit_revision"):
            if key in details:
                summary["error"][key] = details[key]
    elif isinstance(body, dict):
        for key in ("id", "edit_revision", "version_id", "version_number", "schema_version"):
            if key in body:
                summary[key] = body[key]
        content = body.get("content")
        if isinstance(content, dict):
            summary["node_count"] = len(content.get("nodes") or [])
            summary["edge_count"] = len(content.get("edges") or [])
        if isinstance(body.get("changes"), dict):
            summary["changes"] = body["changes"]
    elif isinstance(body, list):
        summary["items"] = len(body)
    return summary


class GatewayMiddleware:
    def __init__(
        self, app, per_minute: int | None = None, max_body_bytes: int | None = None
    ) -> None:
        self.app = app
        self.limiter = _RateLimiter(per_minute or settings.rate_limit_per_minute)
        self.max_body_bytes = max_body_bytes or settings.max_request_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        supplied = headers.get("x-request-id", "")
        request_id = supplied if _REQUEST_ID_RE.match(supplied) else uuid.uuid4().hex
        path = scope["path"]
        method = scope["method"]
        traced = path.startswith(_TRACED_PREFIXES) and method != "OPTIONS"
        client = (scope.get("client") or ("unknown", 0))[0]
        started = time.perf_counter()

        trace = None
        token = None
        if traced:
            trace = tracing.RequestTrace(
                request_id=request_id,
                method=method,
                path=path,
                query=scope.get("query_string", b"").decode("latin-1"),
            )
            token = tracing.begin(trace)

        status_holder = {"status": 500}
        body_chunks: list[bytes] = []
        request_body = b""
        stored = {"done": False}

        def store_trace() -> None:
            # Called before the last body chunk is sent, so a client that asks for
            # the trace as soon as it has the response always finds it.
            if trace is None or stored["done"]:
                return
            stored["done"] = True
            status = status_holder["status"]
            trace.request_summary = summarize_request(request_body)
            trace.response_summary = summarize_response(b"".join(body_chunks), status)
            trace.finish(status)
            trace.set("response", "ok" if status < 400 else "failed", f"HTTP {status}")
            trace.stages["response"].details["status_code"] = status
            tracing.store.put(trace)

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                message.setdefault("headers", [])
                message["headers"] = [
                    *message["headers"],
                    (b"x-request-id", request_id.encode("latin-1")),
                ]
            elif message["type"] == "http.response.body" and traced:
                body_chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    store_trace()
            await send(message)

        try:
            allowed, remaining = self.limiter.allow(client)
            too_large = False
            if allowed and method in _BODY_METHODS:
                request_body, too_large = await self._read_body(receive, headers)
            if trace is not None:
                trace.set(
                    "gateway",
                    "ok" if allowed and not too_large else "failed",
                    "request accepted"
                    if allowed and not too_large
                    else ("rate limit exceeded" if not allowed else "request body too large"),
                    request_id=request_id,
                    transport="HTTP (local, no TLS)",
                    rate_limit=f"{self.limiter.per_minute}/min per client",
                    remaining=remaining,
                    max_request_bytes=self.max_body_bytes,
                    request_bytes=len(request_body),
                    authorization_header="present" if "authorization" in headers else "absent",
                )
            if not allowed:
                await self._reject(
                    send_wrapper,
                    request_id,
                    429,
                    "RATE_LIMITED",
                    "Too many requests. Try again in a minute.",
                    {},
                    [(b"retry-after", b"60")],
                )
            elif too_large:
                await self._reject(
                    send_wrapper,
                    request_id,
                    413,
                    "PAYLOAD_TOO_LARGE",
                    "The request body is larger than the configured limit.",
                    {"max_request_bytes": self.max_body_bytes},
                )
            else:
                await self.app(scope, self._replay(request_body, receive), send_wrapper)
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            status = status_holder["status"]
            # Access log: method, path, status, timing, size. Never bodies or tokens.
            logger.info(
                "%s %s -> %s (%.1f ms, %d B in) request_id=%s",
                method,
                path,
                status,
                elapsed_ms,
                len(request_body),
                request_id,
            )
            if trace is not None:
                store_trace()  # fallback when no final body chunk was sent (errors)
                tracing.end(token)

    async def _read_body(self, receive, headers) -> tuple[bytes, bool]:
        """Buffer the body up to the limit. Returns (body, too_large)."""
        declared = headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > self.max_body_bytes:
            return b"", True
        chunks: list[bytes] = []
        size = 0
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > self.max_body_bytes:
                return b"", True
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        return b"".join(chunks), False

    @staticmethod
    def _replay(body: bytes, receive):
        sent = {"done": False}

        async def replay():
            if not sent["done"]:
                sent["done"] = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return replay

    @staticmethod
    async def _reject(send, request_id, status, code, message, details, extra_headers=()):
        body = json.dumps(
            {
                "error": {
                    "code": code,
                    "message": message,
                    "details": details,
                    "request_id": request_id,
                }
            }
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", b"application/json"), *extra_headers],
            }
        )
        await send({"type": "http.response.body", "body": body})
