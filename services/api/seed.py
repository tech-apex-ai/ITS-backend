"""Development seed data: a sample curriculum catalog and a demo Knowledge Graph.

Run it explicitly, from the repository root (nothing runs it automatically: not FastAPI
startup, Docker, Alembic or any worker):

    uv run python services/api/seed.py [--fixture PATH]

What it does, in ONE transaction (all or nothing):

1. Loads and validates the fixture (default: seed/curriculum.json).
2. Refuses to run unless APP_ENV is `development` or `test`, the database host is local
   and the database is at the latest migration (the single Alembic head).
3. Inserts the missing catalog rows (subjects, grade_levels, grade_subjects, slos) and
   reuses existing ones through their unique keys. Existing rows are never overwritten;
   a value that differs from the fixture is reported and the database value is kept.
4. Creates the demo Knowledge Graph if it does not exist yet: draft, semantic version 1,
   nodes, edges, layout (positions + viewport) and the first edit-history row. Its
   identities are deterministic (uuid5 of the fixture's seed_key), so every run resolves
   the same draft. An existing demo draft is left exactly as it is: users may have
   edited it, and a seed must never overwrite their work.

Repeated runs create nothing new. Concurrent runs are safe: inserts use
`ON CONFLICT DO NOTHING` on the real unique constraints, so a second transaction waits
for the first and then reuses its rows.

See docs/STEP_08_MIGRATION_BASELINE_AND_SEED_DATA.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import URL
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.db import SessionLocal
from app.domain_model.models import (
    SLO,
    GradeLevel,
    GradeSubject,
    KGDraft,
    KGEdge,
    KGEditHistory,
    KGLayout,
    KGNode,
    KGNodePosition,
    KGVersion,
    Subject,
)
from app.domain_model.vocabulary import (
    GRAPH_SCHEMA_VERSION,
    BloomLevel,
    ChangeType,
    NodeKind,
    RelationshipKind,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FIXTURE = REPO_ROOT / "seed" / "curriculum.json"
ALEMBIC_INI = REPO_ROOT / "alembic.ini"

ALLOWED_ENVIRONMENTS = frozenset({"development", "test"})
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# Namespace of every deterministic seed identity (uuid5). Never change it: existing
# development databases find their demo graph through it.
SEED_NAMESPACE = uuid.UUID("3f8b6a52-5d0e-4c61-9a7e-2b1f0c8d4e97")

# Reserved development actor written to created_by / updated_by / edited_by. There is no
# users table yet (actor columns are varchar(64) without a foreign key); this value never
# denotes a real person. See the Step 8 document for what happens at authentication.
DEV_SEED_ACTOR = "00000000-0000-0000-0000-000000000001"

# Fixture edge kinds -> V2 relationship kinds. None = no approved V2 equivalent: such an
# edge is EXCLUDED with a warning, never mapped to an unrelated relationship.
EDGE_KINDS: dict[str, RelationshipKind | None] = {
    "prerequisite": RelationshipKind.PREREQUISITE_FOR,
    RelationshipKind.PREREQUISITE_FOR.value: RelationshipKind.PREREQUISITE_FOR,
    "related": None,
}

VIEWPORT = (0.0, 0.0, 1.0)  # x, y, zoom of the initial layout


class SeedDataError(ValueError):
    """The fixture (or the graph built from it) is invalid. Nothing is written."""


class SeedRefused(RuntimeError):
    """The target environment or database is not allowed. Nothing is written."""


# =====================================================================================
# Fixture
# =====================================================================================
@dataclass(frozen=True)
class Group:
    """A strand or sub-strand of the curriculum (code + name)."""

    code: str
    name: str


@dataclass(frozen=True)
class SLOSpec:
    code: str
    title: str
    bloom: str | None
    page: int | None
    strand: Group | None
    substrand: Group | None


@dataclass(frozen=True)
class GradeSpec:
    level: int
    name: str
    slos: tuple[SLOSpec, ...]


@dataclass(frozen=True)
class SubjectSpec:
    code: str
    name: str
    grades: tuple[GradeSpec, ...]


@dataclass(frozen=True)
class DemoKGSpec:
    seed_key: str
    subject: str
    title: str | None
    edges: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class Fixture:
    source: dict[str, Any]
    curriculum: dict[str, Any]
    subjects: tuple[SubjectSpec, ...]
    demo_kg: DemoKGSpec | None


def _text(obj: Any, key: str, where: str, max_len: int | None = None) -> str:
    value = obj.get(key) if isinstance(obj, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise SeedDataError(f"{where}: '{key}' must be a non-blank string.")
    if max_len is not None and len(value) > max_len:
        raise SeedDataError(f"{where}: '{key}' is longer than {max_len} characters.")
    return value


def _list(obj: Any, key: str, where: str, required: bool = True) -> list:
    value = obj.get(key) if isinstance(obj, dict) else None
    if value is None and not required:
        return []
    if not isinstance(value, list) or (required and not value):
        raise SeedDataError(f"{where}: '{key}' must be a non-empty list.")
    return value


def _group(obj: Any, where: str) -> Group:
    return Group(_text(obj, "code", where, 32), _text(obj, "name", where))


def _slo(obj: Any, where: str, strand: Group | None, substrand: Group | None) -> SLOSpec:
    code = _text(obj, "code", where, 64)
    where = f"{where} {code}"
    bloom = obj.get("bloom")
    if bloom is not None and bloom not in set(BloomLevel):
        raise SeedDataError(f"{where}: unknown bloom level {bloom!r}.")
    page = obj.get("page")
    if page is not None and (not isinstance(page, int) or isinstance(page, bool) or page < 1):
        raise SeedDataError(f"{where}: 'page' must be a positive integer.")
    return SLOSpec(code, _text(obj, "title", where), bloom, page, strand, substrand)


def _grade_slos(grade: dict, where: str) -> list[SLOSpec]:
    """SLOs of a grade: directly under the grade, under a strand, or under a sub-strand."""
    slos = [_slo(s, where, None, None) for s in _list(grade, "slos", where, required=False)]
    for strand_obj in _list(grade, "strands", where, required=False):
        strand = _group(strand_obj, f"{where} strand")
        here = f"{where} {strand.code}"
        slos += [_slo(s, here, strand, None) for s in _list(strand_obj, "slos", here, False)]
        for sub_obj in _list(strand_obj, "substrands", here, required=False):
            sub = _group(sub_obj, f"{here} sub-strand")
            slos += [
                _slo(s, f"{here}.{sub.code}", strand, sub)
                for s in _list(sub_obj, "slos", f"{here}.{sub.code}")
            ]
    if not slos:
        raise SeedDataError(f"{where}: a grade needs at least one SLO.")
    return slos


def parse_fixture(data: Any) -> Fixture:
    """Validate the fixture's structure and references; return typed specs."""
    if not isinstance(data, dict) or data.get("fixture_version") != 1:
        raise SeedDataError("Fixture must be a JSON object with fixture_version 1.")
    subjects: list[SubjectSpec] = []
    for s in _list(data, "subjects", "fixture"):
        code = _text(s, "code", "subject", 32)
        where = f"subject {code}"
        grades: list[GradeSpec] = []
        for g in _list(s, "grades", where):
            level = g.get("level") if isinstance(g, dict) else None
            if not isinstance(level, int) or isinstance(level, bool) or level < 0:
                raise SeedDataError(f"{where}: grade 'level' must be an integer >= 0.")
            gwhere = f"{where} grade {level}"
            grades.append(GradeSpec(level, _text(g, "name", gwhere), tuple(_grade_slos(g, gwhere))))
        _unique([g.level for g in grades], f"{where}: duplicate grade level")
        # Codes must be unique per subject so that edges can reference them unambiguously.
        _unique([o.code for g in grades for o in g.slos], f"{where}: duplicate SLO code")
        subjects.append(SubjectSpec(code, _text(s, "name", where), tuple(grades)))
    _unique([s.code for s in subjects], "duplicate subject code")

    demo = None
    if (kg := data.get("demo_kg")) is not None:
        subject = _text(kg, "subject", "demo_kg")
        spec = next((s for s in subjects if s.code == subject), None)
        if spec is None:
            raise SeedDataError(f"demo_kg: subject {subject!r} is not in the fixture.")
        title = kg.get("title")
        if title is not None and (not isinstance(title, str) or not title):
            raise SeedDataError("demo_kg: 'title' must be null or a non-empty string.")
        codes = {o.code for g in spec.grades for o in g.slos}
        edges = tuple(_edge(e, codes) for e in _list(kg, "edges", "demo_kg", required=False))
        _unique(list(edges), "demo_kg: duplicate edge")
        demo = DemoKGSpec(_text(kg, "seed_key", "demo_kg", 100), subject, title, edges)
        for key in ("name", "key"):
            _text(data.get("curriculum"), key, "curriculum")
        _text((data.get("curriculum") or {}).get("pathway_stage"), "name", "pathway_stage")

    return Fixture(data.get("source") or {}, data.get("curriculum") or {}, tuple(subjects), demo)


