"""PostgreSQL tests for the Step 7 tables (database its_test, every test rolled back)."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.models import Job
from tests.domain_model.conftest import new_draft, new_subject, new_version, run, violates

pytestmark = pytest.mark.integration

USER = uuid.uuid4()


# --- reviews ------------------------------------------------------------------------------
REVIEW = "INSERT INTO reviews (version_id, reviewer_id, decision, comment) VALUES (:v, :r, :d, :c)"


def test_valid_approval_and_rejection(conn, graph):
    run(conn, REVIEW, v=graph["v1"], r=USER, d="approved", c=None)
    run(conn, REVIEW, v=graph["v1"], r=USER, d="rejected", c="Missing prerequisite links.")
    rows = run(conn, "SELECT decision, created_at FROM reviews ORDER BY decision").all()
    assert [r.decision for r in rows] == ["approved", "rejected"]
    assert all(r.created_at.tzinfo is not None for r in rows)


@pytest.mark.parametrize(
    ("comment", "constraint"),
    [(None, "ck_reviews_reject_needs_comment"), ("   ", "ck_reviews_reject_comment_not_blank")],
)
def test_rejection_needs_a_real_comment(conn, graph, comment, constraint):
    violates(conn, constraint, REVIEW, v=graph["v1"], r=USER, d="rejected", c=comment)


def test_unsupported_decision_rejected(conn, graph):
    violates(conn, "ck_reviews_decision", REVIEW, v=graph["v1"], r=USER, d="maybe", c="x")


def test_review_of_unknown_version_rejected(conn):
    violates(
        conn,
        "fk_reviews_version_id_kg_versions",
        REVIEW,
        v=uuid.uuid4(),
        r=USER,
        d="approved",
        c=None,
    )


def test_review_stays_with_the_exact_version_reviewed(conn, graph):
    run(conn, REVIEW, v=graph["v1"], r=USER, d="approved", c=None)
    v2 = new_version(conn, graph["draft"], 2, based_on=graph["v1"])
    count = "SELECT count(*) FROM reviews WHERE version_id = :v"
    assert run(conn, count, v=graph["v1"]).scalar_one() == 1
    assert run(conn, count, v=v2).scalar_one() == 0  # approving v1 did not approve v2
    # Soft-deleting the draft keeps its versions and therefore its review history.
    run(conn, "UPDATE kg_drafts SET deleted_at = now() WHERE id = :d", d=graph["draft"])
    assert run(conn, count, v=graph["v1"]).scalar_one() == 1
    # The reviewed version cannot be deleted out from under the review.
    violates(conn, "DELETE is not allowed", "DELETE FROM kg_versions WHERE id = :v", v=graph["v1"])


# --- audit_log ----------------------------------------------------------------------------
AUDIT = (
    "INSERT INTO audit_log (actor_id, actor_type, action, target_type, target_id, version, "
    "details) VALUES (:a, :t, :act, :tt, :tid, :ver, CAST(:d AS jsonb)) RETURNING id"
)


def audit(conn, actor=USER, actor_type="user", details='{"from": "draft", "to": "in_review"}'):
    return run(
        conn,
        AUDIT,
        a=actor,
        t=actor_type,
        act="kg_version.submitted",
        tt="kg_version",
        tid=uuid.uuid4(),
        ver=2,
        d=details,
    ).scalar_one()


def test_valid_audit_record_can_be_retrieved(conn):
    first, second = audit(conn), audit(conn)
    assert second > first  # identity values increase (not a commit-order guarantee)
    row = run(conn, "SELECT * FROM audit_log WHERE id = :i", i=first).one()
    assert (row.actor_id, row.actor_type, row.action, row.version) == (
        USER,
        "user",
        "kg_version.submitted",
        2,
    )
    assert row.details == {"from": "draft", "to": "in_review"} and row.at.tzinfo is not None


def test_system_and_ai_actors_may_be_anonymous_users_may_not(conn):
    audit(conn, actor=None, actor_type="system", details=None)
    audit(conn, actor=None, actor_type="ai_agent")
    violates(
        conn,
        "ck_audit_log_user_has_id",
        AUDIT,
        a=None,
        t="user",
        act="x",
        tt="y",
        tid=uuid.uuid4(),
        ver=None,
        d=None,
    )


def test_invalid_actor_type_and_details_rejected(conn):
    args = {"a": USER, "act": "x", "tt": "y", "tid": uuid.uuid4(), "ver": None}
    violates(conn, "ck_audit_log_actor_type", AUDIT, **args, t="robot", d=None)
    violates(conn, "ck_audit_log_details_object", AUDIT, **args, t="user", d="[1, 2]")


@pytest.mark.parametrize(
    ("sql", "op"),
    [
        ("UPDATE audit_log SET action = 'tampered' WHERE id = :i", "UPDATE"),
        ("DELETE FROM audit_log WHERE id = :i", "DELETE"),
        ("TRUNCATE audit_log", "TRUNCATE"),
    ],
)
def test_audit_log_is_append_only(conn, sql, op):
    record = audit(conn)
    violates(conn, f"audit_log is append-only: {op} is not allowed", sql, i=record)
    assert run(conn, "SELECT action FROM audit_log WHERE id = :i", i=record).scalar_one() == (
        "kg_version.submitted"
    )


# --- outbox_events -------------------------------------------------------------------------
OUTBOX = "INSERT INTO outbox_events (type, payload) VALUES (:t, CAST(:p AS jsonb)) RETURNING id"


def test_new_event_is_pending_with_zero_attempts(conn):
    event = run(conn, OUTBOX, t="KGPublished", p=f'{{"version_id": "{uuid.uuid4()}"}}').scalar_one()
    row = run(
        conn, "SELECT status, attempts, sent_at FROM outbox_events WHERE id = :e", e=event
    ).one()
    assert (row.status, row.attempts, row.sent_at) == ("pending", 0, None)


def test_event_lifecycle_and_sent_at_consistency(conn):
    event = run(conn, OUTBOX, t="KGPublished", p="{}").scalar_one()
    upd = "UPDATE outbox_events SET status = :s, attempts = :a, sent_at = {} WHERE id = :e"
    run(conn, upd.format("NULL"), s="pending", a=1, e=event)  # retry counted
    violates(
        conn, "ck_outbox_events_sent_at_matches_status", upd.format("NULL"), s="sent", a=2, e=event
    )
    violates(
        conn,
        "ck_outbox_events_sent_at_matches_status",
        upd.format("now()"),
        s="failed",
        a=2,
        e=event,
    )
    run(conn, upd.format("now()"), s="sent", a=2, e=event)


@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [
        ("status", "'queued'", "ck_outbox_events_status"),
        ("attempts", "-1", "ck_outbox_events_attempts_non_negative"),
        ("payload", '\'["not", "an object"]\'::jsonb', "ck_outbox_events_payload_object"),
        ("payload", "'\"text\"'::jsonb", "ck_outbox_events_payload_object"),
    ],
)
def test_invalid_outbox_values_rejected(conn, column, value, constraint):
    event = run(conn, OUTBOX, t="KGPublished", p="{}").scalar_one()
    violates(
        conn, constraint, f"UPDATE outbox_events SET {column} = {value} WHERE id = :e", e=event
    )


def test_partial_pending_index_exists(conn):
    definition = run(
        conn, "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_outbox_pending'"
    ).scalar_one()
    assert "(created_at)" in definition and "WHERE ((status)::text = 'pending'::text)" in definition


def test_rolled_back_transaction_leaves_no_outbox_event(engine):
    marker = f"Rollback{uuid.uuid4().hex[:8]}"
    with engine.connect() as c:
        tx = c.begin()
        run(c, OUTBOX, t=marker, p="{}")
        tx.rollback()
    with engine.connect() as c:
        assert (
            run(c, "SELECT count(*) FROM outbox_events WHERE type = :t", t=marker).scalar_one() == 0
        )


# --- jobs ---------------------------------------------------------------------------------
JOB = "INSERT INTO jobs (type, params, created_by) VALUES (:t, CAST(:p AS jsonb), :u) RETURNING id"


def test_new_job_defaults(conn):
    job = run(conn, JOB, t="kg_projection", p='{"version_id": "x"}', u=USER).scalar_one()
    row = run(conn, "SELECT * FROM jobs WHERE id = :j", j=job).one()
    assert (row.status, row.attempts, row.error, row.result_id) == ("queued", 0, None, None)
    assert row.params == {"version_id": "x"}


@pytest.mark.parametrize("status", ["queued", "running", "done", "failed"])
def test_valid_job_statuses_accepted(conn, status):
    job = run(conn, JOB, t="analysis", p="{}", u=USER).scalar_one()
    run(conn, "UPDATE jobs SET status = :s WHERE id = :j", s=status, j=job)


@pytest.mark.parametrize(
    ("column", "value", "constraint"),
    [
        ("status", "'cancelled'", "ck_jobs_status"),
        ("attempts", "-1", "ck_jobs_attempts_non_negative"),
        ("params", "'[]'::jsonb", "ck_jobs_params_object"),
    ],
)
def test_invalid_job_values_rejected(conn, column, value, constraint):
    job = run(conn, JOB, t="analysis", p="{}", u=USER).scalar_one()
    violates(conn, constraint, f"UPDATE jobs SET {column} = {value} WHERE id = :j", j=job)


def test_updated_at_is_set_by_the_database_on_every_update(conn):
    job = run(
        conn,
        "INSERT INTO jobs (type, created_by, created_at, updated_at) "
        "VALUES ('analysis', :u, '2000-01-01', '2000-01-01') RETURNING id",
        u=USER,
    ).scalar_one()
    now = run(conn, "SELECT now()").scalar_one()
    # Plain SQL, and even an explicit attempt to set an old value: the trigger wins.
    run(
        conn,
        "UPDATE jobs SET status = 'running', updated_at = '1999-01-01' WHERE id = :j",
        j=job,
    )
    row = run(conn, "SELECT created_at, updated_at FROM jobs WHERE id = :j", j=job).one()
    assert row.updated_at == now and row.created_at.year == 2000


def test_orm_sees_the_database_maintained_updated_at(conn):
    with Session(bind=conn, join_transaction_mode="create_savepoint") as session:
        job = Job(type="kg_projection", params={}, created_by=USER)
        session.add(job)
        session.flush()
        session.execute(
            text("UPDATE jobs SET updated_at = '2000-01-01' WHERE id = :j"), {"j": job.id}
        )
        session.expire(job)
        assert job.updated_at.year != 2000  # the trigger replaced it with now()
        job.status = "done"
        job.result_id = uuid.uuid4()
        session.flush()  # server_onupdate: the ORM reloads updated_at after UPDATE
        assert job.updated_at == session.execute(text("SELECT now()")).scalar_one()


# --- notifications -------------------------------------------------------------------------
NOTE = (
    "INSERT INTO notifications (user_id, type, title, link) "
    "VALUES (:u, 'kg_approved', 'Your graph v2 was approved', '/kg/versions/1') RETURNING id"
)


def test_notification_defaults_to_normal_priority_and_unread(conn):
    note = run(conn, NOTE, u=USER).scalar_one()
    row = run(conn, "SELECT priority, read_at FROM notifications WHERE id = :n", n=note).one()
    assert (row.priority, row.read_at) == (0, None)
    unread = "SELECT count(*) FROM notifications WHERE user_id = :u AND read_at IS NULL"
    assert run(conn, unread, u=USER).scalar_one() == 1
    run(conn, "UPDATE notifications SET read_at = now(), priority = 1 WHERE id = :n", n=note)
    assert run(conn, unread, u=USER).scalar_one() == 0


def test_invalid_notification_values_rejected(conn):
    note = run(conn, NOTE, u=USER).scalar_one()
    violates(
        conn,
        "ck_notifications_priority",
        "UPDATE notifications SET priority = 2 WHERE id = :n",
        n=note,
    )
    violates(
        conn,
        "ck_notifications_read_after_created",
        "UPDATE notifications SET read_at = created_at - interval '1 day' WHERE id = :n",
        n=note,
    )
    violates(
        conn,
        "ck_notifications_title_not_blank",
        "UPDATE notifications SET title = '' WHERE id = :n",
        n=note,
    )


def test_inbox_index_exists(conn):
    definition = run(
        conn, "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_notifications_inbox'"
    ).scalar_one()
    assert "(user_id, read_at, created_at)" in definition


# --- Step 6 still intact -------------------------------------------------------------------
def test_task_6_constraints_still_enforced(conn):
    draft = new_draft(conn, new_subject(conn, "STEP6"))
    violates(conn, "ck_kg_drafts_edit_revision_non_negative",
             "UPDATE kg_drafts SET edit_revision = -1 WHERE id = :d", d=draft)  # fmt: skip
