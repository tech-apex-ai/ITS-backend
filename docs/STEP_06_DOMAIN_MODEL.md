# Step 6: Domain model (curriculum catalog and Knowledge Graph persistence)

**Branch:** `feature/domain-model` · **Database:** `its` (development), `its_test` (disposable, tests) · **Migration:** `2b1be329ef51` · **Date:** 2026-12-11

## 1. Objective

Create the PostgreSQL persistence foundation that the later application services
(Step 7+) will build on:
- a curriculum catalog (subjects, grades, learning outcomes);
- a Knowledge Graph store that is compatible with the frontend's **V2GraphSave** contract.

PostgreSQL itself enforces structural integrity wherever a constraint can express it,
so a bug in a future service cannot store an inconsistent graph.

Out of scope for this step (as instructed):
- the SaveDraft API and workflows;
- authentication and authorization;
- the Edge Gateway;
- Valkey caching;
- Celery;
- Neo4j publication;
- LLM and GNN features.

## 2. Starting point

| Item | State before Step 6 |
|---|---|
| Branch | `feature/domain-model` at `07e4d05`: FastAPI skeleton, Docker Compose (PostgreSQL 16, Neo4j 5, Valkey 8), CI (ruff + pytest) |
| `app/core/db.py` | Engine with `pool_pre_ping`, `SessionLocal`, empty `Base`, `get_session` |
| Alembic | Configured (URL from settings), **no migrations** |
| Database `its` | Empty (no tables) |
| Tests | 1 (`/healthz`) |
| PoC | `poc/kg-draft-crud` (commit `0579f5c`, database `its_poc`). **Not merged.** Its findings were reused as design input, and its code was not copied |

What the PoC taught us, and what this step therefore does:
1. The V2 graph is generic: 18 node kinds and 23 relationship kinds, frontend UUIDs, and
   JSON `properties` and `source_refs`. So there is one node table and one edge table, never a table per kind.
2. Layout (positions and viewport) must be separate from semantic content, so that
   moving a node does not create a new version.
3. An `edit_revision` counter on the draft is the concurrency token, distinct from
   the semantic version number.
4. Composite foreign keys keep an edge inside its own snapshot.

## 3. Curriculum ownership model (approved 2026-12-11)

The original roadmap proposed `Subject → Grade → SLO`, with one KG per subject. The PoC
attached a KG to a `curriculum` row such as `curriculum-math-06` (*maths, grade 6*), which
would have split cross-grade prerequisites across graphs. V2GraphSave distinguishes
`Subject`, `GradeLevel` and `GradeSubject` (`GradeLevel -HAS_OFFERING-> GradeSubject
-FOR_SUBJECT-> Subject`). The roadmap's `grades(subject_id, level)` row is therefore a
*GradeSubject* (a subject offered at a grade), not a GradeLevel.

These decisions were confirmed with you before implementation:

| Decision | Chosen | Why |
|---|---|---|
| Catalog shape | `subjects` + `grade_levels` + `grade_subjects` (unique subject × grade) + `slos → grade_subjects` | Follows the V2 ontology. "Grade 6" exists once and is shared by all subjects |
| KG owner | `kg_drafts.subject_id → subjects`. **Several drafts per subject are allowed** | One graph spans all grades of a subject, so *Grade 6 Fractions → Grade 7 Ratios → Grade 8 Algebra* lives in one graph. Which draft is "the official one" is decided by publication later |
| Separate curriculum ownership table | **Not created** | The subject is the owner. A `curricula` table (a curriculum framework or edition) can be added later above `subjects` without changing the KG tables |
| PoC `?curriculum_id=` on create | Becomes a subject reference in the Step 7 API (the exact parameter is to be designed then) | `curriculum_id` in the PoC meant subject × grade, which this model replaces |

**Catalog identities are separate from graph identities.** An `SLO` node in a graph
has the frontend's UUID and may describe its catalog SLO in `properties` (for example
`{"slo_code": "M6-FR-01"}`). There is no foreign key from `kg_nodes` to `slos`:
- most node kinds (Topic, ContentItem, …) have no catalog table;
- a draft graph may contain proposed SLOs that are not in the catalog yet.

## 4. Table inventory

