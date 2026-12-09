from neo4j import GraphDatabase

from app.core.config import settings

# One driver per process; it manages its own connection pool and is safe to
# share across requests. Creating it does not open a connection, so the app
# can start while Neo4j is down. Closed in the FastAPI lifespan (app.main).
driver = GraphDatabase.driver(
    settings.neo4j_uri,
    auth=(
        settings.neo4j_user,
        settings.neo4j_password,
    ),
    connection_timeout=5.0,  # seconds to establish a TCP/Bolt connection
    connection_acquisition_timeout=10.0,  # seconds to obtain one from the pool
)
