"""Swagger examples for the V2 KG draft endpoints (also used by tests and docs).

A small Grade 6 mathematics graph with several node kinds. Relationship directions
follow the candidate endpoint table recorded in rules.PROPOSED_ENDPOINT_KINDS
(observed in the ITS_complete frontend/backend); only PREREQUISITE_FOR carries an
approved rule in this repository. Ids are fixed so the examples can be replayed.
"""

from __future__ import annotations

import copy
from typing import Any

SUBJECT = "a0000000-0000-4000-8000-000000000001"
TOPIC = "a0000000-0000-4000-8000-000000000002"
SUBTOPIC = "a0000000-0000-4000-8000-000000000003"
SLO_FRACTIONS = "a0000000-0000-4000-8000-000000000004"
SLO_ADD = "a0000000-0000-4000-8000-000000000005"
CONTENT = "a0000000-0000-4000-8000-000000000006"
SLO_SUBTRACT = "a0000000-0000-4000-8000-000000000007"
MISSING_NODE = "a0000000-0000-4000-8000-0000000000ff"

SOURCE_DOC = "Grade 6 Mathematics Curriculum (demo)"

CREATE: dict[str, Any] = {
    "schema_version": 2,
    "expected_edit_revision": 0,
    "title": "Grade 6 fractions (demo)",
    "content": {
        "nodes": [
            {"id": SUBJECT, "kind": "Subject", "properties": {"name": "Mathematics"}},
            {"id": TOPIC, "kind": "Topic", "properties": {"name": "Fractions"}},
            {"id": SUBTOPIC, "kind": "Subtopic", "properties": {"name": "Adding fractions"}},
            {
                "id": SLO_FRACTIONS,
                "kind": "SLO",
                "properties": {
                    "slo_id": "SLO-MATH-003",
                    "statement": "Understand a fraction as part of a whole",
                    "bloom": {"level": 2, "verb": "understand"},
                },
                "source_refs": [{"document": SOURCE_DOC, "page": 12, "section": "3.1"}],
            },
            {
                "id": SLO_ADD,
                "kind": "SLO",
                "properties": {
                    "slo_id": "SLO-MATH-004",
                    "statement": "Add fractions with unlike denominators",
                },
                "source_refs": [{"document": SOURCE_DOC, "page": 14, "section": "3.3"}],
            },
            {
                "id": CONTENT,
                "kind": "ContentItem",
                "properties": {"name": "Fraction strips activity", "tags": ["hands-on"]},
            },
        ],
        "edges": [
            {
                "id": "e0000000-0000-4000-8000-000000000001",
                "source": SUBJECT,
                "target": TOPIC,
                "kind": "HAS_TOPIC",
            },
            {
                "id": "e0000000-0000-4000-8000-000000000002",
                "source": TOPIC,
                "target": SUBTOPIC,
                "kind": "HAS_SUBTOPIC",
            },
            {
                "id": "e0000000-0000-4000-8000-000000000003",
                "source": SUBTOPIC,
                "target": SLO_FRACTIONS,
                "kind": "HAS_SLO",
            },
            {
                "id": "e0000000-0000-4000-8000-000000000004",
                "source": SUBTOPIC,
                "target": SLO_ADD,
                "kind": "HAS_SLO",
            },
            {
                "id": "e0000000-0000-4000-8000-000000000005",
                "source": SLO_FRACTIONS,
                "target": SLO_ADD,
                "kind": "PREREQUISITE_FOR",
                "properties": {"strength": "required"},
            },
            {
                "id": "e0000000-0000-4000-8000-000000000006",
                "source": SUBTOPIC,
                "target": CONTENT,
                "kind": "INCLUDES_CONTENT",
            },
            {
                "id": "e0000000-0000-4000-8000-000000000007",
                "source": SLO_ADD,
                "target": CONTENT,
                "kind": "COVERS",
                "source_refs": [{"document": SOURCE_DOC, "page": 15}],
            },
        ],
    },
    "layout": {
        "positions": {
            SUBJECT: {"x": 0, "y": 0},
            TOPIC: {"x": 260, "y": 0},
            SUBTOPIC: {"x": 520, "y": 0},
            SLO_FRACTIONS: {"x": 780, "y": -120.5},
            SLO_ADD: {"x": 780, "y": 120.5},
            CONTENT: {"x": 1040, "y": 120.5},
        },
        "viewport": {"x": -40, "y": 25, "zoom": 0.8},
    },
}