| Table | Purpose | Mutability |
|---|---|---|
| `subjects` | School subjects | Reference data |
| `grade_levels` | Grades, shared by all subjects | Reference data |
| `grade_subjects` | A subject offered at a grade (V2 `GradeSubject`) | Reference data |
| `slos` | Student Learning Outcomes of a grade offering | Reference data |
| `kg_drafts` | The stable identity of one editable KG of a subject | Mutable (revision, title, current version) |
| `kg_versions` | Immutable semantic snapshot v1, v2, … | **Immutable** except `status` (trigger) |
| `kg_nodes` | Typed nodes of a snapshot | **Append-only** (trigger) |
| `kg_edges` | Typed relationships of a snapshot | **Append-only** (trigger) |
| `kg_layouts` | Current viewport of a draft (one per draft) | Mutable |
| `kg_node_positions` | Current node positions in that layout | Mutable |
| `kg_edit_history` | One row per accepted edit (what each revision produced) | **Append-only** (trigger) |

## 5. Columns and types

Every `id` is `uuid`, generated by the database with `gen_random_uuid()` and also by
the ORM (`uuid.uuid4`). Every `created_at` is `timestamptz NOT NULL DEFAULT now()`.

| Table | Columns |
|---|---|
| `subjects` | `id uuid`, `code varchar(32)`, `name text`, `created_at` |
| `grade_levels` | `id uuid`, `level integer`, `name text`, `created_at` |
| `grade_subjects` | `id uuid`, `subject_id uuid`, `grade_level_id uuid`, `created_at` |
| `slos` | `id uuid`, `grade_subject_id uuid`, `code varchar(64)`, `title text`, `bloom_level varchar(16) NULL`, `created_at` |
| `kg_drafts` | `id uuid`, `subject_id uuid`, `title text NULL`, `schema_version int DEFAULT 2`, `edit_revision int DEFAULT 0`, `current_version_id uuid NULL`, `created_by varchar(64)`, `updated_by varchar(64)`, `created_at`, `updated_at timestamptz`, `deleted_at timestamptz NULL` |
| `kg_versions` | `id uuid`, `draft_id uuid`, `number int`, `based_on_version_id uuid NULL`, `schema_version int DEFAULT 2`, `content_hash varchar(64)`, `status varchar(16) DEFAULT 'draft'`, `created_by varchar(64)`, `created_at` |
| `kg_nodes` | `version_id uuid`, `node_id uuid`, `ordinal int`, `kind varchar(32)`, `properties jsonb DEFAULT '{}'`, `source_refs jsonb DEFAULT '[]'` |
| `kg_edges` | `version_id uuid`, `edge_id uuid`, `ordinal int`, `source_id uuid`, `target_id uuid`, `kind varchar(32)`, `properties jsonb DEFAULT '{}'`, `source_refs jsonb DEFAULT '[]'` |
| `kg_layouts` | `id uuid`, `draft_id uuid`, `version_id uuid`, `viewport_x float8`, `viewport_y float8`, `zoom float8`, `updated_at timestamptz` |
| `kg_node_positions` | `layout_id uuid`, `node_id uuid`, `version_id uuid`, `x float8`, `y float8` |
| `kg_edit_history` | `id uuid`, `draft_id uuid`, `edit_revision int`, `version_id uuid`, `change_type varchar(16)`, `title_snapshot text NULL`, `layout_snapshot jsonb`, `edited_by varchar(64)`, `created_at` |

All columns are `NOT NULL` unless marked `NULL`.

- `ordinal` keeps the order of the submitted `nodes` and `edges` arrays, so a graph is
  returned exactly as it was saved.
- `created_by`, `updated_by` and `edited_by` are actor identifiers without a foreign key,
  because there is no users table until authentication is designed (see §21).

## 6. Primary and foreign keys