def _edge(item: Any, codes: set[str]) -> tuple[str, str, str]:
    if not (isinstance(item, list) and len(item) == 3 and all(isinstance(x, str) for x in item)):
        raise SeedDataError(f"demo_kg edge {item!r}: expected [source, target, kind].")
    source, target, kind = item
    if kind not in EDGE_KINDS:
        raise SeedDataError(f"demo_kg edge {item!r}: unsupported relationship kind {kind!r}.")
    for code in (source, target):
        if code not in codes:
            raise SeedDataError(f"demo_kg edge {item!r}: unknown SLO code {code!r}.")
    if source == target and EDGE_KINDS[kind] is RelationshipKind.PREREQUISITE_FOR:
        raise SeedDataError(f"demo_kg edge {item!r}: an SLO cannot be its own prerequisite.")
    return source, target, kind


def _unique(values: list, message: str) -> None:
    seen: set = set()
    for v in values:
        if v in seen:
            raise SeedDataError(f"{message}: {v!r}.")
        seen.add(v)


def load_fixture(path: Path = DEFAULT_FIXTURE) -> Fixture:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise SeedDataError(f"Cannot read fixture {path}: {exc.strerror}.") from exc
    except json.JSONDecodeError as exc:
        raise SeedDataError(f"Fixture {path} is not valid JSON: {exc}.") from exc
    return parse_fixture(data)


