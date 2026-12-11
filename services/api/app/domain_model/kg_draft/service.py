"""Application workflows for KG drafts (V2 graph contract).

Each workflow orchestrates one use case: load what it needs through the
repository, ask the policy, apply domain rules, and write everything that
belongs together in one transaction. No SQL and no HTTP here.

Save workflow (CreateDraft for a new draft, SaveDraft for an existing one):
  authorize -> validate graph integrity -> check expected_edit_revision ->
  detect semantic vs layout changes -> persist (atomic revision compare-and-swap)
  -> audit -> outbox -> commit -> return identity and new revision.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from app.core import tracing
from app.domain_model.kg_draft import rules
from app.domain_model.kg_draft.entities import UNSET, KGDraft, KGVersion, SavePlan
from app.domain_model.kg_draft.exceptions import (
    CurriculumNotFound,
    DraftNotFound,
    EditRevisionConflict,
    KGDraftError,
    LegacyDraftNotMigrated,
    VersionNotFound,
)
from app.domain_model.kg_draft.ports import (
    AccessPolicy,
    DraftSummary,
    KGVersionRepository,
    VersionSummary,
)
from app.domain_model.kg_draft.rules import EdgeSpec, LayoutSpec, NodeSpec, RuleResult, rule_result
from app.domain_model.kg_draft.value_objects import Action, Actor


# --- Commands (validated application input) ------------------------------------------
@dataclass(frozen=True)
class GraphSaveInput:
    """One V2GraphSave request, mapped out of the transport model."""

    schema_version: int
    expected_edit_revision: int
    title_provided: bool  # False: "title" was omitted -> keep the stored title
    title: str | None
    nodes: tuple[NodeSpec, ...]
    edges: tuple[EdgeSpec, ...]
    layout: LayoutSpec


@dataclass(frozen=True)
class CreateDraftCommand:
    curriculum_id: str
    save: GraphSaveInput


@dataclass(frozen=True)
class SaveDraftCommand:
    draft_id: uuid.UUID
    save: GraphSaveInput


@dataclass(frozen=True)
class SaveResult:
    draft: KGDraft
    plan: SavePlan
    outbox_event_id: uuid.UUID | None


# --- Tracing helpers -------------------------------------------------------------------
@contextmanager
def _workflow(name: str, *, writes: bool, **details) -> Iterator[None]:
    tracing.record("workflow", "ok", f"{name} running", workflow=name, **details)
    if not writes:
        for key in ("domain_rules", "concurrency", "change_detection", "audit", "outbox"):
            tracing.record(key, "skipped", "read-only workflow: not needed")
    try:
        with tracing.timed("workflow"):
            yield
    except KGDraftError as exc:
        tracing.record("workflow", "failed", f"{name} stopped: {exc.code}", error=exc.code)
        raise
    except Exception as exc:
        tracing.record("workflow", "failed", f"{name} failed", error=type(exc).__name__)
        raise
    tracing.record("workflow", "ok", f"{name} completed")
    if not writes:
        tracing.record("transaction", "ok", "read-only: nothing to commit")


def _record_rules(results: list[RuleResult]) -> None:
    trace = tracing.current_trace()
    if trace is None:
        return
    existing = trace.stages["domain_rules"].details.get("rules", [])
    all_rules = existing + [r.as_dict() for r in results]
    failed = [r for r in all_rules if r["result"] == "failed"]
    tracing.record(
        "domain_rules",
        "failed" if failed else "ok",
        f"{len(failed)} of {len(all_rules)} rules failed"
        if failed
        else f"all {len(all_rules)} rules passed",
        rules=all_rules,
    )


@contextmanager
def _transaction(repo: KGVersionRepository) -> Iterator[None]:
    """One PostgreSQL transaction: graph + layout + revision + audit + outbox, or nothing."""
    try:
        with tracing.timed("transaction"):
            yield
            repo.commit()
    except Exception as exc:
        repo.rollback()
        tracing.record(
            "transaction",
            "failed",
            "ROLLBACK: nothing from this request was saved",
            outcome="rolled_back",
            error=getattr(exc, "code", type(exc).__name__),
        )
        for key in ("audit", "outbox"):
            if tracing.stage_status(key) == "pending":
                tracing.record(key, "failed", "rolled back with the transaction")
        raise
    tracing.record("transaction", "ok", "COMMIT", outcome="committed")
    for key in ("audit", "outbox"):
        if tracing.stage_status(key) == "pending":
            tracing.record(key, "ok", "committed in the same transaction")


def _version_rule(rule: str, check) -> None:
    """Run one version rule, record its result, re-raise on failure."""
    try:
        check()
    except KGDraftError as exc:
        _record_rules(
            [rule_result(rule, False, [rules.Violation(rule, exc.code, exc.message, exc.details)])]
        )
        raise
    _record_rules([rule_result(rule, True)])


def _save_details(save: GraphSaveInput) -> dict:
    return {
        "schema_version": save.schema_version,
        "expected_edit_revision": save.expected_edit_revision,
        "node_count": len(save.nodes),
        "edge_count": len(save.edges),
        "position_count": len(save.layout.positions),
        "title": "omitted"
        if not save.title_provided
        else ("null" if save.title is None else "set"),
    }


def _version_payload(draft: KGDraft, version: KGVersion, revision: int) -> dict:
    """Outbox payload: references a committed snapshot, never the raw request."""
    return {
        "draft_id": str(draft.id),
        "curriculum_id": draft.curriculum_id,
        "version_id": str(version.id),
        "version_number": version.number,
        "based_on_version_id": str(version.based_on_version_id)
        if version.based_on_version_id
        else None,
        "edit_revision": revision,
        "schema_version": version.schema_version,
        "node_count": len(version.content.nodes),
        "edge_count": len(version.content.edges),
    }


# --- Workflows ---------------------------------------------------------------------------
class _Workflow:
    def __init__(self, repo: KGVersionRepository, policy: AccessPolicy) -> None:
        self.repo = repo
        self.policy = policy

    def _load_active_draft(self, draft_id: uuid.UUID) -> KGDraft:
        draft = self.repo.get_draft(draft_id)
        if draft is None or draft.is_deleted:
            raise DraftNotFound("Draft not found.", {"draft_id": str(draft_id)})
        return draft

    def _plan(self, draft: KGDraft, save: GraphSaveInput, actor: Actor) -> SavePlan:
        """Integrity rules -> version rules -> concurrency pre-check -> change detection."""
        with tracing.timed("domain_rules"):
            validation = rules.validate_graph(save.nodes, save.edges, save.layout)
        _record_rules(validation.results)
        validation.raise_if_invalid()
        assert validation.content is not None and validation.layout is not None

        if draft.current_version is not None:
            _version_rule("ONLY_DRAFT_CAN_CHANGE", draft.current_version.ensure_editable)
        try:
            draft.ensure_expected_revision(save.expected_edit_revision)
        except EditRevisionConflict as exc:
            tracing.record(
                "concurrency",
                "failed",
                f"stale: expected {exc.expected}, stored {exc.current}",
                expected_edit_revision=exc.expected,
                current_edit_revision=exc.current,
            )
            violation = rules.Violation(
                "EXPECTED_EDIT_REVISION_IS_CURRENT", exc.code, exc.message, exc.details
            )
            _record_rules([rule_result("EXPECTED_EDIT_REVISION_IS_CURRENT", False, [violation])])
            raise
        _record_rules([rule_result("EXPECTED_EDIT_REVISION_IS_CURRENT", True)])
        tracing.record(
            "concurrency",
            "pending",
            f"pre-check ok (revision {draft.edit_revision}); atomic check runs in the transaction",
            expected_edit_revision=save.expected_edit_revision,
        )

        with tracing.timed("change_detection"):
            plan = draft.plan_save(
                expected_edit_revision=save.expected_edit_revision,
                content=validation.content,
                layout=validation.layout,
                actor_id=actor.user_id,
                schema_version=save.schema_version,
                title=save.title if save.title_provided else UNSET,
            )
        _record_rules([rule_result("CONTENT_CHANGE_CREATES_VERSION", True)])
        tracing.record(
            "change_detection",
            "ok",
            {
                "content": f"semantic change: new version v{plan.new_version.number}"
                if plan.new_version
                else "",
                "presentation": "layout/title only: no new semantic version",
                "none": "no change: revision still advances",
            }[plan.change_kind],
            content_changed=plan.content_changed,
            layout_changed=plan.layout_changed,
            title_changed=plan.title_changed,
            new_version_number=plan.new_version.number if plan.new_version else None,
        )
        return plan

    def _record_persisted(self, plan: SavePlan, persisted: int) -> None:
        tracing.record(
            "concurrency",
            "ok",
            f"atomic compare-and-swap: revision {plan.expected_edit_revision} -> {persisted}",
            expected_edit_revision=plan.expected_edit_revision,
            persisted_edit_revision=persisted,
        )
        tracing.record("workflow", "ok", persisted_edit_revision=persisted)


class CreateDraft(_Workflow):
    """Initialise a draft in an authorised curriculum and save its first graph (v1)."""

    def __call__(self, cmd: CreateDraftCommand, actor: Actor) -> SaveResult:
        with _workflow("CreateDraft", writes=True, **_save_details(cmd.save)):
            curriculum = self.repo.get_curriculum(cmd.curriculum_id)
            if curriculum is None:
                raise CurriculumNotFound(
                    f"Curriculum '{cmd.curriculum_id}' does not exist.",
                    {"curriculum_id": cmd.curriculum_id},
                )
            self.policy.require(actor, Action.EDIT, curriculum.id)

            draft = KGDraft.new(curriculum.id, actor.user_id)  # edit revision 0
            tracing.record("workflow", "ok", draft_id=str(draft.id))
            plan = self._plan(draft, cmd.save, actor)
            assert plan.new_version is not None
            with _transaction(self.repo):
                self.repo.add_draft(draft, plan, actor.user_id)
                self._record_persisted(plan, plan.new_edit_revision)
                self.repo.add_audit(
                    actor.user_id,
                    "kg_draft.created",
                    draft.id,
                    plan.new_version.id,
                    {
                        "edit_revision": plan.new_edit_revision,
                        "version_number": 1,
                        "nodes": len(plan.new_version.content.nodes),
                        "edges": len(plan.new_version.content.edges),
                        "positions": len(plan.layout.positions),
                    },
                )
                event_id = self.repo.add_outbox_event(
                    "KGDraftCreated",
                    draft.id,
                    _version_payload(draft, plan.new_version, plan.new_edit_revision),
                )
            return SaveResult(self._load_active_draft(draft.id), plan, event_id)


class SaveDraft(_Workflow):
    """Save a complete V2 snapshot (content + layout) over an existing draft (PUT)."""

    def __call__(self, cmd: SaveDraftCommand, actor: Actor) -> SaveResult:
        with _workflow(
            "SaveDraft", writes=True, draft_id=str(cmd.draft_id), **_save_details(cmd.save)
        ):
            draft = self._load_active_draft(cmd.draft_id)
            self.policy.require(actor, Action.EDIT, draft.curriculum_id)
            draft.ensure_v2_compatible()
            plan = self._plan(draft, cmd.save, actor)

            event_id = None
            with _transaction(self.repo):
                persisted = self.repo.apply_save(draft, plan, actor.user_id)
                self._record_persisted(plan, persisted)
                version = plan.new_version
                self.repo.add_audit(
                    actor.user_id,
                    "kg_draft.saved",
                    draft.id,
                    version.id if version else draft.current_version_id,
                    {
                        "expected_edit_revision": plan.expected_edit_revision,
                        "edit_revision": persisted,
                        "change": plan.change_kind,
                        "content_changed": plan.content_changed,
                        "layout_changed": plan.layout_changed,
                        "title_changed": plan.title_changed,
                        "version_number": version.number if version else draft.current_number,
                        "based_on_version_id": str(version.based_on_version_id)
                        if version and version.based_on_version_id
                        else None,
                    },
                )
                if version is not None:
                    event_id = self.repo.add_outbox_event(
                        "KGGraphVersionCreated",
                        draft.id,
                        _version_payload(draft, version, persisted),
                    )
                elif plan.change_kind == "presentation":
                    event_id = self.repo.add_outbox_event(
                        "KGDraftPresentationChanged",
                        draft.id,
                        {
                            "draft_id": str(draft.id),
                            "curriculum_id": draft.curriculum_id,
                            "edit_revision": persisted,
                            "current_version_id": str(draft.current_version_id),
                            "layout_changed": plan.layout_changed,
                            "title_changed": plan.title_changed,
                        },
                    )
                else:
                    tracing.record("outbox", "skipped", "no change: no event emitted")
            return SaveResult(self._load_active_draft(draft.id), plan, event_id)


class GetDraft(_Workflow):
    """Return a draft: current semantic content, current layout and edit revision."""

    def __call__(self, draft_id: uuid.UUID, actor: Actor) -> KGDraft:
        with _workflow("GetDraft", writes=False, draft_id=str(draft_id)):
            draft = self._load_active_draft(draft_id)
            self.policy.require(actor, Action.READ, draft.curriculum_id)
            draft.ensure_v2_compatible()
            return draft


class ListDrafts(_Workflow):
    """List non-deleted drafts, optionally for one curriculum."""

    def __call__(self, curriculum_id: str | None, actor: Actor) -> list[DraftSummary]:
        with _workflow("ListDrafts", writes=False):
            if curriculum_id is not None:
                if self.repo.get_curriculum(curriculum_id) is None:
                    raise CurriculumNotFound(
                        f"Curriculum '{curriculum_id}' does not exist.",
                        {"curriculum_id": curriculum_id},
                    )
                self.policy.require(actor, Action.READ, curriculum_id)
                return self.repo.list_drafts([curriculum_id])
            summaries = self.repo.list_drafts(None)
            readable = [
                s for s in summaries if self.policy.can(actor, Action.READ, s.curriculum_id)
            ]
            tracing.record(
                "authorization",
                "ok",
                f"filtered to readable curricula: {len(readable)} of {len(summaries)} drafts",
                user_id=actor.user_id,
                action=Action.READ.value,
            )
            return readable


class DeleteDraft(_Workflow):
    """Soft-delete a draft. Its versions stay in the database as history."""

    def __call__(
        self, draft_id: uuid.UUID, actor: Actor, expected_edit_revision: int | None = None
    ) -> None:
        with _workflow("DeleteDraft", writes=True, draft_id=str(draft_id)):
            draft = self._load_active_draft(draft_id)
            self.policy.require(actor, Action.EDIT, draft.curriculum_id)
            _version_rule("ONLY_DRAFT_CAN_CHANGE", draft.ensure_deletable)
            if expected_edit_revision is not None:
                _version_rule(
                    "EXPECTED_EDIT_REVISION_IS_CURRENT",
                    lambda: draft.ensure_expected_revision(expected_edit_revision),
                )
            tracing.record("change_detection", "skipped", "delete: no graph change")
            with _transaction(self.repo):
                self.repo.soft_delete(draft, actor.user_id, expected_edit_revision)
                tracing.record(
                    "concurrency",
                    "ok",
                    "atomic soft delete"
                    + (
                        f" at revision {expected_edit_revision}"
                        if expected_edit_revision is not None
                        else " (no revision supplied)"
                    ),
                )
                self.repo.add_audit(
                    actor.user_id,
                    "kg_draft.deleted",
                    draft.id,
                    draft.current_version_id,
                    {"edit_revision": draft.edit_revision, "version_number": draft.current_number},
                )
                self.repo.add_outbox_event(
                    "KGDraftDeleted",
                    draft.id,
                    {
                        "draft_id": str(draft.id),
                        "curriculum_id": draft.curriculum_id,
                        "edit_revision": draft.edit_revision,
                        "last_version_id": str(draft.current_version_id)
                        if draft.current_version_id
                        else None,
                    },
                )


class ListVersions(_Workflow):
    """Read-only semantic version history of a draft, newest first."""

    def __call__(self, draft_id: uuid.UUID, actor: Actor) -> list[VersionSummary]:
        with _workflow("ListVersions", writes=False, draft_id=str(draft_id)):
            draft = self._load_active_draft(draft_id)
            self.policy.require(actor, Action.READ, draft.curriculum_id)
            draft.ensure_v2_compatible()
            return self.repo.list_versions(draft_id)


class GetVersion(_Workflow):
    """Read one immutable snapshot (content + layout at that time) by version id."""

    def __call__(self, version_id: uuid.UUID, actor: Actor) -> KGVersion:
        with _workflow("GetVersion", writes=False, version_id=str(version_id)):
            version = self.repo.get_version(version_id)
            if version is None:
                raise VersionNotFound("Version not found.", {"version_id": str(version_id)})
            self.policy.require(actor, Action.READ, version.curriculum_id)
            if version.legacy_unsupported:
                raise LegacyDraftNotMigrated(
                    "This version belongs to a V1 draft that was isolated, not migrated.",
                    {"version_id": str(version.id), "draft_id": str(version.draft_id)},
                )
            return version