| Table | Primary key | Foreign keys (ON DELETE) |
|---|---|---|
| `subjects` | `id` | — |
| `grade_levels` | `id` | — |
| `grade_subjects` | `id` | `subject_id → subjects` (RESTRICT), `grade_level_id → grade_levels` (RESTRICT) |
| `slos` | `id` | `grade_subject_id → grade_subjects` (RESTRICT) |
| `kg_drafts` | `id` | `subject_id → subjects` (RESTRICT); **`(id, current_version_id) → kg_versions(draft_id, id)`** (RESTRICT) |
| `kg_versions` | `id` | `draft_id → kg_drafts` (RESTRICT); **`(draft_id, based_on_version_id) → kg_versions(draft_id, id)`** (RESTRICT) |
| `kg_nodes` | **`(version_id, node_id)`** | `version_id → kg_versions` (RESTRICT) |
| `kg_edges` | **`(version_id, edge_id)`** | `version_id → kg_versions`; **`(version_id, source_id)` and `(version_id, target_id)` → `kg_nodes(version_id, node_id)`** (RESTRICT) |
| `kg_layouts` | `id` | **`(draft_id, version_id) → kg_drafts(id, current_version_id)`** (ON UPDATE CASCADE, ON DELETE CASCADE) |
| `kg_node_positions` | **`(layout_id, node_id)`** | **`(layout_id, version_id) → kg_layouts(id, version_id)`** (ON UPDATE CASCADE, ON DELETE CASCADE); **`(version_id, node_id) → kg_nodes`** (RESTRICT) |
| `kg_edit_history` | `id` | **`(draft_id, version_id) → kg_versions(draft_id, id)`** (RESTRICT) |

The **composite** foreign keys (bold) are what make cross-draft and cross-version
mistakes impossible:
- **Current and previous version:** a draft's current version, and a version's previous
  version, must belong to the **same draft**.
- **Edges:** an edge can only connect nodes of **its own version**.
- **Layout:** a layout always describes the draft's **current** version. Each position must be a node of that version.
- **Edit history:** a history row can only reference a version of its own draft.

## 7. Unique and check constraints

| Table | Unique | Check |
|---|---|---|
| `subjects` | `code` | code and name not blank |
| `grade_levels` | `level` | `level >= 0`, name not blank |
| `grade_subjects` | `(subject_id, grade_level_id)` | — |
| `slos` | `(grade_subject_id, code)` | code and title not blank; `bloom_level` NULL or one of `remember, understand, apply, analyze, evaluate, create` |
| `kg_drafts` | `(id, current_version_id)` (FK target) | `edit_revision >= 0`; `schema_version >= 1`; title NULL or ≥ 1 character (contract `minLength: 1`); `current_version_id` set ⇒ `edit_revision >= 1` |
| `kg_versions` | `(draft_id, number)`, `(draft_id, id)` (FK target) | `number >= 1`; `status IN (draft, in_review, approved, published)`; `content_hash` is 64 lowercase hex characters (SHA-256); not based on itself; v1 has no base |
| `kg_nodes` | `(version_id, ordinal)` | `kind` ∈ 18 V2 kinds; `properties` is a JSON object; `source_refs` is a JSON array **of objects**; `ordinal >= 0` |
| `kg_edges` | `(version_id, ordinal)` | `kind` ∈ 23 V2 kinds; same JSON checks; **`PREREQUISITE_FOR` cannot be a self-loop** |
| `kg_layouts` | `draft_id` (one layout per draft), `(id, version_id)` | `viewport_x` and `viewport_y` finite; `zoom` finite and `> 0` |
| `kg_node_positions` | — (PK) | `x` and `y` finite |
| `kg_edit_history` | `(draft_id, edit_revision)` | `edit_revision >= 1`; `change_type IN (created, content, presentation, none)`; title NULL or ≥ 1 character; `layout_snapshot` is an object |

Details worth knowing:
- **Finite numbers.** PostgreSQL `float8` accepts `NaN` and `±Infinity`, and treats `NaN` as
  larger than every number, so `zoom > 0` alone would accept `NaN`. The checks exclude
  these values explicitly (tested).
- **JSON arrays of objects.** These are checked with
  `jsonb_path_exists(source_refs, '$[*] ? (@.type() != "object")')`, which is immutable and therefore allowed in a CHECK.
- **Self-loops and duplicates.** Only the approved policy is enforced: *a node is not its
  own prerequisite*. Other kinds have no approved self-loop or duplicate policy, so they
  are not restricted (tested both ways). Cycle detection for `PREREQUISITE_FOR` cannot be a
  CHECK constraint. It belongs to graph validation in the domain layer (Step 7+).
- **Lists are literal.** The kinds, statuses and Bloom levels are strings with CHECK
  constraints (not PostgreSQL `ENUM` types), so adding a value later is one small `ALTER` in a migration.

**Triggers** (in the migration; not visible to SQLAlchemy):
- `kg_nodes`, `kg_edges` and `kg_edit_history` reject every `UPDATE` and `DELETE`.
- `kg_versions` rejects `DELETE`, and any `UPDATE` other than `status`.

