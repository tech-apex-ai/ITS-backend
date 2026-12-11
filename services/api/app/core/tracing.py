"""Request Journey instrumentation (PoC, local development only).

Each traced HTTP request gets a RequestTrace held in a context variable. The
layers that actually do the work (gateway, auth, schema validation, policies,
workflow, domain rules, repository, transaction) record what happened to their
own stage. A stage that is never reached stays "not_executed", so the journey
shows only what really ran. No framework imports: the workflow layer may use it.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

# Stage keys in journey order, with display labels.
STAGES: tuple[tuple[str, str], ...] = (
    ("gateway", "Edge gateway"),
    ("authentication", "Authentication"),
    ("schema_validation", "Schema validation"),
    ("authorization", "Authorization"),
    ("workflow", "Workflow"),
    ("domain_rules", "Domain rules"),
    ("concurrency", "Edit revision check"),
    ("change_detection", "Semantic / layout change"),
    ("repository", "Repository"),
    ("transaction", "DB transaction"),
    ("audit", "Audit record"),
    ("outbox", "Outbox event"),
    ("response", "HTTP response"),
)

# ok | failed | skipped (deliberately not needed, e.g. no audit for reads) | not_executed
NOT_EXECUTED = "not_executed"


@dataclass
class Stage:
    key: str
    label: str
    status: str = NOT_EXECUTED
    summary: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    duration_ms: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "status": self.status,
            "summary": self.summary,
            "details": self.details,
            "duration_ms": self.duration_ms,
        }


@dataclass
class RequestTrace:
    request_id: str
    method: str
    path: str
    query: str = ""
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    _t0: float = field(default_factory=time.perf_counter)
    stages: dict[str, Stage] = field(
        default_factory=lambda: {k: Stage(k, label) for k, label in STAGES}
    )
    # Summaries only: graph payloads, tokens and source_refs are never stored here.
    request_summary: Any = None
    response_summary: Any = None
    status_code: int | None = None
    duration_ms: float | None = None

    def set(
        self,
        key: str,
        status: str,
        summary: str = "",
        duration_ms: float | None = None,
        **details: Any,
    ) -> None:
        stage = self.stages[key]
        stage.status = status
        if summary:
            stage.summary = summary
        if duration_ms is not None:
            stage.duration_ms = round(duration_ms, 2)
        stage.details.update(details)

    def append(self, key: str, list_name: str, item: Any) -> None:
        self.stages[key].details.setdefault(list_name, []).append(item)

    def finish(self, status_code: int) -> None:
        self.status_code = status_code
        self.duration_ms = round((time.perf_counter() - self._t0) * 1000, 2)

    def as_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "method": self.method,
            "path": self.path,
            "query": self.query,
            "started_at": self.started_at.isoformat(),
            "status_code": self.status_code,
            "duration_ms": self.duration_ms,
            "request_summary": self.request_summary,
            "response_summary": self.response_summary,
            "stages": [s.as_dict() for s in self.stages.values()],
        }


_current: ContextVar[RequestTrace | None] = ContextVar("request_trace", default=None)


def current_trace() -> RequestTrace | None:
    return _current.get()


def begin(trace: RequestTrace):
    return _current.set(trace)


def end(token) -> None:
    _current.reset(token)


def record(key: str, status: str, summary: str = "", **details: Any) -> None:
    """Record a stage outcome on the current request, if it is traced."""
    trace = _current.get()
    if trace is not None:
        trace.set(key, status, summary, **details)


def append(key: str, list_name: str, item: Any) -> None:
    trace = _current.get()
    if trace is not None:
        trace.append(key, list_name, item)


def stage_status(key: str) -> str | None:
    trace = _current.get()
    return trace.stages[key].status if trace is not None else None


@contextmanager
def timed(key: str) -> Iterator[None]:
    """Accumulate wall time spent in a stage (status is recorded separately)."""
    t0 = time.perf_counter()
    try:
        yield
    finally:
        trace = _current.get()
        if trace is not None:
            stage = trace.stages[key]
            elapsed = (time.perf_counter() - t0) * 1000
            stage.duration_ms = round((stage.duration_ms or 0) + elapsed, 2)


class TraceStore:
    """Bounded in-memory store of finished traces (lost on restart, by design)."""

    def __init__(self, capacity: int = 200) -> None:
        self._capacity = capacity
        self._items: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def put(self, trace: RequestTrace) -> None:
        with self._lock:
            self._items[trace.request_id] = trace.as_dict()
            self._items.move_to_end(trace.request_id)
            while len(self._items) > self._capacity:
                self._items.popitem(last=False)

    def get(self, request_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._items.get(request_id)

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            return list(reversed(self._items.values()))[:limit]


store = TraceStore()
