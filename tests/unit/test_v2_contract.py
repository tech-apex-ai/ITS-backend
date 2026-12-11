"""Contract tests: the Pydantic request model must agree with the frontend's JSON Schema.

The schema file (docs/contracts/V2GraphSave.schema.json) is the independent reference.
Each payload is validated twice, by `jsonschema` (Draft 2020-12, format assertions on)
and by `V2GraphSave`, and both verdicts must match the expected one.
"""

import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from app.interface import examples
from app.interface.schemas import V2GraphSave

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "docs" / "contracts" / "V2GraphSave.schema.json"
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=Draft202012Validator.FORMAT_CHECKER)

N1 = "11111111-1111-4111-8111-111111111111"
N2 = "22222222-2222-4222-8222-222222222222"
E1 = "33333333-3333-4333-8333-333333333333"


def minimal() -> dict:
    return {
        "expected_edit_revision": 0,
        "content": {
            "nodes": [{"id": N1, "kind": "Topic"}, {"id": N2, "kind": "SLO"}],
            "edges": [{"id": E1, "source": N1, "target": N2, "kind": "HAS_SLO"}],
        },
        "layout": {"positions": {N1: {"x": 0, "y": 0}}, "viewport": {"x": 0, "y": 0, "zoom": 1}},
    }


def with_(path: str, value, base=None) -> dict:
    """Copy of `base` (default minimal()) with the dotted path set (or removed if ...)."""
    body = copy.deepcopy(base if base is not None else minimal())
    *parents, last = path.split(".")
    target = body
    for p in parents:
        target = target[int(p)] if p.isdigit() else target[p]
    key = int(last) if last.isdigit() else last
    if value is ...:
        del target[key]
    else:
        target[key] = value
    return body


VALID = {
    "minimal": minimal(),
    "full example": examples.CREATE,
    "semantic update example": examples.semantic_update(),
    "layout-only example": examples.layout_only(),
    "schema_version given": with_("schema_version", 2),
    "schema_version 2.0 (equal number)": with_("schema_version", 2.0),
    "revision 3.0 is a JSON integer": with_("expected_edit_revision", 3.0),
    "large revision": with_("expected_edit_revision", 2**40),
    "title string": with_("title", "Fractions"),
    "title single space": with_("title", " "),
    "title null": with_("title", None),
    "content empty object": with_("content", {}),
    "nodes omitted": with_("content.nodes", ...),
    "edges omitted": with_("content.edges", ...),
    "positions omitted": with_("layout.positions", ...),
    "positions empty": with_("layout.positions", {}),
    "uppercase uuid": with_("content.nodes.0.id", N1.upper()),
    "negative fractional coordinates": with_("layout.positions", {N1: {"x": -12.75, "y": -0.5}}),
    "huge zoom": with_("layout.viewport.zoom", 1e6),
    "tiny zoom": with_("layout.viewport.zoom", 1e-9),
    "nested properties and refs": with_(
        "content.nodes.0",
        {
            "id": N1,
            "kind": "Topic",
            "properties": {"a": {"b": [1, {"c": None}], "d": True}, "e": 1.5},
            "source_refs": [{"doc": "x", "pages": [1, 2]}, {}],
        },
    ),
    "every node kind": with_(
        "content",
        {
            "nodes": [
                {"id": f"00000000-0000-4000-8000-{i:012x}", "kind": k}
                for i, k in enumerate(SCHEMA["$defs"]["V2Node"]["properties"]["kind"]["enum"])
            ]
        },
    ),
    "every edge kind": with_(
        "content.edges",
        [
            {"id": f"00000000-0000-4000-9000-{i:012x}", "source": N1, "target": N2, "kind": k}
            for i, k in enumerate(SCHEMA["$defs"]["V2Edge"]["properties"]["kind"]["enum"])
        ],
    ),
    # Structure only: dangling references are a *domain* rule, not a schema rule.
    "edge to unknown node (schema-valid)": with_("content.edges.0.target", E1),
}

