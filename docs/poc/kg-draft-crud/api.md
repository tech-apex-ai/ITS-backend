# API contract

> **Historical: describes the V1 PoC (before 2026-12-11).** The API now uses the V2GraphSave contract. See [`docs/KG_DRAFT_V2_IMPLEMENTATION.md`](../../KG_DRAFT_V2_IMPLEMENTATION.md). This page is kept as a record of the V1 design.

Base URL: `http://127.0.0.1:8000`. Every endpoint below requires `Authorization: Bearer <dev token>`.
Every response carries `X-Request-ID`, echoed back when the client supplied a valid one.

| Method | Path | Success | Purpose |
|---|---|---|---|
| POST | `/kg/drafts` | 201 + `Location` | SaveDraft: create a draft and v1 |
| GET | `/kg/drafts?curriculum_id=…` | 200 | ListDrafts for one curriculum, newest first (the filter is optional) |
| GET | `/kg/drafts/{draft_id}` | 200 | GetDraft: current version |
| PUT | `/kg/drafts/{draft_id}` | 201 + `Location` | UpdateDraft: create version n+1 (201 because a new version resource is created) |
| DELETE | `/kg/drafts/{draft_id}` | 204 | DeleteDraft (soft) |
| GET | `/kg/drafts/{draft_id}/versions` | 200 | Version history, newest first |
| GET | `/kg/versions/{version_id}` | 200 | One immutable version (still readable after the draft is deleted) |
| GET | `/auth/me`, `/curricula`, `/curricula/{id}/slos` | 200 | Support for the editor |

## Status codes

| Code | When | `error.code` |
|---|---|---|
| 401 | Missing or unknown token | `AUTH_MISSING`, `AUTH_INVALID` |
| 403 | Authenticated but not allowed (e.g. Teacher B edits maths) | `FORBIDDEN` |
| 404 | Unknown or deleted draft, unknown version or curriculum | `DRAFT_NOT_FOUND`, `VERSION_NOT_FOUND`, `CURRICULUM_NOT_FOUND` |
| 409 | Stale base version, non-editable base, published draft deletion | `VERSION_CONFLICT`, `VERSION_NOT_EDITABLE`, `PUBLISHED_VERSION_IMMUTABLE`, `DRAFT_NOT_DELETABLE` |
| 422 | Malformed request, or the graph breaks a domain rule | `REQUEST_VALIDATION_FAILED`, or a rule code (see [domain-rules.md](domain-rules.md)) |
| 429 | Rate limit exceeded | `RATE_LIMITED` |
| 500 | Unexpected error (no internals exposed) | `INTERNAL_ERROR` |

## Error format

```json
{
  "error": {
    "code": "PREREQUISITE_CYCLE",
    "message": "Prerequisites form a cycle: SLO-MATH-001 -> SLO-MATH-002 -> SLO-MATH-004 -> SLO-MATH-001.",
    "details": {
      "violations": [
        {
          "rule": "NO_PREREQUISITE_CYCLE",
          "code": "PREREQUISITE_CYCLE",
          "message": "Prerequisites form a cycle: SLO-MATH-001 -> SLO-MATH-002 -> SLO-MATH-004 -> SLO-MATH-001.",
          "details": { "cycle": ["SLO-MATH-001", "SLO-MATH-002", "SLO-MATH-004", "SLO-MATH-001"] }
        }
      ]
    },
    "request_id": "fe394aae111c4557ba9b17886f53b447"
  }
}
```

(This was captured from scenario 4 of the e2e run.)

## POST /kg/drafts

Request:

```json
{
  "curriculum_id": "curriculum-math-06",
  "nodes": [
    { "slo_id": "SLO-MATH-001", "x": 100, "y": 200 },
    { "slo_id": "SLO-MATH-002", "x": 350, "y": 100 },
    { "slo_id": "SLO-MATH-003", "x": 350, "y": 300 },
    { "slo_id": "SLO-MATH-004", "x": 600, "y": 200 }
  ],
  "edges": [
    { "from": "SLO-MATH-001", "to": "SLO-MATH-002", "type": "prerequisite" },
    { "from": "SLO-MATH-001", "to": "SLO-MATH-003", "type": "prerequisite" },
    { "from": "SLO-MATH-002", "to": "SLO-MATH-004", "type": "prerequisite" },
    { "from": "SLO-MATH-003", "to": "SLO-MATH-004", "type": "prerequisite" }
  ]
}
```

Response `201 Created`, with `Location: /kg/drafts/6c2f34ba-…` (captured from scenario 1):

```json
{
  "id": "6c2f34ba-7fc1-4c8d-8483-5413b3ea5e1a",
  "version_id": "a6e87c95-6c97-4c1d-bf41-393bbe6a6daf",
  "curriculum_id": "curriculum-math-06",
  "number": 1,
  "status": "draft",
  "based_on_version_id": null,
  "nodes": [ { "slo_id": "SLO-MATH-001", "x": 100, "y": 200 }, "…" ],
  "edges": [ { "from": "SLO-MATH-001", "to": "SLO-MATH-002", "type": "prerequisite" }, "…" ],
  "created_by": "teacher-001",
  "created_at": "2026-12-09T12:37:23.614870Z"
}
```

`id` is the stable draft id; `version_id` identifies this immutable version.

## PUT /kg/drafts/{draft_id}

The request is the same as POST without `curriculum_id` (a draft never changes curriculum), plus the version the edit started from:

```json
{
  "base_version_id": "a6e87c95-6c97-4c1d-bf41-393bbe6a6daf",
  "nodes": [ "… all nodes of the new version …" ],
  "edges": [ "… all edges of the new version …" ]
}
```

Response `201`: the same shape, with `number: 2` and `based_on_version_id` set to the base. If `base_version_id` is no longer the draft's current version, the response is `409 VERSION_CONFLICT`, with `details.base_version_id` and `details.current_version_id`, so the client can reload. If two writers race past that check, the database compare-and-swap still lets only one win; the loser gets the same 409.

## DELETE /kg/drafts/{draft_id}

`204 No Content`. After that, `GET /kg/drafts/{id}` returns 404 and the draft is gone from lists, but `GET /kg/versions/{version_id}` still returns 200 for every version.

## Request validation (422 `REQUEST_VALIDATION_FAILED`)

Unknown fields are rejected (`extra="forbid"`). Ids are 1–64 characters, coordinates must be finite numbers within ±1,000,000, and a version holds at most 500 nodes and 2000 edges. Whether an SLO actually exists is a domain rule (422 `SLO_NOT_FOUND`), not a schema check. `details.errors` lists `loc`, `msg` and `type` only; the input is never echoed back.