def semantic_update(expected_edit_revision: int = 1) -> dict[str, Any]:
    """Adds an SLO and a prerequisite, and edits a property: a new semantic version."""
    body = copy.deepcopy(CREATE)
    body["expected_edit_revision"] = expected_edit_revision
    body["content"]["nodes"].append(
        {
            "id": SLO_SUBTRACT,
            "kind": "SLO",
            "properties": {"slo_id": "SLO-MATH-005", "statement": "Subtract unlike fractions"},
            "source_refs": [{"document": SOURCE_DOC, "page": 16}],
        }
    )
    body["content"]["edges"].append(
        {
            "id": "e0000000-0000-4000-8000-000000000008",
            "source": SLO_ADD,
            "target": SLO_SUBTRACT,
            "kind": "PREREQUISITE_FOR",
        }
    )
    body["content"]["nodes"][1]["properties"]["name"] = "Fractions and operations"
    body["layout"]["positions"][SLO_SUBTRACT] = {"x": 1040, "y": 300}
    return body


def layout_only(expected_edit_revision: int = 2) -> dict[str, Any]:
    """Same content as semantic_update, nodes moved and zoomed: no new version."""
    body = semantic_update(expected_edit_revision)
    body.pop("title")  # omitted title = keep the stored title
    body["layout"]["positions"][SLO_ADD] = {"x": 812.25, "y": 160}
    body["layout"]["positions"][CONTENT] = {"x": -150, "y": -75.5}
    body["layout"]["viewport"] = {"x": 10, "y": -30, "zoom": 1.25}
    return body


def invalid_edge(expected_edit_revision: int = 2) -> dict[str, Any]:
    body = semantic_update(expected_edit_revision)
    body["content"]["edges"].append(
        {
            "id": "e0000000-0000-4000-8000-0000000000ff",
            "source": SLO_ADD,
            "target": MISSING_NODE,
            "kind": "COVERS",
        }
    )
    return body


def prerequisite_cycle(expected_edit_revision: int = 2) -> dict[str, Any]:
    body = semantic_update(expected_edit_revision)
    body["content"]["edges"].append(
        {
            "id": "e0000000-0000-4000-8000-0000000000fe",
            "source": SLO_SUBTRACT,
            "target": SLO_FRACTIONS,
            "kind": "PREREQUISITE_FOR",
        }
    )
    return body


POST_EXAMPLES = {
    "create": {
        "summary": "1. Create a draft with a V2 graph (expected_edit_revision 0)",
        "value": CREATE,
    },
    "empty": {
        "summary": "Create an empty draft (content and positions may be empty)",
        "value": {
            "expected_edit_revision": 0,
            "content": {},
            "layout": {"viewport": {"x": 0, "y": 0, "zoom": 1}},
        },
    },
}
PUT_EXAMPLES = {
    "semantic": {
        "summary": "2. Semantic update (revision 1 -> 2, new version v2)",
        "value": semantic_update(1),
    },
    "layout_only": {
        "summary": "3. Layout-only update (revision 2 -> 3, no new version)",
        "value": layout_only(2),
    },
    "stale": {
        "summary": "4. Stale revision -> 409 EDIT_REVISION_CONFLICT",
        "value": semantic_update(1),
    },
    "invalid_edge": {
        "summary": "5. Edge to a node that does not exist -> 422",
        "value": invalid_edge(3),
    },
    "cycle": {
        "summary": "6. Circular PREREQUISITE_FOR -> 422 PREREQUISITE_CYCLE",
        "value": prerequisite_cycle(3),
    },
}
