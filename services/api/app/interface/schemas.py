"""Request and response shapes (transport level).

The request model V2GraphSave implements docs/contracts/V2GraphSave.schema.json
(JSON Schema Draft 2020-12, supplied by the frontend team) exactly:

- additionalProperties: false at every level that declares it  -> extra="forbid"
- JSON Schema defaults are annotations, so they are implemented explicitly here
  (schema_version 2, nodes [], edges [], properties {}, source_refs [], positions {})
- no silent coercion: Pydantic's lax mode would turn "3" into 3 or "true" into True.
  Each scalar therefore uses an explicit validator that accepts exactly what JSON
  Schema accepts (e.g. "integer" = a JSON number with no fractional part, never a
  string or a boolean; "format": "uuid" = the canonical 8-4-4-4-12 hex form).

Graph *integrity* (unique ids, existing edge endpoints, layout references, cycles)
is not a transport concern; it is checked by the domain (domain_model/kg_draft/rules.py).
"""

from __future__ import annotations

import math
import re
import uuid
from datetime import datetime
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainValidator,
    WithJsonSchema,
    model_validator,
)
from pydantic_core import PydanticCustomError

from app.domain_model.kg_draft.value_objects import NodeKind, RelationshipKind

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


# --- strict JSON-Schema scalars -------------------------------------------------------
def _uuid(value: Any) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    if not isinstance(value, str) or not _UUID_RE.match(value):
        raise PydanticCustomError(
            "uuid_format", "must be a UUID string such as 3f2b6c1e-8d4a-4b7e-9f10-2a6c5e7d8b90"
        )
    return uuid.UUID(value)


def _number(value: Any) -> int | float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise PydanticCustomError("number_type", "must be a JSON number")
    if isinstance(value, float) and not math.isfinite(value):
        raise PydanticCustomError("number_finite", "must be a finite number")
    return value


def _positive(value: int | float) -> int | float:
    if value <= 0:
        raise PydanticCustomError("greater_than", "must be greater than 0")
    return value


