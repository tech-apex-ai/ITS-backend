"""Graph integrity rules for the V2 graph (domain level).

The JSON Schema (transport level, app.interface.schemas) decides whether a request
is well-formed. These rules decide whether the *graph* it describes is coherent.
`validate_graph` evaluates every rule and reports all violations at once.

Rule sources (shown in the Request Journey and the 422 details):
  structural          follows from graph identity itself (unique ids, edges between
                      existing nodes, JSON metadata) - always enforced
  contract            mirrors an enum of the V2 contract (defence in depth)
  backend-integrity   proposed by the backend, not stated by the JSON Schema
                      (positions must refer to nodes of the graph) - enforced, documented
  registry            relationship rules from RELATIONSHIP_RULES; only rules with
                      status "approved" are enforced
  version             lifecycle and concurrency rules, enforced by entities.py

What is deliberately NOT enforced: which node kinds each relationship may join,
cardinalities, and required properties. No approved curriculum ontology exists in
this repository, and guessing one from relationship names would reject valid
drafts. The registry can express those rules as soon as they are approved.
Draft validity is not publication readiness: a partial graph is a valid draft.
"""

from __future__ import annotations

import math
import uuid
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.domain_model.kg_draft.entities import (
    GraphContent,
    GraphEdge,
    GraphLayout,
    GraphNode,
    frozen_json,
)
from app.domain_model.kg_draft.exceptions import GraphRulesViolated, Violation
from app.domain_model.kg_draft.value_objects import (
    NodeKind,
    NodePosition,
    RelationshipKind,
    Viewport,
)

STRUCTURAL = "structural"
CONTRACT = "contract"
BACKEND_INTEGRITY = "backend-integrity"
REGISTRY = "registry"
VERSION = "version"

# rule id -> (title, source)
RULE_CATALOG: dict[str, tuple[str, str]] = {
    "NODE_ID_UNIQUE": ("Node ids are unique within the graph", STRUCTURAL),
    "EDGE_ID_UNIQUE": ("Edge ids are unique within the graph", STRUCTURAL),
    "NODE_KIND_SUPPORTED": ("Node kind is one of the 18 V2 kinds", CONTRACT),
    "EDGE_KIND_SUPPORTED": ("Relationship kind is one of the 23 V2 kinds", CONTRACT),
    "EDGE_ENDPOINTS_EXIST": ("Edge source and target are nodes of this graph", STRUCTURAL),
    "METADATA_IS_JSON": (
        "properties is a JSON object and source_refs a list of JSON objects",
        STRUCTURAL,
    ),
    "LAYOUT_VALUES_VALID": ("Positions and viewport are finite; zoom > 0", STRUCTURAL),
    "LAYOUT_REFERENCES_NODES": (
        "Every layout position belongs to a node of this graph",
        BACKEND_INTEGRITY,
    ),
    "RELATIONSHIP_ENDPOINT_KINDS": ("Approved source/target node kinds", REGISTRY),
    "RELATIONSHIP_SELF_LOOPS": ("Approved self-loop policy", REGISTRY),
    "RELATIONSHIP_DUPLICATES": ("Approved duplicate-relationship policy", REGISTRY),
    "RELATIONSHIP_CARDINALITY": ("Approved cardinality limits", REGISTRY),
    "RELATIONSHIP_REQUIRED_PROPERTIES": ("Approved required edge properties", REGISTRY),
    "RELATIONSHIP_CYCLES": ("Approved cycle policy (e.g. no circular prerequisites)", REGISTRY),
    # Version and concurrency rules: checked by entities.py, listed for reporting.
    "ONLY_DRAFT_CAN_CHANGE": ("Only a draft can change", VERSION),
    "PUBLISHED_NEVER_CHANGES": ("Published versions never change", VERSION),
    "EXPECTED_EDIT_REVISION_IS_CURRENT": (
        "expected_edit_revision equals the stored edit revision (optimistic concurrency)",
        VERSION,
    ),
    "CONTENT_CHANGE_CREATES_VERSION": (
        "A semantic change creates version n+1; layout-only edits do not",
        VERSION,
    ),
}


# --- Relationship registry -------------------------------------------------------------
class Policy(StrEnum):
    ALLOW = "allow"
    FORBID = "forbid"