# =====================================================================================
# Demo graph plan (pure: no database)
# =====================================================================================
def seed_uuid(seed_key: str, *parts: object) -> uuid.UUID:
    """Deterministic identity: uuid5(SEED_NAMESPACE, "<seed_key>/<part>/<part>...")."""
    return uuid.uuid5(SEED_NAMESPACE, "/".join([seed_key, *map(str, parts)]))


@dataclass(frozen=True)
class PlannedNode:
    id: uuid.UUID
    key: str  # stable local key, e.g. "slo:1TWSp.01"
    kind: str
    properties: dict[str, Any]
    source_refs: list[dict[str, Any]]


@dataclass(frozen=True)
class PlannedEdge:
    id: uuid.UUID
    kind: str
    source: uuid.UUID
    target: uuid.UUID


@dataclass
class GraphPlan:
    seed_key: str
    subject_code: str
    title: str | None
    draft_id: uuid.UUID
    version_id: uuid.UUID
    layout_id: uuid.UUID
    history_id: uuid.UUID
    nodes: list[PlannedNode] = field(default_factory=list)
    edges: list[PlannedEdge] = field(default_factory=list)
    positions: dict[uuid.UUID, tuple[float, float]] = field(default_factory=dict)
    viewport: tuple[float, float, float] = VIEWPORT
    warnings: list[str] = field(default_factory=list)

    @property
    def content_hash(self) -> str:
        """SHA-256 of the semantic content in a canonical JSON form (order-independent)."""
        nodes = [
            {
                "id": str(n.id),
                "kind": n.kind,
                "properties": n.properties,
                "source_refs": n.source_refs,
            }
            for n in self.nodes
        ]
        edges = [
            {
                "id": str(e.id),
                "kind": e.kind,
                "source": str(e.source),
                "target": str(e.target),
                "properties": {},
                "source_refs": [],
            }
            for e in self.edges
        ]
        content = {
            "schema_version": GRAPH_SCHEMA_VERSION,
            "nodes": sorted(nodes, key=lambda n: n["id"]),
            "edges": sorted(edges, key=lambda e: e["id"]),
        }
        canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def layout_snapshot(self) -> dict[str, Any]:
        """The layout in the V2GraphSave shape: {positions: {id: {x, y}}, viewport}."""
        x, y, zoom = self.viewport
        return {
            "positions": {str(i): {"x": px, "y": py} for i, (px, py) in self.positions.items()},
            "viewport": {"x": x, "y": y, "zoom": zoom},
        }


