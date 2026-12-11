"""Authorization policies: may this user do this to this curriculum?

READ  any authenticated teacher or viewer.
EDIT  a teacher listed in curriculum_editors for that curriculum.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import tracing
from app.domain_model.kg_draft.exceptions import Forbidden
from app.domain_model.kg_draft.value_objects import Action, Actor
from app.persistence.models import CurriculumEditorRow

READ_ROLES = frozenset({"teacher", "viewer"})


class CurriculumAccessPolicy:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _is_editor(self, user_id: str, curriculum_id: str) -> bool:
        return (
            self.session.execute(
                select(CurriculumEditorRow).where(
                    CurriculumEditorRow.curriculum_id == curriculum_id,
                    CurriculumEditorRow.user_id == user_id,
                )
            ).first()
            is not None
        )

    def can(self, actor: Actor, action: Action, curriculum_id: str) -> bool:
        if action is Action.READ:
            return actor.role in READ_ROLES
        if action is Action.EDIT:
            return actor.role == "teacher" and self._is_editor(actor.user_id, curriculum_id)
        return False

    def editable_curricula(self, actor: Actor) -> list[str]:
        if actor.role != "teacher":
            return []
        return list(
            self.session.scalars(
                select(CurriculumEditorRow.curriculum_id).where(
                    CurriculumEditorRow.user_id == actor.user_id
                )
            )
        )

    def require(self, actor: Actor, action: Action, curriculum_id: str) -> None:
        with tracing.timed("authorization"):
            allowed = self.can(actor, action, curriculum_id)
        rule = (
            "role is teacher or viewer"
            if action is Action.READ
            else "role is teacher AND listed in curriculum_editors"
        )
        tracing.record(
            "authorization",
            "ok" if allowed else "failed",
            f"{actor.user_id} {'may' if allowed else 'may NOT'} {action.value} {curriculum_id}",
            user_id=actor.user_id,
            role=actor.role,
            action=action.value,
            curriculum_id=curriculum_id,
            policy=rule,
            decision="allow" if allowed else "deny",
        )
        if not allowed:
            raise Forbidden(
                f"User '{actor.user_id}' may not {action.value} curriculum '{curriculum_id}'.",
                {"user_id": actor.user_id, "action": action.value, "curriculum_id": curriculum_id},
            )