APPROVED = "approved"
UNSPECIFIED = "unspecified"


@dataclass(frozen=True)
class RelationshipRule:
    """Everything the backend may enforce about one relationship kind.

    None / ALLOW / () mean "no rule": nothing is enforced for that aspect.
    Rules are enforced only when status is APPROVED.
    """

    kind: RelationshipKind
    status: str = UNSPECIFIED
    source_kinds: frozenset[NodeKind] | None = None
    target_kinds: frozenset[NodeKind] | None = None
    directed: bool = True
    max_outgoing_per_source: int | None = None
    max_incoming_per_target: int | None = None
    self_loops: Policy = Policy.ALLOW
    duplicates: Policy = Policy.ALLOW
    cycles: Policy = Policy.ALLOW
    cycle_error_code: str = "RELATIONSHIP_CYCLE"
    required_properties: tuple[str, ...] = ()
    rationale: str = ""

    @property
    def enforced(self) -> bool:
        return self.status == APPROVED


def _registry() -> dict[RelationshipKind, RelationshipRule]:
    rules = {kind: RelationshipRule(kind) for kind in RelationshipKind}
    rules[RelationshipKind.PREREQUISITE_FOR] = RelationshipRule(
        RelationshipKind.PREREQUISITE_FOR,
        status=APPROVED,
        self_loops=Policy.FORBID,
        cycles=Policy.FORBID,
        cycle_error_code="PREREQUISITE_CYCLE",
        rationale=(
            "Retained from the approved V1 rule 'no circular prerequisites', adapted "
            "from 'prerequisite' edges between SLOs to PREREQUISITE_FOR between any nodes."
        ),
    )
    return rules


RELATIONSHIP_RULES: dict[RelationshipKind, RelationshipRule] = _registry()


# PROPOSED, NOT ENFORCED. Source/target node kinds per relationship as implemented
# in the sibling ITS_complete backend (backend/app/services/kg_graph.py,
# EDGE_ENDPOINTS). Recorded here as the leading candidate for approval; to adopt it,
# copy an entry into RELATIONSHIP_RULES with status=APPROVED.
_LEARNING = frozenset({NodeKind.SLO, NodeKind.TOPIC, NodeKind.SUBTOPIC, NodeKind.CONTENT_ITEM})
_EDITOR = frozenset({NodeKind.GRADE_LEVEL, NodeKind.SUBJECT}) | _LEARNING
_K = NodeKind
PROPOSED_ENDPOINT_KINDS: dict[RelationshipKind, tuple[frozenset[NodeKind], frozenset[NodeKind]]] = {
    RelationshipKind.HAS_DOMAIN: (frozenset({_K.CURRICULUM}), frozenset({_K.DEVELOPMENT_DOMAIN})),
    RelationshipKind.HAS_AREA: (frozenset({_K.DEVELOPMENT_DOMAIN}), frozenset({_K.AREA})),
    RelationshipKind.HAS_ABSTRACT_KNOWLEDGE: (
        frozenset({_K.AREA}),
        frozenset({_K.ABSTRACT_KNOWLEDGE}),
    ),
    RelationshipKind.SPECIALISED_AS: (
        frozenset({_K.ABSTRACT_KNOWLEDGE}),
        frozenset({_K.CONCRETE_KNOWLEDGE}),
    ),
    RelationshipKind.HAS_SUBJECT: (frozenset({_K.CONCRETE_KNOWLEDGE}), frozenset({_K.SUBJECT})),
    RelationshipKind.HAS_SKILL_FAMILY: (frozenset({_K.AREA}), frozenset({_K.SKILL_FAMILY})),
    RelationshipKind.HAS_SKILL: (frozenset({_K.SKILL_FAMILY}), frozenset({_K.TRANSFERABLE_SKILL})),
    RelationshipKind.HAS_GRADE_ORGANISATION: (
        frozenset({_K.CURRICULUM}),
        frozenset({_K.GRADE_ORGANISATION}),
    ),
    RelationshipKind.HAS_STAGE: (
        frozenset({_K.CURRICULUM, _K.GRADE_ORGANISATION}),
        frozenset({_K.GRADE_STAGE}),
    ),
    RelationshipKind.HAS_GRADE: (frozenset({_K.GRADE_STAGE}), frozenset({_K.GRADE_LEVEL})),
    RelationshipKind.FOR_SUBJECT: (
        frozenset({_K.GRADE_SUBJECT, _K.TOPIC}),
        frozenset({_K.SUBJECT}),
    ),
    RelationshipKind.HAS_OFFERING: (
        frozenset({_K.GRADE_LEVEL, _K.TOPIC}),
        frozenset({_K.GRADE_SUBJECT, _K.SUBJECT}),
    ),
    RelationshipKind.HAS_TOPIC: (_EDITOR, _LEARNING),
    RelationshipKind.HAS_SUBTOPIC: (_EDITOR, _EDITOR),
    RelationshipKind.INCLUDES_CONTENT: (_EDITOR, _EDITOR | {_K.TRANSFERABLE_SKILL}),
    RelationshipKind.HAS_SLO: (_EDITOR | {_K.GRADE_SUBJECT}, frozenset({_K.SLO})),
    RelationshipKind.PRIMARY_TOPIC: (frozenset({_K.SLO}), frozenset({_K.TOPIC})),
    RelationshipKind.ANCHORED_IN: (frozenset({_K.SLO}), frozenset({_K.SUBTOPIC, _K.CONTENT_ITEM})),
    RelationshipKind.COVERS: (frozenset({_K.SLO}), frozenset({_K.CONTENT_ITEM})),
    RelationshipKind.PREREQUISITE_FOR: (_LEARNING, _LEARNING),
    RelationshipKind.HAS_SEQUENCE: (
        frozenset({_K.LEARNING_SEQUENCE}),
        frozenset({_K.SEQUENCE_ITEM}),
    ),
    RelationshipKind.HAS_ITEM: (frozenset({_K.LEARNING_SEQUENCE}), frozenset({_K.SEQUENCE_ITEM})),
    RelationshipKind.TARGETS_SLO: (frozenset({_K.SEQUENCE_ITEM}), frozenset({_K.SLO})),
}