# Layout geometry (deterministic): one block of columns per grade, one column per strand.
COLUMN_WIDTH, GRADE_GAP = 360.0, 240.0
ROW_TOP, ROW_STAGE, ROW_SUBJECT, ROW_GRADE, ROW_OFFERING, ROW_TOPIC = 0, 150, 300, 450, 600, 780
SUBTOPIC_STEP, SLO_STEP = 110.0, 80.0


def build_graph(fixture: Fixture) -> GraphPlan:
    """Plan the demo graph: the curriculum hierarchy of the demo subject plus mapped edges.

    Curriculum -HAS_STAGE-> GradeStage -HAS_GRADE-> GradeLevel -HAS_OFFERING-> GradeSubject
    GradeSubject -FOR_SUBJECT-> Subject
    GradeLevel -HAS_TOPIC-> Topic (strand at that grade) -FOR_SUBJECT-> Subject
    Topic -HAS_SUBTOPIC-> Subtopic (sub-strand) -HAS_SLO-> SLO
    Topic -HAS_SLO-> SLO (strand without sub-strands); GradeSubject -HAS_SLO-> SLO (no strand)
    """
    spec = fixture.demo_kg
    if spec is None:
        raise SeedDataError("The fixture has no demo_kg section.")
    subject = next(s for s in fixture.subjects if s.code == spec.subject)
    key = spec.seed_key
    plan = GraphPlan(
        seed_key=key,
        subject_code=subject.code,
        title=spec.title,
        draft_id=seed_uuid(key, "draft"),
        version_id=seed_uuid(key, "version", 1),
        layout_id=seed_uuid(key, "layout"),
        history_id=seed_uuid(key, "edit-history", 1),
    )
    by_key: dict[str, PlannedNode] = {}

    def node(local: str, kind: NodeKind, props: dict, refs: Iterable[dict] = ()) -> PlannedNode:
        n = PlannedNode(seed_uuid(key, "node", local), local, kind.value, props, list(refs))
        plan.nodes.append(n)
        by_key[local] = n
        return n

    def edge(kind: RelationshipKind, source: PlannedNode, target: PlannedNode) -> None:
        eid = seed_uuid(key, "edge", kind.value, source.key, target.key)
        plan.edges.append(PlannedEdge(eid, kind.value, source.id, target.id))

    def place(n: PlannedNode, x: float, y: float) -> None:
        plan.positions[n.id] = (float(x), float(y))

    cur, stage_info, source = (
        fixture.curriculum,
        fixture.curriculum["pathway_stage"],
        fixture.source,
    )
    curriculum = node(
        "curriculum",
        NodeKind.CURRICULUM,
        {k: cur[k] for k in ("key", "name", "syllabus_code") if k in cur},
    )
    stage = node("grade-stage", NodeKind.GRADE_STAGE, dict(stage_info))
    subject_node = node(
        f"subject:{subject.code}", NodeKind.SUBJECT, {"code": subject.code, "name": subject.name}
    )
    edge(RelationshipKind.HAS_STAGE, curriculum, stage)

    x0 = 0.0
    for grade in subject.grades:
        level = grade.level
        common = {"subject_code": subject.code, "grade_level": level}
        grade_node = node(
            f"grade-level:{level}", NodeKind.GRADE_LEVEL, {"level": level, "name": grade.name}
        )
        offering = node(
            f"grade-subject:{subject.code}:{level}",
            NodeKind.GRADE_SUBJECT,
            common | {"name": f"{subject.name}, {grade.name}"},
        )
        edge(RelationshipKind.HAS_GRADE, stage, grade_node)
        edge(RelationshipKind.HAS_OFFERING, grade_node, offering)
        edge(RelationshipKind.FOR_SUBJECT, offering, subject_node)

        columns: dict[str, float] = {}  # strand code -> x of its column
        cursor: dict[str, float] = {}  # strand code -> next free y in its column
        for slo in grade.slos:
            column = slo.strand.code if slo.strand else ""
            if column not in columns:
                columns[column] = x0 + len(columns) * COLUMN_WIDTH
                cursor[column] = ROW_TOPIC + SUBTOPIC_STEP
            parent = offering
            if slo.strand:
                topic_key = f"topic:{subject.code}:{level}:{slo.strand.code}"
                if topic_key not in by_key:
                    topic = node(
                        topic_key,
                        NodeKind.TOPIC,
                        common | {"code": slo.strand.code, "name": slo.strand.name},
                    )
                    edge(RelationshipKind.HAS_TOPIC, grade_node, topic)
                    edge(RelationshipKind.FOR_SUBJECT, topic, subject_node)
                    place(topic, columns[column], ROW_TOPIC)
                parent = by_key[topic_key]
            if slo.substrand:
                sub_key = f"subtopic:{subject.code}:{level}:{slo.substrand.code}"
                if sub_key not in by_key:
                    sub = node(
                        sub_key,
                        NodeKind.SUBTOPIC,
                        common | {"code": slo.substrand.code, "name": slo.substrand.name},
                    )
                    edge(RelationshipKind.HAS_SUBTOPIC, parent, sub)
                    place(sub, columns[column], cursor[column])
                    cursor[column] += SUBTOPIC_STEP
                parent = by_key[sub_key]
            props = common | {"code": slo.code, "statement": slo.title}
            if slo.bloom:
                props["bloom_level"] = slo.bloom
            refs = []
            if slo.page is not None and source.get("document"):
                refs.append(
                    {"document": source["document"], "page": slo.page, "code": slo.code}
                    | ({"version": source["version"]} if source.get("version") else {})
                )
            slo_node = node(f"slo:{slo.code}", NodeKind.SLO, props, refs)
            edge(RelationshipKind.HAS_SLO, parent, slo_node)
            place(slo_node, columns[column] + 40, cursor[column])
            cursor[column] += SLO_STEP

        width = max(len(columns), 1) * COLUMN_WIDTH
        place(grade_node, x0 + width / 2, ROW_GRADE)
        place(offering, x0 + width / 2, ROW_OFFERING)
        x0 += width + GRADE_GAP

    middle = max(x0 - GRADE_GAP, 0) / 2
    place(curriculum, middle, ROW_TOP)
    place(stage, middle, ROW_STAGE)
    place(subject_node, middle, ROW_SUBJECT)

    for source_code, target_code, kind in spec.edges:
        mapped = EDGE_KINDS[kind]
        if mapped is None:
            plan.warnings.append(
                f"Excluded fixture edge {source_code} -[{kind}]-> {target_code}: "
                "no approved V2 relationship kind."
            )
            continue
        edge(mapped, by_key[f"slo:{source_code}"], by_key[f"slo:{target_code}"])
    return plan


