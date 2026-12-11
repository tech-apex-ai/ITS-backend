"""Controlled vocabularies shared by the persistence models and future domain code.

Framework-free (standard library only), so business code can use these values
without importing SQLAlchemy. The node and relationship kinds are exactly the
enums of the frontend's V2GraphSave contract; tests/domain_model/test_models.py
asserts that, so a drift is caught in CI.

The database stores these as strings with CHECK constraints (not PostgreSQL ENUM
types), so adding a value later is a single, reversible migration.
"""

from enum import StrEnum


class NodeKind(StrEnum):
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


class RelationshipKind(StrEnum):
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


class BloomLevel(StrEnum):
    REMEMBER = "remember"
    UNDERSTAND = "understand"
    APPLY = "apply"
    ANALYZE = "analyze"
    EVALUATE = "evaluate"
    CREATE = "create"


class VersionStatus(StrEnum):
    """Lifecycle of one semantic snapshot (kg_versions.status)."""

    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    PUBLISHED = "published"


class ReviewDecision(StrEnum):
    """Outcome of one review of one specific KG version (reviews.decision)."""

    APPROVED = "approved"
    REJECTED = "rejected"


class ChangeType(StrEnum):
    """What an accepted edit changed (kg_edit_history.change_type)."""

    CREATED = "created"  # first save of a draft: revision 1, version 1
    CONTENT = "content"  # semantic change: a new version was created
    PRESENTATION = "presentation"  # layout and/or title only: no new version
    NONE = "none"  # accepted save that changed nothing


# The current V2GraphSave contract version (const 2 in the JSON Schema).
GRAPH_SCHEMA_VERSION = 2
