"""Seed the PoC database with demo data.

    uv run python scripts/poc_seed.py            # add missing demo data (idempotent)
    uv run python scripts/poc_seed.py --reset    # wipe ALL drafts (V1 legacy too), history,
                                                 # audit and outbox, then seed

Refuses to run unless the configured database is its_poc (or its_poc_test).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "api"))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.persistence.seed import seed  # noqa: E402

ALLOWED = {"its_poc", "its_poc_test"}
# TRUNCATE bypasses the append-only row triggers; for resetting the demo only.
RESET_SQL = (
    "TRUNCATE outbox_events, audit_log, kg_legacy_migration_issues, kg_version_layouts, "
    "kg_graph_edges, kg_graph_nodes, edges, kg_nodes, kg_versions, kg_drafts "
    "RESTART IDENTITY CASCADE"
)


def main() -> None:
    database = make_url(settings.database_url).database
    if database not in ALLOWED:
        sys.exit(f"Refusing to seed database '{database}'. Allowed: {sorted(ALLOWED)}.")
    with SessionLocal() as session:
        if "--reset" in sys.argv:
            session.execute(text(RESET_SQL))
            session.commit()
            print(f"Reset draft data in {database}.")
        counts = seed(session)
    print(f"Seeded {database}: {counts}")


if __name__ == "__main__":
    main()
