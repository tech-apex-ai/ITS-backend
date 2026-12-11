# Domain rules

> **Historical: describes the V1 PoC (before 2026-12-11).** The API now uses the V2GraphSave contract. See [`docs/KG_DRAFT_V2_IMPLEMENTATION.md`](../../KG_DRAFT_V2_IMPLEMENTATION.md). This page is kept as a record of the V1 design.

The rules are implemented in framework-free Python under `services/api/app/domain_model/kg_draft/`. **Source** says whether a rule comes from the architecture diagram or was added as an experiment in this PoC. The Request Journey's "Domain rules" stage lists every rule with its source and result.

## Graph rules (`rules.py: validate_graph`)

Every rule is evaluated and **all** violations are reported. A single violation returns its own error code; several return `GRAPH_RULES_VIOLATED` with `details.violations[]`. The HTTP status is 422.

| Rule id | Description | Source | Error code |
|---|---|---|---|
| `SLO_EXISTS_IN_CURRICULUM` | Each node's SLO exists and belongs to the draft's curriculum | diagram | `SLO_NOT_FOUND`, `SLO_NOT_IN_CURRICULUM` |
| `SLO_APPEARS_ONCE` | An SLO appears at most once in a version | diagram | `DUPLICATE_SLO` |
| `EDGE_JOINS_SLOS_IN_DRAFT` | Both edge endpoints are nodes of this version | diagram | `EDGE_ENDPOINT_NOT_FOUND` |
| `EDGE_TYPE_SUPPORTED` | Edge type is `prerequisite`, `related` or `part-of` | diagram | `EDGE_TYPE_UNSUPPORTED` |
| `NO_SELF_LOOP` | An edge may not point to its own source | experimental | `SELF_LOOP` |
| `NO_DUPLICATE_EDGE` | At most one edge per (from, to, type) | experimental | `DUPLICATE_EDGE` |
| `NO_PREREQUISITE_CYCLE` | `prerequisite` edges form a DAG; `related` and `part-of` are ignored | experimental | `PREREQUISITE_CYCLE` (`details.cycle` holds the path) |

Cycle detection is an iterative depth-first search (`find_cycle`). It returns the first cycle found as a closed path, for example `001 → 002 → 004 → 001`.

## Version rules (`entities.py`)

| Rule id | Description | Source | Error (HTTP) |
|---|---|---|---|
| `ONLY_DRAFT_CAN_CHANGE` | Only a version with status `draft` can be the base of an update | diagram | `VERSION_NOT_EDITABLE` (409) |
| `PUBLISHED_NEVER_CHANGES` | A published version is never modified | diagram | `PUBLISHED_VERSION_IMMUTABLE` (409) |
| `UPDATE_NAMES_BASE_VERSION` | An update must name the version it is based on, and that version must still be current (optimistic concurrency) | diagram | `VERSION_CONFLICT` (409) |
| `UPDATE_CREATES_NEW_VERSION` | An update creates version n+1 and never overwrites | diagram | enforced by construction plus append-only triggers |

Deletion rule: a draft whose current version is published cannot be deleted (`DRAFT_NOT_DELETABLE`, 409). Deletion is soft.

## Defence in depth (database)

The database enforces several of these rules again, so they hold even if code is bypassed:
- **No self-loops:** `ck_edges_no_self_loop`.
- **Edge type:** `ck_edges_type`.
- **Duplicate edges:** `uq_edges_no_duplicates`.
- **Duplicate SLO per version:** `uq_kg_nodes_version_slo` on `kg_nodes`.
- **Endpoints exist in the version:** composite FKs from `edges` to `kg_nodes`.
- **Version numbering:** `uq_kg_versions_draft_number` plus `ck_kg_versions_based_on_iff_not_first`.
- **History is immutable:** the `kg_forbid_change()` triggers make `kg_versions`, `kg_nodes`, `edges` and `audit_log` append-only.

The cycle rule is enforced **only** in the domain layer, because Postgres cannot express it as a constraint.