# --- Input specs (as submitted, before integrity validation) ---------------------------
@dataclass(frozen=True)
class NodeSpec:
    id: uuid.UUID
    kind: str
    properties: Any = field(default_factory=dict)
    source_refs: Any = field(default_factory=list)


@dataclass(frozen=True)
class EdgeSpec:
    id: uuid.UUID
    source: uuid.UUID
    target: uuid.UUID
    kind: str
    properties: Any = field(default_factory=dict)
    source_refs: Any = field(default_factory=list)


@dataclass(frozen=True)
class LayoutSpec:
    positions: Mapping[uuid.UUID, tuple[float, float]]
    viewport: tuple[float, float, float]


# --- Results ------------------------------------------------------------------------------
@dataclass(frozen=True)
class RuleResult:
    rule: str
    title: str
    source: str
    passed: bool
    violations: tuple[Violation, ...] = ()

    def as_dict(self) -> dict:
        return {
            "rule": self.rule,
            "title": self.title,
            "source": self.source,
            "result": "passed" if self.passed else "failed",
            "violations": [v.as_dict() for v in self.violations],
        }


def rule_result(rule: str, passed: bool, violations: Iterable[Violation] = ()) -> RuleResult:
    title, source = RULE_CATALOG[rule]
    return RuleResult(rule, title, source, passed, tuple(violations))


@dataclass
class GraphValidation:
    results: list[RuleResult] = field(default_factory=list)
    content: GraphContent | None = None
    layout: GraphLayout | None = None

    @property
    def violations(self) -> list[Violation]:
        return [v for r in self.results for v in r.violations]

    @property
    def ok(self) -> bool:
        return not self.violations

    def raise_if_invalid(self) -> None:
        if not self.ok:
            raise GraphRulesViolated(self.violations)


def _check(results: list[RuleResult], rule: str, violations: list[Violation]) -> None:
    results.append(rule_result(rule, not violations, violations))