def validate_graph(plan: GraphPlan) -> None:
    """Integrity checks before anything is written (the database re-checks the rest)."""
    problems: list[str] = []
    node_ids = [n.id for n in plan.nodes]
    edge_ids = [e.id for e in plan.edges]
    if len(set(node_ids)) != len(node_ids):
        problems.append("duplicate node ids")
    if len(set(edge_ids)) != len(edge_ids):
        problems.append("duplicate edge ids")
    known = set(node_ids)
    node_kinds, edge_kinds = set(NodeKind), set(RelationshipKind)
    problems += [
        f"node {n.key}: unknown kind {n.kind}" for n in plan.nodes if n.kind not in node_kinds
    ]
    for e in plan.edges:
        if e.kind not in edge_kinds:
            problems.append(f"edge {e.id}: unknown kind {e.kind}")
        if e.source not in known or e.target not in known:
            problems.append(f"edge {e.id}: endpoint is not a node of this graph")
        if e.kind == RelationshipKind.PREREQUISITE_FOR and e.source == e.target:
            problems.append(f"edge {e.id}: self-prerequisite")
    if _has_cycle([e for e in plan.edges if e.kind == RelationshipKind.PREREQUISITE_FOR]):
        problems.append("PREREQUISITE_FOR edges form a cycle")
    for node_id, (x, y) in plan.positions.items():
        if node_id not in known:
            problems.append(f"position for unknown node {node_id}")
        if not (math.isfinite(x) and math.isfinite(y)):
            problems.append(f"position of {node_id} is not finite")
    vx, vy, zoom = plan.viewport
    if not all(math.isfinite(v) for v in plan.viewport) or zoom <= 0:
        problems.append(f"invalid viewport {(vx, vy, zoom)}")
    if problems:
        raise SeedDataError("Invalid demo graph: " + "; ".join(problems[:10]) + ".")


