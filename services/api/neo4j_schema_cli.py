"""Create and verify the Neo4j schema for published Knowledge Graphs (Step 9).

    uv run python services/api/neo4j_schema_cli.py [--await-seconds N]

Safe to run repeatedly: statements are `IF NOT EXISTS`, nothing is dropped, no graph
data is read or written. Steps: connect -> apply constraints and indexes -> wait until
every required index is ONLINE (bounded) -> compare the live definitions with the
intended ones -> print a summary. Exit code 0 only if the schema is verified; 1 on any
failure (connectivity, authentication, Neo4j error, timeout, conflicting definition).
The driver is always closed. Credentials are never printed.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable

from neo4j import Driver

from app.core.config import settings
from app.core.neo4j import create_driver, describe_target
from app.core.neo4j_schema import CONSTRAINTS, INDEXES, SchemaError, SchemaReport, apply_schema


def _scrub(text: str) -> str:
    return text.replace(settings.neo4j_password, "***") if settings.neo4j_password else text


def server_info(driver: Driver, database: str) -> str:
    records = driver.execute_query(
        "CALL dbms.components() YIELD name, versions, edition RETURN versions[0] AS v, edition",
        database_=database,
    ).records
    return f"Neo4j {records[0]['v']} ({records[0]['edition']})" if records else "Neo4j (unknown)"


def format_report(report: SchemaReport) -> str:
    lines = [f"Database: {report.database}", "", "Constraints (node property uniqueness):"]
    for spec in CONSTRAINTS:
        lines.append(f"  {spec.name}: (:{spec.label}) {', '.join(spec.properties)} UNIQUE")
    lines += ["", "Indexes (ONLINE):"]
    for index in report.indexes:
        owner = (
            f", backs constraint {index['owningConstraint']}" if index["owningConstraint"] else ""
        )
        lines.append(
            f"  {index['name']}: {index['type']} :{index['labelsOrTypes'][0]}"
            f"({', '.join(index['properties'])}) {index['state']}{owner}"
        )
    lines += [
        "",
        f"Created this run: {', '.join(report.created) or 'none'}",
        f"Already present: {', '.join(report.already_present) or 'none'}",
        f"Other schema objects (not managed here): "
        f"{', '.join(report.other_constraints + report.other_indexes) or 'none'}",
        "",
        f"Verified: {len(CONSTRAINTS)} constraints, "
        f"{len(CONSTRAINTS) + len(INDEXES)} required indexes ONLINE",
    ]
    return "\n".join(lines)


def main(
    argv: list[str] | None = None, driver_factory: Callable[[], Driver] = create_driver
) -> int:
    parser = argparse.ArgumentParser(description="Apply and verify the Neo4j schema.")
    parser.add_argument("--await-seconds", type=int, default=settings.neo4j_schema_await_seconds)
    args = parser.parse_args(argv)

    database = settings.neo4j_database
    print(f"Neo4j target: {describe_target()}")
    driver = driver_factory()
    try:
        driver.verify_connectivity()
        print(f"Server: {server_info(driver, database)}")
        report = apply_schema(driver, database, args.await_seconds)
    except SchemaError as exc:
        print("Neo4j schema NOT verified:", file=sys.stderr)
        for problem in exc.problems or [str(exc)]:
            print(f"  - {_scrub(problem)}", file=sys.stderr)
        return 1
    except Exception as exc:  # connectivity, authentication, Neo4j errors, timeouts
        message = f"{type(exc).__name__}: {_scrub(str(exc))}"
        print(f"Neo4j schema initialisation failed: {message}", file=sys.stderr)
        return 1
    finally:
        driver.close()
    print(format_report(report))
    print("\nNeo4j schema initialisation completed successfully")
    return 0


if __name__ == "__main__":
    sys.exit(main())