## 8. Entity Relationship Diagram

```mermaid
erDiagram
  subjects ||--o{ grade_subjects : "offered at"
  grade_levels ||--o{ grade_subjects : "offers"
  grade_subjects ||--o{ slos : "has"
  subjects ||--o{ kg_drafts : "owns"
  kg_drafts ||--o{ kg_versions : "has versions"
  kg_drafts |o--o| kg_versions : "current_version"
  kg_versions |o--o{ kg_versions : "based_on"
  kg_versions ||--o{ kg_nodes : "contains"
  kg_versions ||--o{ kg_edges : "contains"
  kg_nodes ||--o{ kg_edges : "source"
  kg_nodes ||--o{ kg_edges : "target"
  kg_drafts ||--o| kg_layouts : "current layout"
  kg_layouts ||--o{ kg_node_positions : "positions"
  kg_nodes ||--o{ kg_node_positions : "placed"
  kg_drafts ||--o{ kg_edit_history : "accepted edits"
  kg_versions ||--o{ kg_edit_history : "content at revision"

  subjects { uuid id PK; varchar code UK; text name }
  grade_levels { uuid id PK; int level UK; text name }
  grade_subjects { uuid id PK; uuid subject_id FK; uuid grade_level_id FK }
  slos { uuid id PK; uuid grade_subject_id FK; varchar code; text title; varchar bloom_level }
  kg_drafts { uuid id PK; uuid subject_id FK; text title; int edit_revision; uuid current_version_id FK; timestamptz deleted_at }
  kg_versions { uuid id PK; uuid draft_id FK; int number; uuid based_on_version_id FK; varchar content_hash; varchar status }
  kg_nodes { uuid version_id PK; uuid node_id PK; varchar kind; jsonb properties; jsonb source_refs }
  kg_edges { uuid version_id PK; uuid edge_id PK; uuid source_id FK; uuid target_id FK; varchar kind; jsonb properties }
  kg_layouts { uuid id PK; uuid draft_id UK; uuid version_id FK; float8 zoom }
  kg_node_positions { uuid layout_id PK; uuid node_id PK; uuid version_id FK; float8 x; float8 y }
  kg_edit_history { uuid id PK; uuid draft_id FK; int edit_revision; uuid version_id FK; varchar change_type; jsonb layout_snapshot }
```

## 9. Cardinalities

| Relationship | Cardinality |
|---|---|
| Subject → grade offerings | 1 : 0..n (one per grade level) |
| Grade level → grade offerings | 1 : 0..n (one per subject) |
| Grade offering → SLOs | 1 : 0..n (codes unique within the offering) |
| Subject → KG drafts | 1 : 0..n (several drafts allowed) |
| Draft → versions | 1 : 0..n (numbers 1, 2, … unique per draft) |
| Draft → current version | 0..1 (NULL until the first save) |
| Version → previous version | 0..1, same draft |
| Version → nodes / edges | 1 : 0..n (an empty graph is valid) |
| Draft → layout | 0..1 |
| Layout → positions | 1 : 0..n (a node may have no position) |
| Draft → edit history | 1 : 0..n (revisions unique per draft) |

## 10. Deletion policies

| What is deleted | Effect | Why |
|---|---|---|
| A subject, grade level or grade offering that is still referenced | **Rejected** (RESTRICT) | Removing catalog data must never delete graphs or history |
| A KG draft with versions | **Rejected** (RESTRICT). Drafts are soft-deleted with `deleted_at` | History is permanent |
| A version, node, edge or history row | **Rejected** (trigger and RESTRICT) | Immutable history |
| A draft without versions | Allowed. Its layout is removed (CASCADE) | A never-saved draft has no history |
| A layout | Its positions are removed (CASCADE) | Positions are part of the mutable presentation |

`TRUNCATE` is a table-level operation that bypasses row triggers. It is used only on test
databases and never by the application.

## 11. V2GraphSave compatibility