def _non_negative_integer(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise PydanticCustomError("int_type", "must be an integer")
    if isinstance(value, float):
        if not (math.isfinite(value) and value.is_integer()):
            raise PydanticCustomError("int_type", "must be an integer")
        value = int(value)  # JSON Schema: 3.0 is the integer 3
    if value < 0:
        raise PydanticCustomError("greater_than_equal", "must be greater than or equal to 0")
    return value


def _schema_version(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float) or value != 2:
        raise PydanticCustomError("const", "schema_version must be 2")
    return 2


def _title(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PydanticCustomError("string_type", "must be a string or null")
    if len(value) < 1:
        raise PydanticCustomError("string_too_short", "must not be empty (use null to clear it)")
    return value


def _json_object(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PydanticCustomError("dict_type", "must be a JSON object")
    return value


def _json_object_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise PydanticCustomError("list_type", "must be an array of JSON objects")
    for item in value:
        if not isinstance(item, dict):
            raise PydanticCustomError("dict_type", "every item must be a JSON object")
    return value


Uuid = Annotated[
    uuid.UUID, PlainValidator(_uuid), WithJsonSchema({"type": "string", "format": "uuid"})
]
Number = Annotated[int | float, PlainValidator(_number), WithJsonSchema({"type": "number"})]
PositiveNumber = Annotated[
    int | float,
    PlainValidator(_number),
    AfterValidator(_positive),
    WithJsonSchema({"type": "number", "exclusiveMinimum": 0}),
]
EditRevision = Annotated[
    int,
    PlainValidator(_non_negative_integer),
    WithJsonSchema({"type": "integer", "minimum": 0}),
]
SchemaVersion = Annotated[
    int, PlainValidator(_schema_version), WithJsonSchema({"const": 2, "default": 2})
]
Title = Annotated[
    str | None,
    PlainValidator(_title),
    WithJsonSchema({"type": ["string", "null"], "minLength": 1}),
]
JsonObject = Annotated[
    dict[str, Any], PlainValidator(_json_object), WithJsonSchema({"type": "object"})
]
JsonObjectList = Annotated[
    list[dict[str, Any]],
    PlainValidator(_json_object_list),
    WithJsonSchema({"type": "array", "items": {"type": "object"}}),
]


def _drop_default(schema: dict[str, Any]) -> None:
    schema.pop("default", None)


class _In(BaseModel):
    # additionalProperties: false
    model_config = ConfigDict(extra="forbid")


# --- V2GraphSave (request) ----------------------------------------------------------------
class V2Node(_In):
    id: Uuid
    kind: NodeKind
    properties: JsonObject = Field(default_factory=dict)
    source_refs: JsonObjectList = Field(default_factory=list)


class V2Edge(_In):
    id: Uuid
    source: Uuid
    target: Uuid
    kind: RelationshipKind
    properties: JsonObject = Field(default_factory=dict)
    source_refs: JsonObjectList = Field(default_factory=list)


class V2Content(_In):
    nodes: list[V2Node] = Field(default_factory=list)
    edges: list[V2Edge] = Field(default_factory=list)


class V2Position(_In):
    x: Number
    y: Number


class V2Viewport(_In):
    x: Number
    y: Number
    zoom: PositiveNumber


class V2Layout(_In):
    positions: dict[Uuid, V2Position] = Field(default_factory=dict)
    viewport: V2Viewport

    @model_validator(mode="before")
    @classmethod
    def _distinct_position_keys(cls, data: Any) -> Any:
        # "ABC..." and "abc..." are the same UUID; converting both would silently
        # keep only one of the two positions.
        if isinstance(data, dict) and isinstance(data.get("positions"), dict):
            keys = [k.lower() for k in data["positions"] if isinstance(k, str)]
            if len(keys) != len(set(keys)):
                raise PydanticCustomError(
                    "duplicate_key", "positions contains the same node UUID more than once"
                )
        return data


class V2GraphSave(_In):
    """Save request (POST and PUT). See docs/contracts/V2GraphSave.schema.json."""

    model_config = ConfigDict(extra="forbid", title="V2GraphSave")

    schema_version: SchemaVersion = 2
    expected_edit_revision: EditRevision
    # Optional and without a default in the contract: omitted (keep the stored title)
    # and explicit null (clear it) are different requests; see model_fields_set.
    title: Title = Field(default=None, json_schema_extra=_drop_default)
    content: V2Content
    layout: V2Layout

    @property
    def title_provided(self) -> bool:
        return "title" in self.model_fields_set


# --- Responses --------------------------------------------------------------------------
class GraphNodeOut(BaseModel):
    id: uuid.UUID
    kind: NodeKind
    properties: dict[str, Any]
    source_refs: list[dict[str, Any]]


class GraphEdgeOut(BaseModel):
    id: uuid.UUID
    source: uuid.UUID
    target: uuid.UUID
    kind: RelationshipKind
    properties: dict[str, Any]
    source_refs: list[dict[str, Any]]


class GraphContentOut(BaseModel):
    nodes: list[GraphNodeOut]
    edges: list[GraphEdgeOut]


class PositionOut(BaseModel):
    x: Number
    y: Number


class ViewportOut(BaseModel):
    x: Number
    y: Number
    zoom: Number


class GraphLayoutOut(BaseModel):
    positions: dict[uuid.UUID, PositionOut]
    viewport: ViewportOut


class KGDraftOut(BaseModel):
    """The current state of a draft. `content` and `layout` have exactly the request's
    shape, so a client can send them back with expected_edit_revision = edit_revision."""

    id: uuid.UUID = Field(description="Stable draft id")
    curriculum_id: str
    title: str | None
    schema_version: int
    edit_revision: int = Field(description="Send this as expected_edit_revision on the next save")
    version_id: uuid.UUID = Field(description="Current immutable semantic snapshot")
    version_number: int = Field(description="Semantic graph version (v1, v2, ...)")
    status: str
    based_on_version_id: uuid.UUID | None
    content: GraphContentOut
    layout: GraphLayoutOut = Field(description="Current layout (layout-only saves update it)")
    created_by: str
    created_at: datetime
    updated_by: str | None
    updated_at: datetime | None


class SaveChangesOut(BaseModel):
    previous_edit_revision: int
    content_changed: bool
    layout_changed: bool
    title_changed: bool
    version_created: bool
    outbox_event_id: uuid.UUID | None


class KGDraftSaveOut(KGDraftOut):
    changes: SaveChangesOut


class KGVersionOut(BaseModel):
    """One immutable snapshot: semantic content plus the layout at the time."""

    version_id: uuid.UUID
    draft_id: uuid.UUID
    curriculum_id: str
    number: int
    status: str
    based_on_version_id: uuid.UUID | None
    schema_version: int
    edit_revision: int | None = Field(description="Edit revision that created it (null: V1)")
    content: GraphContentOut
    layout: GraphLayoutOut
    created_by: str
    created_at: datetime


class DraftSummaryOut(BaseModel):
    id: uuid.UUID
    curriculum_id: str
    title: str | None
    edit_revision: int
    version_id: uuid.UUID | None
    version_number: int
    status: str | None
    node_count: int
    edge_count: int
    legacy_migration: str | None = Field(
        description="null: created via V2 | migrated | unsupported (isolated V1 draft)"
    )
    created_by: str
    created_at: datetime
    updated_by: str
    updated_at: datetime


class VersionSummaryOut(BaseModel):
    version_id: uuid.UUID
    draft_id: uuid.UUID
    number: int
    status: str
    based_on_version_id: uuid.UUID | None
    schema_version: int
    edit_revision: int | None
    created_by: str
    created_at: datetime
    node_count: int
    edge_count: int
    is_current: bool


class CurriculumOut(BaseModel):
    id: str
    title: str
    can_edit: bool


class SLOOut(BaseModel):
    id: str
    curriculum_id: str
    title: str


class MeOut(BaseModel):
    user_id: str
    display_name: str
    role: str
    editable_curricula: list[str]
    auth_mechanism: str = "development bearer token (temporary)"


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = {}
    request_id: str | None = None


class ErrorOut(BaseModel):
    error: ErrorBody
