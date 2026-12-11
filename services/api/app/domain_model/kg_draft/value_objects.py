"""Value objects for the KG draft domain. Pure Python: no framework imports.

NodeKind and RelationshipKind are the single, central registry of the kinds the
V2 frontend contract (docs/contracts/V2GraphSave.schema.json) allows. Every other
layer (schemas, database CHECK constraints, tests) derives its list from here.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum


class NodeKind(StrEnum):
    """The 18 node kinds of the V2 contract, spelled exactly as the frontend sends them."""

    CURRICULUM = "Curriculum"
    DEVELOPMENT_DOMAIN = "DevelopmentDomain"
    AREA = "Area"
    ABSTRACT_KNOWLEDGE = "AbstractKnowledge"
    CONCRETE_KNOWLEDGE = "ConcreteKnowledge"
    SUBJECT = "Subject"
    SKILL_FAMILY = "SkillFamily"
    TRANSFERABLE_SKILL = "TransferableSkill"
    GRADE_ORGANISATION = "GradeOrganisation"
    GRADE_STAGE = "GradeStage"
    GRADE_LEVEL = "GradeLevel"
    GRADE_SUBJECT = "GradeSubject"
    TOPIC = "Topic"
    SUBTOPIC = "Subtopic"
    CONTENT_ITEM = "ContentItem"
    SLO = "SLO"
    LEARNING_SEQUENCE = "LearningSequence"
    SEQUENCE_ITEM = "SequenceItem"

    @classmethod
    def values(cls) -> list[str]:
        return [m.value for m in cls]


class RelationshipKind(StrEnum):
    """The 23 relationship (edge) kinds of the V2 contract."""

    HAS_DOMAIN = "HAS_DOMAIN"
    HAS_AREA = "HAS_AREA"
    HAS_ABSTRACT_KNOWLEDGE = "HAS_ABSTRACT_KNOWLEDGE"
    SPECIALISED_AS = "SPECIALISED_AS"
    HAS_SUBJECT = "HAS_SUBJECT"
    HAS_TOPIC = "HAS_TOPIC"
    HAS_SKILL_FAMILY = "HAS_SKILL_FAMILY"
    HAS_SKILL = "HAS_SKILL"
    HAS_GRADE_ORGANISATION = "HAS_GRADE_ORGANISATION"
    HAS_STAGE = "HAS_STAGE"
    HAS_GRADE = "HAS_GRADE"
    HAS_OFFERING = "HAS_OFFERING"
    FOR_SUBJECT = "FOR_SUBJECT"
    HAS_SUBTOPIC = "HAS_SUBTOPIC"
    INCLUDES_CONTENT = "INCLUDES_CONTENT"
    HAS_SLO = "HAS_SLO"
    PRIMARY_TOPIC = "PRIMARY_TOPIC"
    ANCHORED_IN = "ANCHORED_IN"
    COVERS = "COVERS"
    PREREQUISITE_FOR = "PREREQUISITE_FOR"
    HAS_SEQUENCE = "HAS_SEQUENCE"
    HAS_ITEM = "HAS_ITEM"
    TARGETS_SLO = "TARGETS_SLO"

    @classmethod
    def values(cls) -> list[str]:
        return [m.value for m in cls]


class VersionStatus(StrEnum):
    """Lifecycle status of one immutable graph snapshot."""

    DRAFT = "draft"
    PUBLISHED = "published"


class Action(StrEnum):
    """Operations an authorization policy decides on."""

    READ = "read"
    EDIT = "edit"


@dataclass(frozen=True)
class Actor:
    """The authenticated user, as resolved by the interface layer from a token."""

    user_id: str
    display_name: str
    role: str


@dataclass(frozen=True)
class NodePosition:
    """Where a node is drawn. Any finite coordinates, negative and fractional included."""

    x: float
    y: float

    def __post_init__(self) -> None:
        if not (_finite(self.x) and _finite(self.y)):
            raise ValueError("position coordinates must be finite numbers")


@dataclass(frozen=True)
class Viewport:
    """The visible canvas region. zoom must be strictly positive (no upper limit)."""

    x: float
    y: float
    zoom: float

    def __post_init__(self) -> None:
        if not (_finite(self.x) and _finite(self.y) and _finite(self.zoom)):
            raise ValueError("viewport values must be finite numbers")
        if self.zoom <= 0:
            raise ValueError("viewport zoom must be greater than 0")


def _finite(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