| V2GraphSave | Stored in |
|---|---|
| `schema_version` (const 2) | `kg_drafts.schema_version` (current) and `kg_versions.schema_version` (fixed for that snapshot) |
| `expected_edit_revision` | Compared with `kg_drafts.edit_revision` (see §13) |
| `title` (string ≥ 1 or null) | `kg_drafts.title`, and `kg_edit_history.title_snapshot` |
| `content.nodes[]` `{id, kind, properties, source_refs}` | `kg_nodes` (`node_id`, `kind`, JSONB columns, `ordinal` = array index) |
| `content.edges[]` `{id, source, target, kind, properties, source_refs}` | `kg_edges` |
| `layout.positions{uuid: {x, y}}` | `kg_node_positions` |
| `layout.viewport{x, y, zoom}` | `kg_layouts.viewport_x`, `viewport_y`, `zoom` |

Nothing outside the contract is required from the frontend. The roadmap's edge fields
`made_by` (who or what proposed an edge: a teacher, an LLM, a GNN) and `confidence` were **not**
added as columns. The contract has no such fields, so they would always be empty or need
invented defaults. Until they are part of the contract, that information fits in
`kg_edges.properties` (for example `{"made_by": "llm", "confidence": 0.82}`). Columns can be
added once the LLM and GNN steps define them (see §21).

## 12. Semantic content vs visual layout

**What:**
- **Semantic content** (nodes, edges, kinds, properties, source_refs) is stored per
  immutable version.
- **Layout** (positions and viewport) is stored once per draft, in `kg_layouts` and
  `kg_node_positions`, and can be changed freely.

**Why:** moving a node or zooming changes nothing about the curriculum's meaning, so it
must not create a new version (tested: `test_layout_only_change_needs_no_new_version`).

**How the database keeps them consistent:**
- The layout's `(draft_id, version_id)` must equal the draft's `(id, current_version_id)`.
- Each position's `(version_id, node_id)` must be a node of that version.
- When a save moves the draft to a new version, the layout and position rows follow automatically
  (ON UPDATE CASCADE). The node check then fails if a positioned node was deleted. So
  the save must remove stale positions first, which keeps the layout from referring to
  nodes that no longer exist (tested: `test_moving_the_draft_to_a_new_version_carries_the_layout_along`).

**Normalized rows vs one JSONB column** (you chose normalized):

| | Normalized (`kg_layouts` + `kg_node_positions`) | JSONB (`kg_layouts.positions`) |
|---|---|---|
| Position → node integrity | **Enforced by PostgreSQL** (composite FK) | Application only |
| Finite x/y | CHECK per column | Needs a complex jsonpath CHECK |
| Saving a layout | Rewrite up to N small rows | Overwrite one value |
| Reading | Join two tables | One row |

For editor-sized graphs (hundreds of nodes) the row-rewrite cost is negligible, and
database-enforced integrity was the deciding factor. Historical layouts, which are immutable
copies, are stored as JSONB in `kg_edit_history.layout_snapshot`.

## 13. Edit revision vs semantic version

| Concept | Column | Changes when |
|---|---|---|
| Stable identity | `kg_drafts.id` | Never |
| Edit revision (concurrency token) | `kg_drafts.edit_revision` | Every accepted save (+1). Starts at 0 |
| Semantic version | `kg_versions.number` / `kg_drafts.current_version_id` | Only when nodes or edges change |
| Visual layout | `kg_layouts`, `kg_node_positions` | Whenever the user moves or zooms |
| Accepted-edit history | `kg_edit_history` (one row per revision) | Every accepted save |

**Lifecycle status** (`draft`, `in_review`, `approved`, `published`) lives **only on
`kg_versions`**: what is reviewed, approved and published is one specific immutable
snapshot. The draft carries no status, to avoid two copies of the same state that could
drift apart. A draft's status is its current version's status, and soft deletion is
`deleted_at`. `status` is the only column of a version that may change.

**Optimistic concurrency (supported, implemented in Step 7):** in one transaction, a save runs

```sql
UPDATE kg_drafts SET edit_revision = edit_revision + 1, ...
WHERE id = :draft_id AND edit_revision = :expected AND deleted_at IS NULL
RETURNING edit_revision;          -- no row => 409 conflict, nothing written
```

then inserts the new version, nodes and edges (if the content changed), updates the layout,
and inserts `kg_edit_history (draft_id, edit_revision, …)`. The unique
`(draft_id, edit_revision)` is a second safety net: two saves can never both
record the same revision. Tested: `test_compare_and_swap_on_edit_revision`.