def _has_cycle(edges: list[PlannedEdge]) -> bool:
    """Kahn's algorithm: a cycle exists if not every node can be removed."""
    out: dict[uuid.UUID, list[uuid.UUID]] = {}
    indegree: dict[uuid.UUID, int] = {}
    for e in edges:
        out.setdefault(e.source, []).append(e.target)
        indegree[e.target] = indegree.get(e.target, 0) + 1
        indegree.setdefault(e.source, 0)
    ready = [n for n, d in indegree.items() if d == 0]
    removed = 0
    while ready:
        current = ready.pop()
        removed += 1
        for target in out.get(current, []):
            indegree[target] -= 1
            if indegree[target] == 0:
                ready.append(target)
    return removed != len(indegree)


# =====================================================================================
# Safety checks
# =====================================================================================
def check_environment(app_env: str, url: URL) -> None:
    """Allow only an explicit development/test environment AND a local PostgreSQL."""
    env = (app_env or "").strip().lower()
    if env not in ALLOWED_ENVIRONMENTS:
        raise SeedRefused(
            f"APP_ENV is {env or 'not set'!r}; the seed runs only when APP_ENV is "
            "'development' or 'test'."
        )
    if url.get_backend_name() != "postgresql":
        raise SeedRefused(f"Target is {url.get_backend_name()}, not PostgreSQL.")
    if (url.host or "") not in LOCAL_HOSTS:
        raise SeedRefused(f"Database host {url.host!r} is not local; refusing to seed it.")


def head_revision() -> str:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    if len(heads) != 1:
        raise SeedRefused(f"Expected exactly one migration head, found {len(heads)}.")
    return heads[0]


def check_revision(session: Session) -> str:
    """The database must be at the single migration head (the schema the seed expects)."""
    head = head_revision()
    try:
        with session.begin_nested():
            current = session.scalars(text("SELECT version_num FROM alembic_version")).all()
    except ProgrammingError as exc:
        raise SeedRefused("The database has no alembic_version table: run migrations.") from exc
    if current != [head]:
        raise SeedRefused(f"Database revision is {current or 'none'}, expected {head} (head).")
    return head


def describe(url: URL) -> str:
    """Host, port and database only: never credentials."""
    return f"{url.host}:{url.port or 5432}/{url.database}"


# =====================================================================================
# Database writes
# =====================================================================================
@dataclass
class Tally:
    created: int = 0
    reused: int = 0
    differs: int = 0


@dataclass
class SeedReport:
    target: str = ""
    revision: str = ""
    subjects: Tally = field(default_factory=Tally)
    grade_levels: Tally = field(default_factory=Tally)
    grade_subjects: Tally = field(default_factory=Tally)
    slos: Tally = field(default_factory=Tally)
    demo_title: str | None = None
    draft_id: uuid.UUID | None = None
    draft_created: bool = False
    version_created: bool = False
    nodes_created: int = 0
    edges_created: int = 0
    positions_created: int = 0
    edit_revision: int | None = None
    current_version: int | None = None
    content_hash: str | None = None
    discrepancies: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    committed: bool = False


def _get_or_create(session: Session, model, keys: dict, values: dict, tally: Tally, label: str):
    """INSERT ... ON CONFLICT (keys) DO NOTHING, then read the row. Never updates it."""
    stmt = (
        insert(model)
        .values(**keys, **values)
        .on_conflict_do_nothing(index_elements=list(keys))
        .returning(model.id)
    )
    created = session.execute(stmt).scalar_one_or_none() is not None
    row = session.scalars(select(model).filter_by(**keys)).one()
    tally.created += created
    tally.reused += not created
    _compare(row, values, tally, label, session.info["report"])
    return row


def _compare(row, values: dict, tally: Tally, label: str, report: SeedReport) -> None:
    diffs = [k for k, v in values.items() if getattr(row, k) != v]
    if diffs:
        tally.differs += 1
        for k in diffs:
            report.discrepancies.append(
                f"{label}: {k} is {getattr(row, k)!r} in the database but {values[k]!r} "
                "in the fixture (database value kept)."
            )