def _json_problem(value: Any, path: str, depth: int = 0) -> str | None:
    """Return a description of the first non-JSON value, or None if all is valid JSON."""
    if depth > 64:
        return f"{path}: nesting deeper than 64 levels"
    if value is None or isinstance(value, bool | str):
        return None
    if isinstance(value, int):
        return None
    if isinstance(value, float):
        return None if math.isfinite(value) else f"{path}: NaN and Infinity are not JSON"
    if isinstance(value, list):
        for i, item in enumerate(value):
            problem = _json_problem(item, f"{path}[{i}]", depth + 1)
            if problem:
                return problem
        return None
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                return f"{path}: object keys must be strings"
            problem = _json_problem(item, f"{path}.{key}", depth + 1)
            if problem:
                return problem
        return None
    return f"{path}: {type(value).__name__} is not a JSON value"


def _metadata_violations(owner: str, item_id: uuid.UUID, props: Any, refs: Any) -> list:
    problems = []
    if not isinstance(props, dict):
        problems.append("properties must be a JSON object")
    elif problem := _json_problem(props, "properties"):
        problems.append(problem)
    if not isinstance(refs, list | tuple) or not all(isinstance(r, dict) for r in refs):
        problems.append("source_refs must be an array of JSON objects")
    elif problem := _json_problem(list(refs), "source_refs"):
        problems.append(problem)
    return [
        Violation(
            "METADATA_IS_JSON",
            "INVALID_METADATA",
            f"{owner} {item_id}: {p}.",
            {owner: str(item_id), "problem": p},
        )
        for p in problems
    ]


def _validate_registry(
    results: list[RuleResult],
    nodes: dict[uuid.UUID, NodeKind],
    edges: list[tuple[EdgeSpec, RelationshipKind]],
    registry: Mapping[RelationshipKind, RelationshipRule],
) -> None:
    by_kind: dict[RelationshipKind, list[EdgeSpec]] = defaultdict(list)
    for spec, kind in edges:
        by_kind[kind].append(spec)

    endpoint, loops, dups, card, required, cycles = [], [], [], [], [], []
    for kind, specs in by_kind.items():
        rule = registry[kind]
        if not rule.enforced:
            continue
        for e in specs:
            if rule.source_kinds is not None and nodes[e.source] not in rule.source_kinds:
                endpoint.append(
                    Violation(
                        "RELATIONSHIP_ENDPOINT_KINDS",
                        "RELATIONSHIP_SOURCE_KIND_NOT_ALLOWED",
                        f"{kind} cannot start at a {nodes[e.source]} node.",
                        {"edge": str(e.id), "kind": kind, "source_kind": nodes[e.source]},
                    )
                )
            if rule.target_kinds is not None and nodes[e.target] not in rule.target_kinds:
                endpoint.append(
                    Violation(
                        "RELATIONSHIP_ENDPOINT_KINDS",
                        "RELATIONSHIP_TARGET_KIND_NOT_ALLOWED",
                        f"{kind} cannot end at a {nodes[e.target]} node.",
                        {"edge": str(e.id), "kind": kind, "target_kind": nodes[e.target]},
                    )
                )
            if rule.self_loops is Policy.FORBID and e.source == e.target:
                loops.append(
                    Violation(
                        "RELATIONSHIP_SELF_LOOPS",
                        "SELF_LOOP_NOT_ALLOWED",
                        f"A {kind} relationship cannot connect node {e.source} to itself.",
                        {"edge": str(e.id), "kind": kind, "node": str(e.source)},
                    )
                )
            missing = [p for p in rule.required_properties if p not in (e.properties or {})]
            if missing:
                required.append(
                    Violation(
                        "RELATIONSHIP_REQUIRED_PROPERTIES",
                        "RELATIONSHIP_PROPERTY_MISSING",
                        f"{kind} edge {e.id} is missing {', '.join(missing)}.",
                        {"edge": str(e.id), "kind": kind, "missing": missing},
                    )
                )
        if rule.duplicates is Policy.FORBID:
            pair = (
                (lambda e: (e.source, e.target))
                if rule.directed
                else (lambda e: frozenset((e.source, e.target)))
            )
            counts = Counter(pair(e) for e in specs)
            for key, n in counts.items():
                if n > 1:
                    dups.append(
                        Violation(
                            "RELATIONSHIP_DUPLICATES",
                            "DUPLICATE_RELATIONSHIP",
                            f"The same {kind} relationship appears {n} times.",
                            {"kind": kind, "endpoints": sorted(str(x) for x in key), "count": n},
                        )
                    )
        for limit, side, code in (
            (rule.max_outgoing_per_source, "source", "outgoing"),
            (rule.max_incoming_per_target, "target", "incoming"),
        ):
            if limit is None:
                continue
            counts = Counter(getattr(e, side) for e in specs)
            for node_id, n in counts.items():
                if n > limit:
                    card.append(
                        Violation(
                            "RELATIONSHIP_CARDINALITY",
                            "RELATIONSHIP_CARDINALITY_EXCEEDED",
                            f"Node {node_id} has {n} {code} {kind} relationships (max {limit}).",
                            {"kind": kind, "node": str(node_id), "count": n, "max": limit},
                        )
                    )
        if rule.cycles is Policy.FORBID:
            cycle = find_cycle(
                (str(e.source), str(e.target)) for e in specs if e.source != e.target
            )
            if cycle is not None:
                cycles.append(
                    Violation(
                        "RELATIONSHIP_CYCLES",
                        rule.cycle_error_code,
                        f"{kind} relationships form a cycle: " + " -> ".join(cycle) + ".",
                        {"kind": kind, "cycle": cycle},
                    )
                )

    _check(results, "RELATIONSHIP_ENDPOINT_KINDS", endpoint)
    _check(results, "RELATIONSHIP_SELF_LOOPS", loops)
    _check(results, "RELATIONSHIP_DUPLICATES", dups)
    _check(results, "RELATIONSHIP_CARDINALITY", card)
    _check(results, "RELATIONSHIP_REQUIRED_PROPERTIES", required)
    _check(results, "RELATIONSHIP_CYCLES", cycles)