**Reconstructing the state at revision n:**
1. Find the `kg_edit_history` row with `draft_id = :d AND edit_revision = n`.
2. Read the content from `kg_nodes` and `kg_edges` of its `version_id`.
3. Read the title from `title_snapshot` and the layout from `layout_snapshot`.

## 14. SQLAlchemy model structure

```text
services/api/app/
├── core/db.py                 engine, SessionLocal, Base (naming convention), get_session, session_scope
└── domain_model/
    ├── vocabulary.py          NodeKind, RelationshipKind, BloomLevel, VersionStatus, ChangeType (pure Python)
    └── models.py              Subject, GradeLevel, GradeSubject, SLO, KGDraft, KGVersion,
                               KGNode, KGEdge, KGLayout, KGNodePosition, KGEditHistory
```

The models use:
- SQLAlchemy 2.0 `Mapped[...]` and `mapped_column`;
- reusable `Annotated` column types: `UUIDPk`, `CreatedAt`, `UpdatedAt`, `ActorId`, `JsonObject`, `JsonObjectList`;
- CHECK helpers `one_of`, `not_blank`, `finite`, `json_object` and `json_object_array`.

(Step 7 moved these shared column types and helpers unchanged to `app/core/columns.py`, so that the audit and notifications modules do not depend on `domain_model`.)

**Naming convention.** `Base.metadata` uses the agreed naming convention (`pk_`, `fk_`, `uq_`,
`ck_`, `ix_`). Where the convention would give two constraints the same name (composite
keys that share their first column), the model names them explicitly. A test asserts that
every name is unique and at most 63 characters long.

**Layering.** `models.py` contains persistence models only. Framework-independent
business entities (Step 7) will live in their own modules, will not inherit from `Base`,
and will share only `vocabulary.py`. No ORM `relationship()`s are defined yet: the
repositories in Step 7 will decide which navigations they need.

**Sessions.**
- `get_session()` is the FastAPI dependency: one session per request, closed afterwards. It never commits.
- `session_scope()` opens a session and one transaction: COMMIT on success, ROLLBACK on error.
- The URL always comes from `settings.database_url` (`DATABASE_URL` in `.env`).

## 15. Alembic migration flow

1. `migrations/env.py` imports `app.domain_model.models`, so every table is on
   `Base.metadata`. The URL comes from the same settings as the app. Tests can pass another URL through `config.attributes["database_url"]`.
2. `uv run alembic revision --autogenerate -m "domain model tables"` produced `2b1be329ef51`.
   The output was reviewed by hand: 11 tables, no drops, no unrelated changes.
3. Two hand adjustments were needed:
   - **Circular reference.** Autogenerate put `fk_kg_drafts_current_version` inside `CREATE TABLE kg_drafts`,
     which fails because `kg_versions` doesn't exist yet. It is now created with
     `op.create_foreign_key` after both tables, and dropped first on downgrade.
   - **Immutability triggers and functions** were added (autogenerate cannot see them).
4. The CHECK value lists in the migration are literal copies, so the migration never changes when
   Python code changes.

**Downgrade data loss:** `downgrade` drops every Step 6 table, with all catalog,
graph and history data. Never run it on a database whose data you need. It was exercised
only on `its_test`.

## 16. Migration verification

| Check | Where | Result |
|---|---|---|
| `alembic upgrade head` | `its_test` | ok |
| `alembic downgrade -1` | `its_test` | ok, all tables, triggers and functions removed |
| `alembic upgrade head` again | `its_test` | ok |
| `alembic check` after re-upgrade | `its_test` | "No new upgrade operations detected" |
| `alembic upgrade head` | **`its`** (verified target before running) | ok, `alembic current` = `2b1be329ef51 (head)` |
| `\dt`, `\d kg_drafts`, `\d kg_versions`, `\d kg_nodes`, `\d kg_edges`, `\d kg_layouts`, `\d kg_node_positions` | `its` | 11 tables plus `alembic_version`; all constraints, FKs and triggers present as in §6 and §7 |
| Constraint count in `its` | `pg_constraint` | 12 PK, 15 FK, 12 UNIQUE, 35 CHECK |
| Automated reversibility test | `its_test` | `test_upgrade_downgrade_upgrade_restores_the_exact_schema` passes. After downgrade to base and back, `compare_metadata` reports no difference |

`its_poc` (the PoC database) was not touched. It is still at `kg_draft_v2_0002`.

## 17. Automated tests

