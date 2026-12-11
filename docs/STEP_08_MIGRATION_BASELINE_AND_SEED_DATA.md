# Step 8 — Migration baseline and development seed data

Branch: `feature/domain-model` · Database: `its` (development) · Migration head: `ce57797529e6`

## 1. Task 8 objective

Task 8 has two parts:

- **Part A, migration baseline.** The roadmap proposed squashing the Task 6 and Task 7
  migrations into one initial migration, `0001_domain_model.py`. This step assessed
  whether that is safe. Because both migrations are already merged into `main`, the
  approved decision is **not to squash** (section 4). Readable migration file names are
  adopted for every future migration instead.
- **Part B, development seed data.** A repeatable, idempotent and explicitly invoked
  script loads a sample curriculum and builds a demonstration Knowledge Graph using the
  real Task 6 tables. The sample is the full Cambridge Primary Science 0097 framework,
  converted to JSON.

## 2. Relationship with Tasks 6 and 7

| Task | Delivered | Used by Task 8 |
|---|---|---|
| 6 | Curriculum catalog (`subjects`, `grade_levels`, `grade_subjects`, `slos`) and V2-compatible KG persistence (`kg_drafts`, `kg_versions`, `kg_nodes`, `kg_edges`, `kg_layouts`, `kg_node_positions`, `kg_edit_history`) | The seed writes every one of these tables |
| 7 | `reviews`, `audit_log`, `outbox_events`, `jobs`, `notifications` | Not written by the seed (no reviews, audit, events or jobs are invented) |

Task 8 changes no table, constraint, index, function or trigger. `alembic check` reports
no differences.

## 3. Original migration history

```mermaid
graph LR
  base((base)) --> A["2b1be329ef51<br/>domain_model_tables<br/>(Task 6, PR #4)"]
  A --> B["ce57797529e6<br/>reviews_audit_outbox_jobs_notifications<br/>(Task 7, PR #5, head)"]
```

| Revision | File | Content |
|---|---|---|
| `2b1be329ef51` | `migrations/versions/2b1be329ef51_domain_model_tables.py` | 11 Task 6 tables, the circular draft→version FK, and append-only / immutability triggers |
| `ce57797529e6` | `migrations/versions/ce57797529e6_reviews_audit_outbox_jobs_notifications.py` | 5 Task 7 tables, 6 indexes, audit append-only and TRUNCATE triggers, `jobs.updated_at` trigger |

## 4. Migration consolidation safety assessment

The roadmap's squash assumes the migrations were never applied outside one local
environment. This was checked rather than assumed:

