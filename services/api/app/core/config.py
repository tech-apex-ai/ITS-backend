from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # The root .env is shared with Docker Compose, so it also holds variables
    # (e.g. POSTGRES_USER) that are not application settings; ignore those.
    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )

    app_name: str = "ITS backend"
    # Deployment environment (APP_ENV): development, test, staging or production.
    # Deliberately has no default: tools that are only safe in development (the seed
    # script) refuse to run unless it is set explicitly.
    app_env: str = ""
    database_url: str = "postgresql+psycopg://its:its@127.0.0.1:5432/its"

    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    # Explicit database for every session (Community Edition has one user database).
    neo4j_database: str = "neo4j"
    # Create/verify the published-graph schema (constraints + indexes) at app startup.
    # Off by default: production credentials may not be allowed to change the schema;
    # there the CLI (services/api/neo4j_schema_cli.py) is run as a deployment step.
    neo4j_schema_auto_apply: bool = False
    # Upper bound for waiting until the schema's indexes are ONLINE.
    neo4j_schema_await_seconds: int = 60

    valkey_url: str = "redis://localhost:6379/0"


settings = Settings()