| Command | Result (2026-12-11) |
|---|---|
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 20 files already formatted |
| `uv run pytest -q` (CI; no database) | **11 passed**, 39 deselected |
| `uv run pytest -m integration -q` (`its_test`) | **39 passed**, 11 deselected |
| `uv run alembic current` / `heads` | `2b1be329ef51 (head)` / `2b1be329ef51 (head)` |
| `uv run alembic check` | No new upgrade operations detected |

The only warning comes from a third-party library: Starlette deprecates `httpx` in its `TestClient`.

| File | Runs in | Covers |
|---|---|---|
| `tests/test_health.py` | CI | `/healthz` (unchanged) |
| `tests/domain_model/test_models.py` | CI | Tables registered; vocabularies equal the V2 enums; kind CHECKs list every kind; naming convention (named, unique, ≤ 63 characters); composite PKs and FKs; RESTRICT deletion policy; layout separate from nodes; per-draft uniqueness; `use_alter` on the circular FK |
| `tests/domain_model/test_constraints.py` | PostgreSQL | Valid catalog through the ORM (timezone-aware, DB-generated timestamps); duplicate subject code; blank code; grade offering uniqueness and grade sharing; SLO code uniqueness and Bloom check; invalid FKs; catalog deletion blocked by graph history; draft defaults; invalid revision, title and schema version; version number unique and positive; invalid status and hash; version references stay in one draft; versions immutable except status; duplicate node and edge ids; **same node UUID across versions**; **edge endpoint from another version rejected**; invalid kinds; self-loop policy only for `PREREQUISITE_FOR`; invalid JSONB (5 cases) and valid JSONB round-trip; append-only snapshots; zoom 0, −1, NaN and ∞ rejected; one layout per draft and only for its current version; positions finite and only for nodes of the layout's version; layout-only change creates no version; the layout follows a version switch; edit-history uniqueness and change types, same draft, append-only; compare-and-swap; transaction rollback |
| `tests/domain_model/test_migration.py` | PostgreSQL | upgrade → downgrade base → upgrade; tables and triggers removed and restored; schema identical to the metadata |

The constraint tests assert the **name of the constraint** that rejected the statement, not
just that "something failed". Every test runs in a transaction that is rolled back.

## 18. PowerShell commands

```powershell
# Services (no -v: never delete volumes)
docker compose up -d

# Migrations on the development database (DATABASE_URL -> its)
uv run alembic current
uv run alembic heads
uv run alembic upgrade head
uv run alembic check

# Inspect the schema
docker exec -it its-postgres psql -U its -d its -c "\dt"
docker exec -it its-postgres psql -U its -d its -c "\d kg_drafts"
docker exec -it its-postgres psql -U its -d its -c "\d kg_versions"
docker exec -it its-postgres psql -U its -d its -c "\d kg_nodes"
docker exec -it its-postgres psql -U its -d its -c "\d kg_edges"
docker exec -it its-postgres psql -U its -d its -c "\d kg_layouts"
docker exec -it its-postgres psql -U its -d its -c "\d kg_node_positions"
docker exec -it its-postgres psql -U its -d its -c "\d kg_edit_history"

# One-time: the disposable test database
docker exec its-postgres psql -U its -d postgres -c "CREATE DATABASE its_test"

# Tests
uv run ruff format --check .
uv run ruff check .
uv run pytest -q                      # CI suite, no database
uv run pytest -m integration -q       # PostgreSQL tests on its_test (never its)

# Manual reversibility check on its_test only (process-scoped URL override)
$env:DATABASE_URL = "postgresql+psycopg://its:<password>@127.0.0.1:5432/its_test"
uv run alembic upgrade head
uv run alembic downgrade -1
uv run alembic upgrade head
Remove-Item Env:DATABASE_URL
```

## 19. pgAdmin verification queries