| Question | Finding (2026-12-11) |
|---|---|
| Committed? | Yes: `fe6f691` (Task 6) and `3dc1b05` (Task 7) |
| Pushed? | Yes: `origin/feature/domain-model` contains both |
| Merged? | **Yes.** `origin/main` contains both (merge commits of PR #4 and PR #5) |
| Applied by another developer? | Not knowable from the repository. Anyone who pulled `main` and ran `alembic upgrade head` has `ce57797529e6` in their database |
| Deployed to a shared environment? | No deployment pipeline exists (CI only lints and tests), but this cannot be proven from the repository |
| Important data in `its`? | No: 0 rows in every table before seeding |
| Other migrations depending on these ids? | None yet; every future migration would chain onto `ce57797529e6` |

**Decision (approved by the project owner): keep the history, do not squash.**
Rewriting `main`'s migration history would leave every database already stamped
`ce57797529e6` pointing at a revision that no longer exists. Alembic would then fail
with "Can't locate revision", and the fix would mean manual stamping or a database reset
on every machine. Two migrations are not a maintenance burden, so the squash offers
nothing that outweighs that risk.

What was done instead:

- The readable file-name convention is configured for all future migrations (section 6).
- `tests/domain_model/test_migration_history.py` pins the shared history: it requires
  exactly one head, a linear chain that starts with `2b1be329ef51 → ce57797529e6`, and
  file names of the form `<revision>_<slug>.py`. An accidental rewrite fails CI.

If a squash is wanted later, the safe procedure is to do it before the next merge, in
agreement with every developer: back up, write `0001` on an empty scratch database,
compare the schemas, then reset or re-stamp each database after verifying its schema.
It was not done here.

## 5. Database backup procedure

No destructive operation was performed, but a backup was taken before the first write
to `its`:

```powershell
$f = "backups\its_before_task8_seed_$(Get-Date -Format yyyyMMdd_HHmmss).dump"
docker exec its-postgres pg_dump -U its -d its -Fc -f /tmp/its_task8.dump
if ($LASTEXITCODE -ne 0) { throw "pg_dump failed" }
docker cp its-postgres:/tmp/its_task8.dump $f
docker exec its-postgres pg_restore --list /tmp/its_task8.dump   # verify it is readable
docker exec its-postgres rm /tmp/its_task8.dump
```

Result: `backups/its_before_task8_seed_20261211_132011.dump` (47,623 bytes; `pg_restore
--list` shows 17 table-data entries). `backups/` is outside version control: it is
untracked, so never add it with `git add -A` or `git add .`.

Restore (only when that data is needed again):

```powershell
docker cp backups\<file>.dump its-postgres:/tmp/restore.dump
docker exec its-postgres pg_restore -U its -d its --clean --if-exists /tmp/restore.dump
docker exec its-postgres rm /tmp/restore.dump
```

## 6. Final migration revision

- Head: **`ce57797529e6`** (single head, unchanged).
- `alembic.ini` now states the file-name convention explicitly:

  ```ini
  file_template = %%(rev)s_%%(slug)s
  ```

- **Alembic does not generate sequential numbers.** Without `--rev-id` it uses a random
  12-hex-digit id. Future migrations must pass the next number explicitly:

  ```powershell
  uv run alembic revision --autogenerate -m "authentication" --rev-id 0002
  # -> migrations/versions/0002_authentication.py, down_revision = "ce57797529e6"
  ```

  Before choosing the number, check `uv run alembic heads`. Two branches that both
  create `0002` conflict, so the second one must be renumbered before merging.

## 7. Complete database table inventory

Seventeen tables in `its` (sixteen application tables plus `alembic_version`).
`docs/STEP_06_DOMAIN_MODEL.md` §4–6 and `docs/STEP_07_SHARED_OPERATIONAL_MODELS.md` §3–7
list every column and type.

| Table | Task | Primary key | Foreign keys (deletion policy) |
|---|---|---|---|
| `subjects` | 6 | `id` | — |
| `grade_levels` | 6 | `id` | — |
| `grade_subjects` | 6 | `id` | `subject_id`, `grade_level_id` (RESTRICT) |
| `slos` | 6 | `id` | `grade_subject_id` (RESTRICT) |
| `kg_drafts` | 6 | `id` | `subject_id` (RESTRICT); `(id, current_version_id)` → `kg_versions(draft_id, id)` (RESTRICT, created after both tables) |
| `kg_versions` | 6 | `id` | `draft_id` (RESTRICT); `(draft_id, based_on_version_id)` → same draft (RESTRICT) |
| `kg_nodes` | 6 | `(version_id, node_id)` | `version_id` (RESTRICT) |
| `kg_edges` | 6 | `(version_id, edge_id)` | `(version_id, source_id)` and `(version_id, target_id)` → `kg_nodes` (RESTRICT) |
| `kg_layouts` | 6 | `id` | `(draft_id, version_id)` → `kg_drafts(id, current_version_id)` (CASCADE, ON UPDATE CASCADE) |
| `kg_node_positions` | 6 | `(layout_id, node_id)` | layout (CASCADE, ON UPDATE CASCADE); `(version_id, node_id)` → `kg_nodes` (RESTRICT) |
| `kg_edit_history` | 6 | `id` | `(draft_id, version_id)` → `kg_versions` (RESTRICT) |
| `reviews` | 7 | `id` | `version_id` → `kg_versions` (RESTRICT) |
| `audit_log` | 7 | `id` (bigint identity) | — (actor is user, AI agent or system) |
| `outbox_events` | 7 | `id` | — |
| `jobs` | 7 | `id` | — (`result_id` deliberately has no FK) |
| `notifications` | 7 | `id` | — |
| `alembic_version` | — | `version_num` | — |

The roadmap's eleven-table list (`grades`, `edges`, …) is outdated. The approved V2
model above replaced it. There is no `curricula` table: a curriculum exists only as a
`Curriculum` graph node (section 14).

## 8. Preserved constraints and indexes

Nothing was regenerated, so everything is preserved exactly. `alembic check` (metadata
against the live schema) reports *No new upgrade operations detected*. The Task 6 and
Task 7 constraint test suites pass unchanged (90 integration tests in total, section 26).
Highlights:

- **Curriculum:** unique `subjects.code`, `grade_levels.level`, `(subject_id, grade_level_id)`, `(grade_subject_id, code)`; not-blank text; Bloom level enum.
- **Graph:** node and relationship kinds equal to the V2 enums; `(version_id, node_id)` and `(version_id, edge_id)` identities; composite edge-endpoint FKs; `(draft_id, number)` version uniqueness; `edit_revision >= 0`, `saved_if_versioned`; finite positions, positive zoom; JSON object / array-of-objects checks; version status lifecycle; no self-prerequisite.
- **Operational:** review decision and rejection-comment checks, audit actor types, outbox status and `sent_at` consistency, non-negative attempts, job status, notification priority.
- **Indexes:** `ix_reviews_version_id`, `ix_audit_target`, `ix_audit_actor_at`, `ix_jobs_creator_status`, `ix_notifications_inbox`, and the partial `ix_outbox_pending … WHERE status = 'pending'`, plus the Task 6 KG indexes.

## 9. Audit trigger preservation

The Task 7 audit protection is untouched:

| Object | Definition |
|---|---|
| `audit_log_no_change()` | `RAISE EXCEPTION 'audit_log is append-only: % is not allowed', TG_OP USING ERRCODE = 'restrict_violation'` |
| `audit_log_append_only` | `BEFORE UPDATE OR DELETE ON audit_log FOR EACH ROW` |
| `audit_log_no_truncate` | `BEFORE TRUNCATE ON audit_log FOR EACH STATEMENT` (a row trigger never fires on TRUNCATE) |

UPDATE, DELETE and TRUNCATE rejection is tested on every integration run. As documented
in Step 7, this is **not absolute tamper-proofing**: the table owner or a superuser can
disable or drop triggers. Stronger protection requires the application to connect as a
role with only INSERT and SELECT on `audit_log`.

## 10. Migration upgrade flow

```mermaid
graph TD
  U0[alembic upgrade head] --> U1["2b1be329ef51: catalog + KG tables"]
  U1 --> U2["circular FK kg_drafts → kg_versions (op.create_foreign_key)"]
  U2 --> U3["kg_forbid_change(), kg_versions_guard() + 4 triggers"]
  U3 --> U4["ce57797529e6: reviews, audit_log, outbox_events, jobs, notifications + 6 indexes"]
  U4 --> U5["audit_log_no_change() + append-only and no-truncate triggers"]
  U5 --> U6["set_updated_at() + jobs_set_updated_at"]
```

## 11. Migration downgrade flow

Each downgrade removes its triggers first, then its functions, then its indexes and
tables, in reverse order. The circular FK is dropped before its tables.
`tests/domain_model/test_migration.py` proves on `its_test` that:

- `downgrade 2b1be329ef51` removes **only** the Task 7 tables, triggers and functions;
- `downgrade base` removes every table and trigger;
- `upgrade head` restores a schema that `compare_metadata` finds identical, with all
  triggers back.

Downgrades are never run against `its`.

## 12. Seed file structure

```text
ITS-backend/
├── seed/
│   └── curriculum.json          # fixture: Cambridge Primary Science 0097 (311 objectives)
├── services/api/
│   └── seed.py                  # the seed script (explicitly invoked)
└── tests/seed/
    ├── conftest.py              # disposable its_seed_test database
    ├── test_seed_plan.py        # fixture, graph plan and guards (no database, runs in CI)
    └── test_seed_db.py          # real PostgreSQL: creation, idempotency, safety (integration)
```

The tests live in `tests/seed/`, which follows the repository's per-area layout
(`tests/domain_model/`), instead of the roadmap's `tests/integration/`.

### Fixture format

```jsonc
{
  "fixture_version": 1,
  "source":     { "document": "...0097 Curriculum Framework", "version": "1", ... },
  "curriculum": { "key": "cambridge-primary-science-0097", "name": "Cambridge Primary Science",
                  "syllabus_code": "0097",
                  "pathway_stage": { "name": "Cambridge Primary", "typical_ages": "5-11" } },
  "subjects": [ { "code": "SCI", "name": "Science", "grades": [
      { "level": 1, "name": "Stage 1", "strands": [
          { "code": "TWS", "name": "Thinking and Working Scientifically", "substrands": [
              { "code": "TWSp", "name": "Scientific enquiry: purpose and planning", "slos": [
                  { "code": "1TWSp.01", "title": "Ask questions about ...", "page": 14 } ] } ] },
          { "code": "SIC", "name": "Science in Context", "slos": [ ... ] } ] } ] } ],
  "demo_kg": { "seed_key": "cambridge-primary-science-0097-demo", "subject": "SCI",
               "title": "Cambridge Primary Science 0097 (demo)", "edges": [] }
}
```

An SLO may sit directly under a grade, under a strand, or under a sub-strand. An optional
`bloom` must be one of the `BloomLevel` values.

### How the JSON was produced

The text of pages 14–29 of the framework PDF was extracted and parsed by a one-off
converter. The converter is not committed, because it needed a PDF library that is not
a project dependency. The parse was checked as it ran:

- every code's stage digit matches its stage heading;
- every code's prefix matches its strand and sub-strand;
- numbering within each sub-strand has no gaps;
- all 311 codes are unique.

Per-stage counts match the PDF (Stage 1: 35, Stage 2: 44, Stage 3: 51, Stage 4: 63,
Stage 5: 59, Stage 6: 59). Wording is verbatim, including `6Pf.01`, which has no final
full stop in the source. The framework gives no Bloom levels, so none are invented.

## 13. Seed execution flow

```mermaid
flowchart TD
  A[uv run python services/api/seed.py] --> B[load + validate seed/curriculum.json]
  B -->|SeedDataError| X1[exit 1, nothing written]
  B --> C["check APP_ENV ∈ {development, test} and local PostgreSQL host"]
  C -->|SeedRefused| X2[exit 2, nothing written]
  C --> D[build demo graph plan + validate_graph]
  D --> E[BEGIN]
  E --> F[database at the single Alembic head?]
  F -->|no| X3[ROLLBACK, exit 2]
  F --> G[subjects → grade_levels → grade_subjects → slos<br/>INSERT … ON CONFLICT DO NOTHING, then read back]
  G --> H{demo draft id exists?}
  H -->|no| I[draft → version 1 → nodes → edges → current_version + revision 1<br/>→ layout → positions → edit history]
  H -->|yes| J[report its state, change nothing]
  I --> K[COMMIT]
  J --> K
  K --> L[print summary]
  G -. any error .-> R[ROLLBACK, exit 1]
  I -. any error .-> R
```

**Where:** `services/api/seed.py`. The pure functions `parse_fixture`, `build_graph`,
`validate_graph` and `check_environment` need no database. `run_seed` holds the one
transaction (`with session_factory.begin()`, using the application's `SessionLocal`).

## 14. Curriculum ownership model

The Task 6 decisions apply unchanged:

- A **Subject** (`SCI`) is the owner of Knowledge Graphs.
- A **GradeLevel** is shared by all subjects. Cambridge *Stage n* is stored as `level = n`, `name = 'Stage n'`.
- A **GradeSubject** is a subject offered at a grade level, and owns its **SLOs**. The natural key is `(grade_subject_id, code)`.
- A **Curriculum** has no catalog table. It exists only as a graph node, which carries the curriculum key and syllabus code.
- **Strands and sub-strands** have no catalog tables either. They exist as graph `Topic` / `Subtopic` nodes (approved mapping) and as the fixture's grouping.

The catalog identity (UUIDs in `slos`) and the graph identity (`kg_nodes.node_id`) are
deliberately independent. A graph SLO node refers to its catalog SLO through the
natural key `{subject_code, grade_level, code}` in `properties`. An integration test
verifies that every SLO node matches a catalog row with the same statement.

## 15. Sample curriculum hierarchy

| Stage | TWS | Biology | Chemistry | Physics | Earth and Space | Science in Context | SLOs |
|---|---|---|---|---|---|---|---|
| 1 | p, c, a | s, p | m, p, c | f, s, e | p, s | — | 35 |
| 2 | m, p, c, a | s, p, e | m, p, c | f, s, e | p, s | — | 44 |
| 3 | m, p, c, a | s, p, e | m, p, c | f, s, e | p, s | — | 51 |
| 4 | m, p, c, a | s, p, e | m, p, c | f, s, e | p, s | — | 63 |
| 5 | m, p, c, a | s, p, e | m, p, c | f, s, e | p, c, s | — | 59 |
| 6 | m, p, c, a | s, p, e | p, c | f, s, e | p, c, s | — | 59 |

Letters are the sub-strand reporting codes; for example, `TWSp` is *Scientific enquiry:
purpose and planning*. That gives 6 strands per stage (36 Topics) and 89 sub-strands
(Subtopics).

## 16. Demo Knowledge Graph diagram

```mermaid
graph TD
  C["Curriculum<br/>Cambridge Primary Science (0097)"] -- HAS_STAGE --> GS["GradeStage<br/>Cambridge Primary (5-11)"]
  GS -- HAS_GRADE --> GL["GradeLevel × 6<br/>Stage 1 … Stage 6"]
  GL -- HAS_OFFERING --> GSub["GradeSubject × 6<br/>Science, Stage n"]
  GSub -- FOR_SUBJECT --> S["Subject<br/>Science"]
  GL -- HAS_TOPIC --> T["Topic × 36<br/>strand at a stage"]
  T -- FOR_SUBJECT --> S
  T -- HAS_SUBTOPIC --> ST["Subtopic × 89<br/>sub-strand"]
  ST -- HAS_SLO --> SLO["SLO × 311"]
  T -- "HAS_SLO (Science in Context only)" --> SLO
```

| | Count |
|---|---|
| Nodes | **451**: Curriculum 1, GradeStage 1, Subject 1, GradeLevel 6, GradeSubject 6, Topic 36, Subtopic 89, SLO 311 |
| Edges | **491**: HAS_STAGE 1, HAS_GRADE 6, HAS_OFFERING 6, FOR_SUBJECT 42, HAS_TOPIC 36, HAS_SUBTOPIC 89, HAS_SLO 311 |
| Prerequisite edges | **0**: the framework states no prerequisite relationships, and none are invented |
| Layout positions | 451; viewport `{x: 0, y: 0, zoom: 1}` |

Every edge follows the source and target node kinds of the V2 ontology's *proposed*
endpoint table (`PROPOSED_ENDPOINT_KINDS` on the PoC branch). That table is not yet
approved or enforced. It is why `GradeStage` appears: it is the only proposed link from
`Curriculum` to `GradeLevel`. It is also why topics hang from `GradeLevel` (with
`FOR_SUBJECT` to the subject) rather than from `GradeSubject`, which is not a proposed
`HAS_TOPIC` source.

**Layout:** a deterministic layout with one block of columns per stage and one column
per strand. Each column has its Topic at the top, then each Subtopic followed by its
SLOs. The Curriculum, GradeStage and Subject nodes are centred above.

## 17. V2GraphSave compatibility

| V2 concept | Seeded as |
|---|---|
| Generic typed nodes and edges | `kg_nodes.kind` / `kg_edges.kind`, V2 enum values only |
| Independent UUID identities | deterministic `uuid5` node and edge ids (section 18) |
| Flexible properties | JSON objects (`code`, `name`, `statement`, `subject_code`, `grade_level`, …) |
| Source references | SLO `source_refs`: `[{document, version, page, code}]` pointing into the PDF |
| Separate layout and viewport | `kg_layouts` + `kg_node_positions`; never stored in node properties |
| Stable draft identity | `kg_drafts.id`, fixed per `seed_key` |
| Edit revision | `edit_revision = 1` after the seeded "first save" |
| Semantic version | `kg_versions` v1, status `draft`, `content_hash` = SHA-256 |
| History | `kg_edit_history` revision 1, `change_type = 'created'`, `layout_snapshot` in the V2 layout shape `{positions: {uuid: {x, y}}, viewport: {x, y, zoom}}` |

**Relationship compatibility.** The legacy fixture kind `prerequisite` maps to
`PREREQUISITE_FOR`, with the same direction: *A PREREQUISITE_FOR B* means A must be
learnt before B. The legacy kind `related` has **no approved V2 equivalent**, so such an
edge is excluded with a warning in the summary, never silently mapped. Any other kind is
rejected as invalid data. The ontology was not extended.

## 18. Seed identity strategy

The demo graph is found by **its own fixed identity**, not by "does any graph exist for
this subject". Every identity is `uuid5(SEED_NAMESPACE, "<seed_key>/<part>/…")`:

- `SEED_NAMESPACE = 3f8b6a52-5d0e-4c61-9a7e-2b1f0c8d4e97` (constant in `seed.py`; never change it);
- `seed_key = cambridge-primary-science-0097-demo` (fixture).

| Identity | Name | Value |
|---|---|---|
| Draft | `<key>/draft` | `5f3642a4-6176-5744-97da-0e37c5b2a4e8` |
| Version 1 | `<key>/version/1` | deterministic |
| Layout, history row | `<key>/layout`, `<key>/edit-history/1` | deterministic |
| Node | `<key>/node/<local key>`, e.g. `slo:1TWSp.01`, `topic:SCI:1:TWS` | deterministic |
| Edge | `<key>/edge/<KIND>/<source key>/<target key>` | deterministic |

Catalog rows are identified by their natural unique keys (`subjects.code`,
`grade_levels.level`, `(subject_id, grade_level_id)`, `(grade_subject_id, code)`), so
their UUIDs need not be deterministic.

**Actor.** There is no `users` table yet, and the Task 6 actor columns are `varchar(64)`
without a foreign key. The seed writes the documented, reserved development actor
`00000000-0000-0000-0000-000000000001` (`DEV_SEED_ACTOR`) to `created_by`, `updated_by`
and `edited_by`. It denotes no real person. When authentication arrives, that task must
decide either to create a matching, clearly marked development-only system identity, or
to map this reserved value to a system actor, before any foreign key is added to these
columns. Production never contains seed rows (section 21).

## 19. Idempotency mechanism

- **Catalog:** `INSERT … ON CONFLICT (<real unique key>) DO NOTHING RETURNING id`, then
  `SELECT` the row. A returned id means *created*; otherwise *reused*. Existing values are
  compared with the fixture: a difference is counted under *Differs from fixture* and
  reported, and the database value is **kept**. A teacher's edits are never overwritten.
- **Demo graph:** `INSERT INTO kg_drafts … ON CONFLICT (id) DO NOTHING`. If the draft
  exists, the seed reports its revision and current version and changes **nothing**: no
  new version, no revision increment, no layout reset. It warns if the draft was edited,
  soft-deleted, or seeded from a different fixture (`content_hash` differs).
- **Concurrency:** a second concurrent run blocks on the first run's unique-key insert.
  When the first commits, the second sees the conflict and reuses the rows (READ
  COMMITTED). The test with three simultaneous runs creates each record exactly once.
- **Unrelated data:** other subjects, other drafts of the same subject and other grade
  levels are neither blocked nor touched.

## 20. Transaction rollback behaviour

The entire run is one transaction: `with SessionLocal.begin()`. Any exception rolls
everything back, including the catalog rows already inserted in that run, and the script
exits with code 1. Tests prove this for:

- a failure raised after every insert, just before COMMIT;
- a database FK violation (`fk_kg_edges_target_node`) caused by a corrupted plan;
- a validation error, which is caught before the transaction even opens.

After each, the seed-managed row counts are all zero.

## 21. Production safety checks

| Check | Where | Behaviour |
|---|---|---|
| Explicit invocation only | `services/api/seed.py` | Not imported by FastAPI, Alembic, Docker Compose or any worker (verified by search) |
| `APP_ENV` must be `development` or `test` | `check_environment` | `APP_ENV` has **no default** (`app/core/config.py`), so an unset or unknown value is refused |
| Database host must be local | `check_environment` | Only `127.0.0.1`, `localhost` and `::1`; the database name alone is never trusted |
| PostgreSQL only | `check_environment` | Other back ends are refused |
| Schema must be the expected one | `check_revision` | `alembic_version` must equal the single head; otherwise refused |
| No secrets in output | `describe` | Prints `host:port/database` only, never the URL or password |

A refusal exits with code 2 and writes nothing. For example, with `APP_ENV=production`:
`Seed refused, nothing written: APP_ENV is 'production'; the seed runs only when APP_ENV
is 'development' or 'test'.`

`APP_ENV=development` was added to `.env.example` and to the local `.env`.

## 22. Actual first-run results (`its`, 2026-12-11)

```text
Target: 127.0.0.1:5432/its (revision ce57797529e6)
Subjects:        Created: 1    Reused: 0    Differs from fixture: 0
Grade levels:    Created: 6    Reused: 0    Differs from fixture: 0
Grade subjects:  Created: 6    Reused: 0    Differs from fixture: 0
SLOs:            Created: 311  Reused: 0    Differs from fixture: 0
Demo KG: Cambridge Primary Science 0097 (demo)
  Draft id: 5f3642a4-6176-5744-97da-0e37c5b2a4e8
  Draft created: yes   Semantic version created: yes   Current version: v1, edit revision 1
Graph: Nodes created: 451   Edges created: 491   Layout positions created: 451
Differences from the fixture: none   Warnings: none
Transaction: Committed successfully      (exit code 0)
```

## 23. Actual second-run results

```text
Subjects:        Created: 0  Reused: 1    Grade levels:  Created: 0  Reused: 6
Grade subjects:  Created: 0  Reused: 6    SLOs:          Created: 0  Reused: 311
  Draft created: no (existing record reused)
  Semantic version created: no (existing record reused)
  Current version: v1, edit revision 1
Graph: Nodes created: 0   Edges created: 0   Layout positions created: 0
Differences from the fixture: none   Warnings: none
Transaction: Committed successfully      (exit code 0)
```

The counts and identities of seed-managed rows are identical after both runs (verified
by the queries below and by `test_second_run_reuses_everything_and_changes_nothing`).

## 24. PostgreSQL verification queries

These work in pgAdmin (Query Tool on `its`) and in psql
(`docker exec -it its-postgres psql -U its -d its`). They filter on seed identities, not
table totals.

```sql
-- 1. Catalog rows of the seeded subject            -> SCI | Science | 6 | 311
SELECT s.code, s.name, count(DISTINCT gs.id) AS grade_subjects, count(o.id) AS slos
FROM subjects s
LEFT JOIN grade_subjects gs ON gs.subject_id = s.id
LEFT JOIN slos o ON o.grade_subject_id = gs.id
WHERE s.code = 'SCI'
GROUP BY s.code, s.name;

-- 2. SLOs per stage                                -> 35, 44, 51, 63, 59, 59
SELECT g.level, g.name, count(o.id) AS slos
FROM grade_levels g
JOIN grade_subjects gs ON gs.grade_level_id = g.id
JOIN subjects s ON s.id = gs.subject_id AND s.code = 'SCI'
JOIN slos o ON o.grade_subject_id = gs.id
GROUP BY g.level, g.name ORDER BY g.level;

-- 3. Demo draft, current version and revision      -> revision 1, v1, draft
SELECT d.id, d.title, d.edit_revision, v.number, v.status, v.content_hash
FROM kg_drafts d JOIN kg_versions v ON v.id = d.current_version_id
WHERE d.id = '5f3642a4-6176-5744-97da-0e37c5b2a4e8';

-- 4. Nodes and edges by kind                       -> 451 nodes, 491 edges
SELECT 'node' AS item, kind, count(*) FROM kg_nodes n
JOIN kg_versions v ON v.id = n.version_id
WHERE v.draft_id = '5f3642a4-6176-5744-97da-0e37c5b2a4e8' GROUP BY kind
UNION ALL
SELECT 'edge', kind, count(*) FROM kg_edges e
JOIN kg_versions v ON v.id = e.version_id
WHERE v.draft_id = '5f3642a4-6176-5744-97da-0e37c5b2a4e8' GROUP BY kind
ORDER BY 1, 3 DESC;

-- 5. Layout, positions and edit history            -> 0 | 0 | 1 | 451 | 1
SELECT l.viewport_x, l.viewport_y, l.zoom, count(p.node_id) AS positions,
       (SELECT count(*) FROM kg_edit_history h WHERE h.draft_id = l.draft_id) AS history_rows
FROM kg_layouts l LEFT JOIN kg_node_positions p ON p.layout_id = l.id
WHERE l.draft_id = '5f3642a4-6176-5744-97da-0e37c5b2a4e8'
GROUP BY l.id;

-- 6. One SLO, from catalog to graph node
SELECT o.code, o.title, n.node_id, n.source_refs
FROM slos o
JOIN kg_nodes n ON n.kind = 'SLO' AND n.properties->>'code' = o.code
JOIN kg_versions v ON v.id = n.version_id
WHERE o.code = '4ESp.02' AND v.draft_id = '5f3642a4-6176-5744-97da-0e37c5b2a4e8';

-- 7. Migration revision                            -> ce57797529e6
SELECT version_num FROM alembic_version;
```

Actual results on 2026-12-11 after both runs:

- query 1: `SCI | Science | 6 | 311`;
- query 3: revision 1, version 1, status `draft`, hash `ae8d6f4f5b91…`;
- query 4: the counts of section 16;
- query 5: `0 | 0 | 1 | 451 | 1`.

## 25. Safe database reset procedure (disposable databases only)

> **Destructive.** This permanently deletes every row in the target database, including
> data that is not seed data. Never run it against a shared database. It is never run
> automatically, and no reset script is provided.

```powershell
# 0. Be sure of the target: prints host/db without the password, and the environment.
uv run python -c "import sys; sys.path.insert(0,'services/api'); from app.core.config import settings; from sqlalchemy.engine import make_url; u=make_url(settings.database_url); print(u.host, u.database, settings.app_env)"
# 1. Back up first if anything in it might be needed (section 5).
# 2. Reset, stopping at the first failure:
uv run alembic downgrade base;            if ($LASTEXITCODE -ne 0) { throw "downgrade failed" }
uv run alembic upgrade head;              if ($LASTEXITCODE -ne 0) { throw "upgrade failed" }
uv run python services/api/seed.py;       if ($LASTEXITCODE -ne 0) { throw "seed failed" }
```

`;` alone does not stop on failure in Windows PowerShell 5.1, hence the explicit
`$LASTEXITCODE` checks. The seed's own revision check also refuses to run on a database
that did not reach the head.

## 26. Automated test results (2026-12-11)

| Command | Result |
|---|---|
| `uv run ruff format .` | 1 file reformatted (new test file), 35 unchanged |
| `uv run ruff check .` | All checks passed |
| `uv run ruff format --check .` | 36 files already formatted |
| `uv run pytest -q` (no database; what CI runs) | **52 passed**, 90 deselected |
| `uv run pytest -m integration -q` (`its_test` + `its_seed_test`) | **90 passed**, 52 deselected |
| `uv run alembic current` / `heads` | `ce57797529e6 (head)` / `ce57797529e6 (head)` |
| `uv run alembic check` | No new upgrade operations detected |
| `uv lock --check` | Resolved, lock file up to date |

The single pytest warning is the existing Starlette `httpx` deprecation from
`tests/test_health.py`. It is unrelated to this step.

New tests:

- **`tests/seed/test_seed_plan.py` (32, CI):**
  - the fixture holds all 311 objectives with their strands, sub-strands, pages and no
    invented Bloom levels;
  - invalid fixtures and edges are rejected (unknown code, unknown kind, self-prerequisite);
  - prerequisite cycles are rejected;
  - node and edge counts and kinds are as expected, and every SLO has exactly one parent;
  - identities are deterministic, and every node has a position;
  - `prerequisite` maps to `PREREQUISITE_FOR`, while `related` is excluded with a warning;
  - layout errors are rejected;
  - production, staging, unset and remote targets are refused;
  - output contains no credentials.
- **`tests/seed/test_seed_db.py` (16, integration, on `its_seed_test`):**
  - the first run creates every row, and the graph is a consistent first save;
  - every SLO node matches its catalog row;
  - the second run changes nothing: same identities, no new version, no revision
    increment;
  - an unrelated draft of the same subject doesn't block the demo;
  - catalog edits and user edits to the draft are kept and reported;
  - cross-grade prerequisites are stored and `related` is excluded;
  - each failure path rolls back fully (three tests);
  - production, staging and unset environments are refused;
  - a database that isn't at the head is refused;
  - append-only and unique constraints still hold on seeded rows;
  - three concurrent runs create each row exactly once.
- **`tests/domain_model/test_migration_history.py` (4, CI):**
  - there is exactly one head;
  - the chain is linear and starts with the shared revisions;
  - file names follow the convention;
  - `alembic.ini` has the file template.

The existing Task 6 and Task 7 tests are unchanged and pass. That includes migration
reversibility (`downgrade base` / `upgrade head` and the Task 7-only downgrade) and
audit UPDATE, DELETE and TRUNCATE rejection.

## 27. Future Task 32 CI requirements (not implemented now)

CI still runs only the database-free checks, and they include the new unit tests. Full
database CI belongs to Task 32 and should:

1. start a PostgreSQL 16 service, with `APP_ENV=test` and a `*_test` database URL;
2. `uv run alembic upgrade head`, then `uv run alembic check`;
3. `uv run pytest -m integration` (schema, migration and seed tests; the seed tests
   create `its_seed_test`, or use `SEED_TEST_DATABASE_URL`);
4. run `uv run python services/api/seed.py` twice and assert that the second summary
   reports `Created: 0` everywhere;
5. `uv run alembic downgrade base`, then `upgrade head` again (reversibility).

## 28. Files created or modified

| File | Change |
|---|---|
| `seed/curriculum.json` | **new**: Cambridge Primary Science 0097 fixture (311 objectives) |
| `services/api/seed.py` | **new**: seed script |
| `tests/seed/__init__.py`, `conftest.py`, `test_seed_plan.py`, `test_seed_db.py` | **new**: seed tests |
| `tests/domain_model/test_migration_history.py` | **new**: migration-history guards |
| `alembic.ini` | `file_template = %%(rev)s_%%(slug)s` and the `--rev-id` convention |
| `services/api/app/core/config.py` | `app_env` setting (`APP_ENV`), no default |
| `.env.example` | `APP_ENV=development` |
| `docs/STEP_08_MIGRATION_BASELINE_AND_SEED_DATA.md` | **new**: this document |

Not modified: every model, both migrations, `poc/kg-draft-crud`, `its_poc` (still at
`kg_draft_v2_0002`). The local `.env` (untracked) gained `APP_ENV=development`.

## 29. Remaining limitations

1. **No squashed baseline:** `0001_domain_model.py` does not exist, by decision (section 4). The roadmap's Task 8 Part A is answered with a documented alternative.
2. **Endpoint rules unapproved:** the hierarchy follows the PoC's *proposed* endpoint kinds. If different rules are approved, the seed's `build_graph` must follow them (a new `seed_key` would create a new demo draft).
3. **No prerequisites:** the demo graph has no `PREREQUISITE_FOR` edges, because the framework states none. Expert-validated prerequisites can be added to `demo_kg.edges`. Existing databases would then need a reset, because a seed never edits an existing draft.
4. **`content_hash` canonical form:** the hash uses a seed-local canonical form (sorted JSON of nodes and edges). The future save service must adopt or replace it. Until then, a hash comparison between seeded and service-saved versions is not meaningful.
5. **Reserved actor:** `DEV_SEED_ACTOR` must be resolved by the authentication task (section 18).
6. **No audit or outbox rows:** the seed writes no `audit_log` or `outbox_events` rows. Those workflows do not exist yet.
7. **Copyright:** the fixture reproduces UCLES learning-objective text verbatim. UCLES permits copying for registered centres' internal use. Confirm the licence before this repository, or a product containing the text, is made public.
8. **Fixture changes:** a changed fixture is only reported (warning) for an existing demo draft. Reseeding requires the reset procedure on a disposable database.

## 30. Readiness for the next task

Task 8 is complete within the approved scope:

- the migration history is assessed, kept and guarded by tests;
- readable migration names are configured;
- the seed data has been converted, seeded twice into `its` and verified in PostgreSQL;
- idempotency, rollback, concurrency and environment guards are tested.

The schema is unchanged at `ce57797529e6`. The next migration will be
`0002_<slug>.py`, created with `--rev-id 0002`.
