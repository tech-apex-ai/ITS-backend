"""Domain and application exceptions. The interface layer maps them to HTTP."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Violation:
    """One broken business rule."""

    rule: str
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }


class KGDraftError(Exception):
    """Base class. `code` is a stable, machine-readable identifier."""

    code = "KG_DRAFT_ERROR"

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class GraphRulesViolated(KGDraftError):
    """The submitted graph breaks one or more domain rules (HTTP 422)."""

    code = "GRAPH_RULES_VIOLATED"

    def __init__(self, violations: list[Violation]) -> None:
        self.violations = violations
        if len(violations) == 1:
            # A single violation is reported under its own code and message.
            self.code = violations[0].code
            message = violations[0].message
        else:
            message = f"The graph breaks {len(violations)} rules."
        super().__init__(message, {"violations": [v.as_dict() for v in violations]})


class NotFound(KGDraftError):
    code = "NOT_FOUND"


class CurriculumNotFound(NotFound):
    code = "CURRICULUM_NOT_FOUND"


class DraftNotFound(NotFound):
    code = "DRAFT_NOT_FOUND"


class VersionNotFound(NotFound):
    code = "VERSION_NOT_FOUND"


class Conflict(KGDraftError):
    """The request is valid but conflicts with the resource's state (HTTP 409)."""

    code = "CONFLICT"


class VersionNotEditable(Conflict):
    code = "VERSION_NOT_EDITABLE"


class PublishedVersionImmutable(VersionNotEditable):
    code = "PUBLISHED_VERSION_IMMUTABLE"


class EditRevisionConflict(Conflict):
    """Optimistic concurrency: the client's expected_edit_revision is not current."""

    code = "EDIT_REVISION_CONFLICT"

    def __init__(
        self, draft_id: str | None, expected: int, current: int | None, reason: str
    ) -> None:
        self.expected = expected
        self.current = current
        super().__init__(
            "The draft was changed by another save. Reload it and re-apply your edits.",
            {
                "draft_id": draft_id,
                "expected_edit_revision": expected,
                "current_edit_revision": current,
                "reason": reason,
            },
        )


class DraftNotDeletable(Conflict):
    code = "DRAFT_NOT_DELETABLE"


class LegacyDraftNotMigrated(Conflict):
    """A V1 draft whose relationships cannot be expressed in V2 without losing meaning.

    It stays readable in the legacy tables but is isolated from the V2 API until a
    human decides how to map it (see kg_legacy_migration_issues).
    """

    code = "LEGACY_DRAFT_NOT_MIGRATED"


class Forbidden(KGDraftError):
    """Authenticated, but not allowed to perform this action (HTTP 403)."""

    code = "FORBIDDEN"
