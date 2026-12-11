"""Migration history guards: no database needed (runs in CI).

The two migrations of Steps 6 and 7 are merged into main and may already be applied by
other developers, so they are kept as they are (not squashed): see
docs/STEP_08_MIGRATION_BASELINE_AND_SEED_DATA.md. These tests catch an accidental
rewrite, a second head, or a file name that breaks the "<revision>_<slug>.py" convention.
"""

import re
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

REPO_ROOT = Path(__file__).resolve().parents[2]
# Shared history (merged into main): oldest first. Append new revisions; never edit these.
SHARED_HISTORY = ["2b1be329ef51", "ce57797529e6"]


def script_directory() -> ScriptDirectory:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    return ScriptDirectory.from_config(cfg)


def history() -> list[str]:
    """Revision ids from base to head (walk_revisions yields head first)."""
    return [r.revision for r in script_directory().walk_revisions()][::-1]


def test_there_is_exactly_one_head():
    assert len(script_directory().get_heads()) == 1


def test_history_is_linear_and_starts_with_the_shared_revisions():
    revisions = list(script_directory().walk_revisions())
    assert all(not r.is_merge_point and not r.is_branch_point for r in revisions)
    assert history()[: len(SHARED_HISTORY)] == SHARED_HISTORY
    assert script_directory().get_revision(SHARED_HISTORY[0]).down_revision is None


def test_migration_files_follow_the_readable_naming_convention():
    for revision in script_directory().walk_revisions():
        name = Path(revision.path).name
        assert re.fullmatch(rf"{re.escape(revision.revision)}_[a-z0-9_]+\.py", name), name


def test_alembic_ini_names_new_files_revision_then_slug():
    ini = (REPO_ROOT / "alembic.ini").read_text(encoding="utf-8")
    assert re.search(r"^file_template = %%\(rev\)s_%%\(slug\)s$", ini, re.MULTILINE)