```sql
-- Tables and row counts
SELECT relname AS table_name, n_live_tup AS rows
FROM pg_stat_user_tables ORDER BY relname;

-- All constraints of the Step 6 tables, by type
SELECT conrelid::regclass AS table_name, conname,
       CASE contype WHEN 'p' THEN 'PRIMARY KEY' WHEN 'f' THEN 'FOREIGN KEY'
                    WHEN 'u' THEN 'UNIQUE' WHEN 'c' THEN 'CHECK' END AS type,
       pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE connamespace = 'public'::regnamespace
ORDER BY conrelid::regclass::text, contype, conname;

-- Foreign keys with their ON UPDATE / ON DELETE actions
SELECT conrelid::regclass AS table_name, conname, confrelid::regclass AS references,
       confupdtype AS on_update, confdeltype AS on_delete   -- a=no action r=restrict c=cascade
FROM pg_constraint WHERE contype = 'f' AND connamespace = 'public'::regnamespace
ORDER BY 1, 2;

-- Immutability triggers
SELECT tgrelid::regclass AS table_name, tgname, pg_get_triggerdef(oid) AS definition
FROM pg_trigger WHERE NOT tgisinternal ORDER BY 1;

-- Indexes
SELECT tablename, indexname, indexdef FROM pg_indexes
WHERE schemaname = 'public' ORDER BY tablename, indexname;

-- Migration state
SELECT version_num FROM alembic_version;
```

## 20. Files created or modified

| File | Change |
|---|---|
| `services/api/app/core/db.py` | Modified: naming convention on `Base.metadata`, docstrings, `session_scope()` (explicit transaction). The engine (`pool_pre_ping`), `SessionLocal` and `get_session` are kept |
| `services/api/app/domain_model/vocabulary.py` | **New:** controlled vocabularies (pure Python) |
| `services/api/app/domain_model/models.py` | **New:** 11 persistence models |
| `migrations/env.py` | Modified: imports the models; optional URL override for tests |
| `migrations/versions/2b1be329ef51_domain_model_tables.py` | **New:** the Step 6 migration |
| `pyproject.toml` | Modified: `integration` marker; the default run deselects it (CI unchanged) |
| `tests/__init__.py`, `tests/domain_model/__init__.py` | **New:** package markers, so test helpers can be imported |
| `tests/domain_model/conftest.py` | **New:** `its_test` fixtures (name guard, rollback per test, data builders) |
| `tests/domain_model/test_models.py` | **New:** metadata tests (CI) |
| `tests/domain_model/test_constraints.py` | **New:** PostgreSQL constraint tests |
| `tests/domain_model/test_migration.py` | **New:** reversibility test |
| `docs/STEP_06_DOMAIN_MODEL.md` | **New:** this document |

Unchanged: `main.py` (health checks), `config.py`, `cache.py`, `neo4j.py`, Docker Compose and CI.
No dependency was added (`uv lock --check` passes).

## 21. Open decisions

| # | Topic | Current state | Decide by |
|---|---|---|---|
| 1 | Is an SLO code unique **globally** or within its grade offering? | Within its grade offering: `UNIQUE (grade_subject_id, code)` | Before importing real SLO data |
| 2 | `made_by` and `confidence` on edges | Not columns. They can go in `properties` until the contract defines them | LLM/GNN steps |
| 3 | Actor columns (`created_by`, …) | `varchar(64)`, no FK | When authentication and users are designed |
| 4 | Linking graph SLO nodes to catalog SLOs | No FK. The recommended convention is `properties.slo_code` | Step 7 (import/export design) |
| 5 | At most one `published` version per draft, or per subject? | Not constrained | Publication workflow design |
| 6 | Endpoint-kind rules per relationship (for example `HAS_SLO → SLO`), duplicate and other self-loop policies | Not enforced (no approved ontology). Belongs in domain validation | Ontology approval |
| 7 | Does a save that changes nothing increment the revision? | Schema supports both (`change_type = 'none'`) | Step 7 SaveDraft |
| 8 | A `curricula` table above `subjects` (framework or edition) | Not created | When more than one curriculum framework must coexist |
| 9 | `grade_levels.level` range | Only `>= 0` (no invented upper bound) | Catalog owners |

## 22. Readiness for Step 7

Ready:
- The schema is applied to `its` and verified directly in PostgreSQL.
- It is reversible, with no drift (`alembic check`).
- It is covered by 39 PostgreSQL tests and 11 CI tests.
- It already supports everything the SaveDraft workflow needs:
  - atomic compare-and-swap on `edit_revision`;
  - immutable versions with same-draft lineage;
  - stable node UUIDs across versions;
  - a separate layout that follows the current version;
  - per-revision history.

Step 7 builds on it:
- framework-independent domain entities and validation (including `PREREQUISITE_FOR`
  cycle detection);
- repositories over these models;
- the V2GraphSave API with the subject-scoped create.