INVALID = {
    "missing expected_edit_revision": with_("expected_edit_revision", ...),
    "missing content": with_("content", ...),
    "missing layout": with_("layout", ...),
    "missing viewport": with_("layout.viewport", ...),
    "schema_version 1": with_("schema_version", 1),
    "schema_version string": with_("schema_version", "2"),
    "schema_version null": with_("schema_version", None),
    "negative revision": with_("expected_edit_revision", -1),
    "fractional revision": with_("expected_edit_revision", 1.5),
    "revision as string": with_("expected_edit_revision", "3"),
    "revision as boolean": with_("expected_edit_revision", True),
    "revision null": with_("expected_edit_revision", None),
    "empty title": with_("title", ""),
    "title number": with_("title", 5),
    "extra root field": with_("curriculum_id", "curriculum-math-06"),
    "extra content field": with_("content.extra", []),
    "extra layout field": with_("layout.zoom", 1),
    "extra viewport field": with_("layout.viewport.rotation", 0),
    "extra node field": with_("content.nodes.0.x", 10),
    "extra edge field": with_("content.edges.0.weight", 1),
    "extra position field": with_(f"layout.positions.{N1}", {"x": 0, "y": 0, "z": 0}),
    "node id not a uuid": with_("content.nodes.0.id", "SLO-MATH-001"),
    "node id without hyphens": with_("content.nodes.0.id", N1.replace("-", "")),
    "node id urn form": with_("content.nodes.0.id", f"urn:uuid:{N1}"),
    "node id braces": with_("content.nodes.0.id", "{" + N1 + "}"),
    "node id integer": with_("content.nodes.0.id", 7),
    "edge source not a uuid": with_("content.edges.0.source", "n1"),
    "edge target missing": with_("content.edges.0.target", ...),
    "node kind missing": with_("content.nodes.0.kind", ...),
    "unsupported node kind": with_("content.nodes.0.kind", "Lesson"),
    "node kind wrong case": with_("content.nodes.0.kind", "slo"),
    "unsupported edge kind": with_("content.edges.0.kind", "prerequisite"),
    "properties null": with_("content.nodes.0.properties", None),
    "properties array": with_("content.nodes.0.properties", []),
    "source_refs object": with_("content.nodes.0.source_refs", {}),
    "source_refs of strings": with_("content.edges.0.source_refs", ["page 3"]),
    "nodes not an array": with_("content.nodes", {}),
    "edges null": with_("content.edges", None),
    "position key not a uuid": with_("layout.positions", {"node-1": {"x": 0, "y": 0}}),
    "position missing y": with_(f"layout.positions.{N1}", {"x": 0}),
    "position x string": with_(f"layout.positions.{N1}", {"x": "10", "y": 0}),
    "position x boolean": with_(f"layout.positions.{N1}", {"x": True, "y": 0}),
    "zoom zero": with_("layout.viewport.zoom", 0),
    "zoom negative": with_("layout.viewport.zoom", -1),
    "zoom string": with_("layout.viewport.zoom", "1"),
    "viewport missing zoom": with_("layout.viewport.zoom", ...),
    "root not an object": [],
}


def pydantic_accepts(payload) -> bool:
    try:
        V2GraphSave.model_validate(payload)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize("payload", VALID.values(), ids=VALID.keys())
def test_valid_payloads_accepted_by_schema_and_model(payload):
    assert VALIDATOR.is_valid(payload), list(VALIDATOR.iter_errors(payload))
    assert pydantic_accepts(payload)


@pytest.mark.parametrize("payload", INVALID.values(), ids=INVALID.keys())
def test_invalid_payloads_rejected_by_schema_and_model(payload):
    assert not VALIDATOR.is_valid(payload)
    assert not pydantic_accepts(payload)


def test_defaults_are_applied_explicitly():
    body = V2GraphSave.model_validate(
        {"expected_edit_revision": 0, "content": {"nodes": [{"id": N1, "kind": "Topic"}]},
         "layout": {"viewport": {"x": 0, "y": 0, "zoom": 1}}}
    )  # fmt: skip
    assert body.schema_version == 2
    assert body.content.edges == []
    assert body.layout.positions == {}
    assert body.content.nodes[0].properties == {}
    assert body.content.nodes[0].source_refs == []
    assert body.title is None and body.title_provided is False


def test_explicit_null_title_is_distinguished_from_omission():
    body = V2GraphSave.model_validate(with_("title", None))
    assert body.title is None and body.title_provided is True


def test_no_silent_coercion_of_numbers():
    body = V2GraphSave.model_validate(
        with_(f"layout.positions.{N1}", {"x": 5, "y": -2.25}, with_("expected_edit_revision", 4.0))
    )
    position = next(iter(body.layout.positions.values()))
    assert (position.x, type(position.x)) == (5, int)  # an integer stays an integer
    assert position.y == -2.25
    assert body.expected_edit_revision == 4 and type(body.expected_edit_revision) is int


def test_case_variants_of_one_position_key_are_rejected():
    node = "abcdef01-2345-4678-89ab-cdef01234567"
    payload = with_("content.nodes.0.id", node)
    payload = with_(
        "layout.positions", {node: {"x": 0, "y": 0}, node.upper(): {"x": 1, "y": 1}}, payload
    )
    assert VALIDATOR.is_valid(payload)  # two distinct strings to JSON Schema
    assert not pydantic_accepts(payload)  # same UUID: accepting would silently drop one


def test_openapi_request_schema_matches_contract_enums_and_required_fields():
    from app.main import app

    components = app.openapi()["components"]["schemas"]
    root = components["V2GraphSave"]
    assert set(root["required"]) == set(SCHEMA["required"])
    assert root["additionalProperties"] is False
    assert set(components["NodeKind"]["enum"]) == set(
        SCHEMA["$defs"]["V2Node"]["properties"]["kind"]["enum"]
    )
    assert set(components["RelationshipKind"]["enum"]) == set(
        SCHEMA["$defs"]["V2Edge"]["properties"]["kind"]["enum"]
    )
    for name in ("V2Node", "V2Edge", "V2Content", "V2Layout", "V2Position", "V2Viewport"):
        assert components[name]["additionalProperties"] is False, name