def validate_graph(
    nodes: Iterable[NodeSpec],
    edges: Iterable[EdgeSpec],
    layout: LayoutSpec,
    registry: Mapping[RelationshipKind, RelationshipRule] = RELATIONSHIP_RULES,
) -> GraphValidation:
    """Check every integrity rule; on success also build the domain objects."""
    nodes = list(nodes)
    edges = list(edges)
    results: list[RuleResult] = []

    # NODE_ID_UNIQUE / EDGE_ID_UNIQUE
    for rule, code, items, label in (
        ("NODE_ID_UNIQUE", "DUPLICATE_NODE_ID", nodes, "node"),
        ("EDGE_ID_UNIQUE", "DUPLICATE_EDGE_ID", edges, "edge"),
    ):
        counts = Counter(i.id for i in items)
        _check(
            results,
            rule,
            [
                Violation(
                    rule, code, f"The {label} id {i} is used {n} times.", {"id": str(i), "count": n}
                )
                for i, n in counts.items()
                if n > 1
            ],
        )

    # NODE_KIND_SUPPORTED
    node_kinds: dict[uuid.UUID, NodeKind] = {}
    violations = []
    for n in nodes:
        if n.kind in NodeKind.values():
            node_kinds.setdefault(n.id, NodeKind(n.kind))
        else:
            violations.append(
                Violation(
                    "NODE_KIND_SUPPORTED",
                    "NODE_KIND_UNSUPPORTED",
                    f"Node kind '{n.kind}' is not supported.",
                    {"node": str(n.id), "kind": n.kind},
                )
            )
    _check(results, "NODE_KIND_SUPPORTED", violations)

    # EDGE_KIND_SUPPORTED
    valid_kind_edges: list[tuple[EdgeSpec, RelationshipKind]] = []
    violations = []
    for e in edges:
        if e.kind in RelationshipKind.values():
            valid_kind_edges.append((e, RelationshipKind(e.kind)))
        else:
            violations.append(
                Violation(
                    "EDGE_KIND_SUPPORTED",
                    "EDGE_KIND_UNSUPPORTED",
                    f"Relationship kind '{e.kind}' is not supported.",
                    {"edge": str(e.id), "kind": e.kind},
                )
            )
    _check(results, "EDGE_KIND_SUPPORTED", violations)

    # EDGE_ENDPOINTS_EXIST
    node_ids = {n.id for n in nodes}
    violations = []
    for e in edges:
        for end, code in ((e.source, "EDGE_SOURCE_NOT_FOUND"), (e.target, "EDGE_TARGET_NOT_FOUND")):
            if end not in node_ids:
                side = "source" if code == "EDGE_SOURCE_NOT_FOUND" else "target"
                violations.append(
                    Violation(
                        "EDGE_ENDPOINTS_EXIST",
                        code,
                        f"Edge {e.id} {side} {end} is not a node of this graph.",
                        {"edge": str(e.id), side: str(end)},
                    )
                )
    _check(results, "EDGE_ENDPOINTS_EXIST", violations)

    # METADATA_IS_JSON
    violations = []
    for n in nodes:
        violations += _metadata_violations("node", n.id, n.properties, n.source_refs)
    for e in edges:
        violations += _metadata_violations("edge", e.id, e.properties, e.source_refs)
    _check(results, "METADATA_IS_JSON", violations)

    # LAYOUT_VALUES_VALID
    positions: dict[uuid.UUID, NodePosition] = {}
    violations = []
    for node_id, (x, y) in layout.positions.items():
        try:
            positions[node_id] = NodePosition(x, y)
        except ValueError as exc:
            violations.append(
                Violation(
                    "LAYOUT_VALUES_VALID",
                    "INVALID_POSITION",
                    f"Position of {node_id}: {exc}.",
                    {"node": str(node_id)},
                )
            )
    viewport = None
    try:
        viewport = Viewport(*layout.viewport)
    except ValueError as exc:
        violations.append(
            Violation("LAYOUT_VALUES_VALID", "INVALID_VIEWPORT", f"Viewport: {exc}.", {})
        )
    _check(results, "LAYOUT_VALUES_VALID", violations)

    # LAYOUT_REFERENCES_NODES (backend integrity policy, see module docstring)
    _check(
        results,
        "LAYOUT_REFERENCES_NODES",
        [
            Violation(
                "LAYOUT_REFERENCES_NODES",
                "LAYOUT_UNKNOWN_NODE",
                f"layout.positions has an entry for {node_id}, which is not a node of this graph.",
                {"node": str(node_id)},
            )
            for node_id in layout.positions
            if node_id not in node_ids
        ],
    )

    # Relationship registry: only edges whose kind and both endpoints are valid.
    checkable = [
        (e, k) for e, k in valid_kind_edges if e.source in node_kinds and e.target in node_kinds
    ]
    _validate_registry(results, node_kinds, checkable, registry)

    validation = GraphValidation(results=results)
    if validation.ok:
        validation.content = GraphContent(
            nodes=tuple(
                GraphNode(
                    n.id,
                    NodeKind(n.kind),
                    frozen_json(n.properties),
                    tuple(frozen_json(list(n.source_refs))),
                )
                for n in nodes
            ),
            edges=tuple(
                GraphEdge(
                    e.id,
                    e.source,
                    e.target,
                    RelationshipKind(e.kind),
                    frozen_json(e.properties),
                    tuple(frozen_json(list(e.source_refs))),
                )
                for e in edges
            ),
        )
        assert viewport is not None
        validation.layout = GraphLayout(positions=positions, viewport=viewport)
    return validation


def find_cycle(edges: Iterable[tuple[str, str]]) -> list[str] | None:
    """Return one directed cycle as [a, b, ..., a], or None. Iterative DFS."""
    graph: dict[str, list[str]] = {}
    for a, b in sorted(set(edges)):
        graph.setdefault(a, []).append(b)
        graph.setdefault(b, [])

    white, grey, black = 0, 1, 2
    color = dict.fromkeys(graph, white)
    for root in graph:
        if color[root] != white:
            continue
        path: list[str] = [root]
        stack = [iter(graph[root])]
        color[root] = grey
        while stack:
            nxt = next(stack[-1], None)
            if nxt is None:
                color[path.pop()] = black
                stack.pop()
            elif color[nxt] == grey:
                return path[path.index(nxt) :] + [nxt]
            elif color[nxt] == white:
                color[nxt] = grey
                path.append(nxt)
                stack.append(iter(graph[nxt]))
    return None