def seed_catalog(session: Session, fixture: Fixture, report: SeedReport) -> dict[str, Subject]:
    subjects: dict[str, Subject] = {}
    for s in fixture.subjects:
        subject = _get_or_create(
            session,
            Subject,
            {"code": s.code},
            {"name": s.name},
            report.subjects,
            f"subject {s.code}",
        )
        subjects[s.code] = subject
        for g in s.grades:
            grade = _get_or_create(
                session,
                GradeLevel,
                {"level": g.level},
                {"name": g.name},
                report.grade_levels,
                f"grade level {g.level}",
            )
            offering = _get_or_create(
                session,
                GradeSubject,
                {"subject_id": subject.id, "grade_level_id": grade.id},
                {},
                report.grade_subjects,
                f"grade subject {s.code}/{g.level}",
            )
            _seed_slos(session, offering, g.slos, report, f"{s.code}/{g.level}")
    return subjects


def _seed_slos(session: Session, offering, slos, report: SeedReport, label: str) -> None:
    rows = [
        {"grade_subject_id": offering.id, "code": o.code, "title": o.title, "bloom_level": o.bloom}
        for o in slos
    ]
    stmt = (
        insert(SLO)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["grade_subject_id", "code"])
        .returning(SLO.code)
    )
    created = set(session.scalars(stmt).all())
    existing = {
        row.code: row
        for row in session.scalars(
            select(SLO).where(
                SLO.grade_subject_id == offering.id, SLO.code.in_([o.code for o in slos])
            )
        )
    }
    for o in slos:
        report.slos.created += o.code in created
        report.slos.reused += o.code not in created
        _compare(
            existing[o.code],
            {"title": o.title, "bloom_level": o.bloom},
            report.slos,
            f"SLO {label}/{o.code}",
            report,
        )


def seed_demo_graph(session: Session, plan: GraphPlan, subject: Subject, report: SeedReport):
    report.demo_title, report.draft_id = plan.title, plan.draft_id
    report.content_hash = plan.content_hash
    report.warnings += plan.warnings
    created = session.execute(
        insert(KGDraft)
        .values(
            id=plan.draft_id,
            subject_id=subject.id,
            title=plan.title,
            schema_version=GRAPH_SCHEMA_VERSION,
            created_by=DEV_SEED_ACTOR,
            updated_by=DEV_SEED_ACTOR,
        )
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(KGDraft.id)
    ).scalar_one_or_none()
    if created is None:
        _inspect_existing_draft(session, plan, subject, report)
        return
    _create_demo_graph(session, plan, report)


def _create_demo_graph(session: Session, plan: GraphPlan, report: SeedReport) -> None:
    session.execute(
        insert(KGVersion).values(
            id=plan.version_id,
            draft_id=plan.draft_id,
            number=1,
            schema_version=GRAPH_SCHEMA_VERSION,
            content_hash=plan.content_hash,
            created_by=DEV_SEED_ACTOR,
        )
    )
    session.execute(
        insert(KGNode),
        [
            {
                "version_id": plan.version_id,
                "node_id": n.id,
                "ordinal": i,
                "kind": n.kind,
                "properties": n.properties,
                "source_refs": n.source_refs,
            }
            for i, n in enumerate(plan.nodes)
        ],
    )
    if plan.edges:
        session.execute(
            insert(KGEdge),
            [
                {
                    "version_id": plan.version_id,
                    "edge_id": e.id,
                    "ordinal": i,
                    "source_id": e.source,
                    "target_id": e.target,
                    "kind": e.kind,
                }
                for i, e in enumerate(plan.edges)
            ],
        )
    # First accepted save: revision 1 points at version 1 (circular FK, set afterwards).
    session.execute(
        update(KGDraft)
        .where(KGDraft.id == plan.draft_id)
        .values(current_version_id=plan.version_id, edit_revision=1)
    )
    x, y, zoom = plan.viewport
    session.execute(
        insert(KGLayout).values(
            id=plan.layout_id,
            draft_id=plan.draft_id,
            version_id=plan.version_id,
            viewport_x=x,
            viewport_y=y,
            zoom=zoom,
        )
    )
    session.execute(
        insert(KGNodePosition),
        [
            {
                "layout_id": plan.layout_id,
                "node_id": node_id,
                "version_id": plan.version_id,
                "x": px,
                "y": py,
            }
            for node_id, (px, py) in plan.positions.items()
        ],
    )
    session.execute(
        insert(KGEditHistory).values(
            id=plan.history_id,
            draft_id=plan.draft_id,
            edit_revision=1,
            version_id=plan.version_id,
            change_type=ChangeType.CREATED.value,
            title_snapshot=plan.title,
            layout_snapshot=plan.layout_snapshot(),
            edited_by=DEV_SEED_ACTOR,
        )
    )
    report.draft_created = report.version_created = True
    report.nodes_created, report.edges_created = len(plan.nodes), len(plan.edges)
    report.positions_created = len(plan.positions)
    report.edit_revision, report.current_version = 1, 1


