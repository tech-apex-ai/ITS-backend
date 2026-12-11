"""Neo4j driver factory.

A driver owns a connection pool and is safe to share across requests, but it cannot be
used again once closed. So there is no module-level driver: each owner creates its own
and closes it when done.
- the FastAPI app: one per application lifespan, stored on `app.state` (app.main);
- the schema CLI: one per run (neo4j_schema_cli.py).
Creating a driver opens no connection, so the app can start while Neo4j is down.
"""

from urllib.parse import urlsplit

from neo4j import Driver, GraphDatabase

from app.core.config import Settings, settings


def create_driver(config: Settings = settings) -> Driver:
    return GraphDatabase.driver(
        config.neo4j_uri,
        auth=(config.neo4j_user, config.neo4j_password),
        connection_timeout=5.0,  # seconds to establish a TCP/Bolt connection
        connection_acquisition_timeout=10.0,  # seconds to obtain one from the pool
    )


def describe_target(config: Settings = settings) -> str:
    """Where the driver points, without credentials: 'bolt://localhost:7687 db=neo4j'."""
    parts = urlsplit(config.neo4j_uri)
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port} db={config.neo4j_database} user={config.neo4j_user}"