def _inspect_existing_draft(session: Session, plan: GraphPlan, subject, report: SeedReport):
    """The demo draft exists: report its state and change nothing."""
    draft = session.get(KGDraft, plan.draft_id)
    report.edit_revision = draft.edit_revision
    if draft.current_version_id is not None:
        report.current_version = session.get(KGVersion, draft.current_version_id).number
    if draft.subject_id != subject.id:
        report.discrepancies.append(
            f"demo draft {draft.id} belongs to another subject; left unchanged."
        )
    if draft.deleted_at is not None:
        report.warnings.append(f"demo draft {draft.id} is soft-deleted; left unchanged.")
    seeded = session.get(KGVersion, plan.version_id)
    if seeded is None or seeded.draft_id != draft.id:
        report.discrepancies.append(f"demo draft {draft.id} has no seed version 1.")
    elif seeded.content_hash != plan.content_hash:
        report.warnings.append(
            "The demo graph was seeded from a different fixture; it is not updated "
            "(reset a disposable database to reseed it)."
        )
    if draft.edit_revision != 1 or draft.current_version_id != plan.version_id:
        report.warnings.append(
            f"demo draft has been edited since seeding (revision {draft.edit_revision}); "
            "user changes kept."
        )


def run_seed(
    session_factory: sessionmaker, fixture: Fixture, *, app_env: str | None = None
) -> SeedReport:
    """Validate, check the target, then seed everything in ONE transaction."""
    url = session_factory.kw["bind"].url
    check_environment(settings.app_env if app_env is None else app_env, url)
    plan = build_graph(fixture) if fixture.demo_kg else None
    if plan is not None:
        validate_graph(plan)
    report = SeedReport(target=describe(url))
    with session_factory.begin() as session:  # COMMIT on success, ROLLBACK on any error
        session.info["report"] = report
        report.revision = check_revision(session)
        subjects = seed_catalog(session, fixture, report)
        if plan is not None:
            seed_demo_graph(session, plan, subjects[plan.subject_code], report)
    report.committed = True
    return report


def format_report(r: SeedReport) -> str:
    def tally(name: str, t: Tally) -> list[str]:
        return [
            f"{name}:",
            f"  Created: {t.created}",
            f"  Reused: {t.reused}",
            f"  Differs from fixture: {t.differs}",
        ]

    yes = {True: "yes", False: "no (existing record reused)"}
    lines = ["Development seed completed", "", f"Target: {r.target} (revision {r.revision})", ""]
    lines += tally("Subjects", r.subjects) + tally("Grade levels", r.grade_levels)
    lines += tally("Grade subjects", r.grade_subjects) + tally("SLOs", r.slos)
    if r.draft_id is not None:
        lines += [
            "",
            f"Demo KG: {r.demo_title}",
            f"  Draft id: {r.draft_id}",
            f"  Draft created: {yes[r.draft_created]}",
            f"  Semantic version created: {yes[r.version_created]}",
            f"  Current version: v{r.current_version}, edit revision {r.edit_revision}",
            "",
            "Graph:",
            f"  Nodes created: {r.nodes_created}",
            f"  Edges created: {r.edges_created}",
            f"  Layout positions created: {r.positions_created}",
        ]
    lines += ["", "Differences from the fixture:"] + [f"  {d}" for d in r.discrepancies or ["none"]]
    lines += ["", "Warnings:"] + [f"  {w}" for w in r.warnings or ["none"]]
    lines += ["", "Transaction:", "  Committed successfully" if r.committed else "  Not committed"]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed development curriculum data.")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    args = parser.parse_args(argv)

    try:
        fixture = load_fixture(args.fixture)
        report = run_seed(SessionLocal, fixture)
    except SeedRefused as exc:
        print(f"Seed refused, nothing written: {exc}", file=sys.stderr)
        return 2
    except SeedDataError as exc:
        print(f"Seed data invalid, nothing written: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        detail = getattr(exc, "orig", None) or exc
        print(
            f"Seed failed, transaction rolled back: {type(exc).__name__}: {detail}", file=sys.stderr
        )
        return 1
    print(format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
